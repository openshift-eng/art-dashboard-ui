"""Single-process development server for browsing registry discovery results."""

import os
from concurrent.futures import Future, ThreadPoolExecutor, wait
from pathlib import Path
from threading import Lock
from time import monotonic

from flask import Flask, abort, redirect, render_template, request, url_for

from rhcos_dashboard import cache, evidence
from rhcos_dashboard.comparison import ROLES, analyze, base_evr, compare_dtks, evr, package_diff
from rhcos_dashboard.config import ARCHES, DIGEST, Catalog, Stream, load_catalog, load_stream
from rhcos_dashboard.discovery import Scan, parse_build_id
from rhcos_dashboard.history import inventory_job, pullspec_job
from rhcos_dashboard.packages import kernels
from rhcos_dashboard.registry import DiscoveryError
from rhcos_dashboard.tag_index import scan_stream

BATCH_SIZE = 3
# Include the build page styles in the initial HTML so first paint needs no additional requests.
_BUILD_STYLES = '\n'.join(
    (Path(__file__).parent / 'static/css' / name).read_text() for name in ('base.css', 'contents.css', 'comparison.css')
)
app = Flask(__name__)
app.json.sort_keys = False  # Keep the configured architecture order in pullspecs.
app.config.update(
    PUBLIC_HOST=os.getenv('PUBLIC_HOST'),
    LEGACY_HOST=os.getenv('LEGACY_HOST'),
    BUILD_DATA=Path(os.environ['BUILD_DATA']).expanduser() if os.getenv('BUILD_DATA') else None,
    REGISTRY_CONFIG=Path(os.getenv('REGISTRY_CONFIG', '~/.docker/config.json')).expanduser(),
)

# Local development only. Each stream shares one bounded scan across page requests.
_worker = ThreadPoolExecutor(max_workers=8)
_lock = Lock()
_catalog_job: tuple[float, Future[Catalog]] | None = None
_scans: dict[str, tuple[str, float, Future[list[Scan]]]] = {}
_refreshes: dict[str, tuple[float, Future]] = {}


@app.before_request
def redirect_legacy_host():
    public = app.config['PUBLIC_HOST']
    host = request.host.partition(':')[0].lower()
    if not public or host != app.config['LEGACY_HOST'] or host == public:
        return None
    path = request.full_path if request.query_string else request.path
    # The old dashboard added a transient scan timestamp to every contents link.
    # Translate those bookmarks to the current, build-specific comparison.
    if request.endpoint == 'contents':
        selection = parse_build_id(request.view_args['publication'])
        if selection and selection[0] == request.view_args['version']:
            path = url_for('comparison', identity=selection[1])
    return redirect(f'https://{public}{path}', code=308)


def _catalog() -> Future[Catalog]:
    global _catalog_job
    with _lock:
        if _catalog_job:
            started, job = _catalog_job
            if not job.done():
                return job
            failed = job.exception() or job.result().failures or not job.result().streams
            if monotonic() - started < (30 if failed else 900):
                return job
        job = _worker.submit(load_catalog, app.config['BUILD_DATA'])
        _catalog_job = (monotonic(), job)
        return job


# Retain recent observations while another visitor refreshes the same group.
_previous: dict[str, list[Future]] = {}


def _scan_stream(stream, *, full=False):
    outcome = 'failed'
    try:
        scans = scan_stream(stream, app.config['REGISTRY_CONFIG'], full=full)
        outcome = 'complete' if scans and all(scan.complete for scan in scans) else 'partial'
        return scans
    finally:
        with _metrics_lock:
            _scan_counts[outcome] += 1


def _remember_scan(version, job):
    if job.done() and not job.exception():
        _previous[version] = [job, *_previous.get(version, [])[:3]]


def _history(stream: Stream, observed: str | None, fresh=False) -> Future[list[Scan]]:
    with _lock:
        if observed:
            for previous in _previous.get(stream.version, []):
                if any(s.observed_at == observed for s in previous.result()):
                    return previous
        if stream.version in _scans:
            revision, started, job = _scans[stream.version]
            if revision == stream.configuration_commit:
                refresh = _refreshes.get(stream.version)
                if refresh and not refresh[1].done():
                    return job
                if not job.done() or (not fresh and monotonic() - started < 300):
                    return job
                # Keep paging through the same scan even after its freshness window.
                if observed and not job.exception() and any(s.observed_at == observed for s in job.result()):
                    return job
            _remember_scan(stream.version, job)
        job = _worker.submit(_scan_stream, stream)
        _scans[stream.version] = (stream.configuration_commit, monotonic(), job)
        return job


def _refresh_stream(version: str) -> dict:
    stream = load_stream(app.config['BUILD_DATA'], version)
    scans = _scan_stream(stream, full=True)
    # Publish only a successful refresh so the previous rows remain usable on failure.
    completed = Future()
    completed.set_result(scans)
    with _lock:
        if _catalog_job and _catalog_job[1].done() and not _catalog_job[1].exception():
            catalog = _catalog_job[1].result()
            if version in catalog.streams:
                catalog.streams = {**catalog.streams, version: stream}
        if version in _scans:
            _remember_scan(version, _scans[version][2])
        _scans[version] = (stream.configuration_commit, monotonic(), completed)
    return {'state': 'complete'}


@app.route('/api/streams/<version>/refresh', methods=['POST', 'GET'])
def refresh(version: str):
    with _lock:
        previous = _refreshes.get(version)
        if request.method == 'POST':
            if not _catalog_job or not _catalog_job[1].done() or _catalog_job[1].exception():
                return {'error': 'Group configuration unavailable'}, 503
            if version not in _catalog_job[1].result().streams:
                abort(404)
            if not previous or previous[1].done():
                if previous and monotonic() - previous[0] < 5:
                    return {'error': 'Please wait a few seconds before refreshing again.'}, 429, {'Retry-After': '5'}
                previous = _refreshes[version] = (monotonic(), _worker.submit(_refresh_stream, version))
        if not previous:
            abort(404)
    result, status = _job_response(previous[1])
    if status == 200:
        result = {**result, 'url': url_for('index', stream=version)}
    return result, status


_metrics_lock = Lock()
_scan_counts = dict(complete=0, partial=0, failed=0)


@app.get('/metrics')
def metrics():
    with _metrics_lock:
        lines = [f'rhcos_scans_total{{result="{key}"}} {value}' for key, value in _scan_counts.items()]
    return app.response_class('# TYPE rhcos_scans_total counter\n' + '\n'.join(lines) + '\n', mimetype='text/plain')


@app.get('/healthz')
def health():
    return {'status': 'ok'}


@app.get('/')
def index():
    page = request.args.get('page', type=int) if 'page' in request.args else 1
    query = request.args.get('build', '').strip()
    if page is None or page < 1 or (query and page != 1):
        abort(400)

    catalog_job = _catalog()
    if not catalog_job.done():
        return render_template('index.html', loading='Checking OpenShift groups in ocp-build-data…'), 202
    if catalog_job.exception():
        return render_template(
            'index.html', error='Cannot read ocp-build-data. Check GitHub access or BUILD_DATA.'
        ), 503
    catalog = catalog_job.result()
    streams = catalog.streams
    if not streams:
        return render_template(
            'index.html', error='No layered OpenShift groups available.', failures=catalog.failures
        ), 503
    default = '5.0' if '5.0' in streams else next(reversed(streams))
    version = request.args.get('stream', default)
    identity = None
    if query:
        selection = parse_build_id(query)
        if not selection:
            return render_template(
                'index.html',
                streams=streams,
                search_error='Enter a build ID such as 4.22.9.8.202611200836-0 or 4.22-9.8-202611200836.',
            ), 400
        version, identity = selection
        if version not in streams and version not in catalog.failures:
            return render_template(
                'index.html',
                streams=streams,
                search_error=f'OpenShift {version} is not an available layered RHCOS stream.',
            ), 404
    context = {'streams': streams, 'stream': version, 'failures': catalog.failures, 'query': query}
    if version in catalog.failures:
        return render_template('index.html', **context, error='Cannot read the selected group.'), 503
    if version not in streams:
        abort(400)
    stream = streams[version]
    context['sources'] = [source for source in stream.floating_streams if source != version]
    job = _history(
        stream,
        request.args.get('observed') if page > 1 else None,
        fresh=page == 1 and request.headers.get('Sec-Fetch-Mode') == 'navigate',
    )
    if not job.done():
        return render_template('index.html', **context, loading=f'Looking up OpenShift {version} builds in Quay…'), 202
    try:
        scans = job.result()
    except DiscoveryError as error:
        return render_template('index.html', **context, error=str(error)), 503
    except Exception:
        return render_template('index.html', **context, error='Check the build-data checkout and registry access.'), 503

    builds = sorted(
        (build for scan in scans for build in scan.publications if not identity or build.id == identity),
        key=lambda build: build.publication_time,
        reverse=True,
    )
    # Surface each configured RHEL variant before paging through older builds.
    remaining = {payload.rhel_version for payload in stream.payloads}
    latest, older = [], []
    for build in builds:
        if build.rhel_version in remaining:
            latest.append(build)
            remaining.remove(build.rhel_version)
        else:
            older.append(build)
    builds = latest + older
    initial = len(latest) or 1
    start = 0 if page == 1 else initial + (page - 2) * BATCH_SIZE
    stop = initial if page == 1 else start + BATCH_SIZE
    if page > 1 and start >= len(builds):
        abort(404)
    return render_template(
        'index.html',
        **context,
        builds=builds[start:stop],
        summaries=_row_summaries(builds[start:stop], stream),
        has_more=stop < len(builds),
        observations={scan.repository: scan.observed_at for scan in scans},
        total=len(builds),
        page=page,
        complete=all(scan.complete for scan in scans),
        observed=scans[0].observed_at,
    )


def _job_response(job: Future | None) -> tuple[dict, int]:
    if job is None:
        return {'error': 'Collector busy'}, 429
    if not job.done():
        return {'state': 'running' if job.running() else 'queued'}, 202
    if job.exception():
        return {'error': 'Lookup failed'}, 503
    result = job.result()
    return result, 503 if 'error' in result else 200


def _observed_scan(version: str) -> Scan | None:
    # Only allow tags from the exact scan that supplied the rendered row.
    observed = request.args.get('observed')
    with _lock:
        for previous in _previous.get(version, []):
            for scan in previous.result():
                if scan.observed_at == observed:
                    return scan
        cached = _scans.get(version)
    if not cached or not cached[2].done() or cached[2].exception():
        return None
    return next((s for s in cached[2].result() if s.observed_at == observed), None)


@app.get('/streams/<version>/builds/<publication>/contents')
def contents(version: str, publication: str):
    role = request.args.get('role', 'node')
    if role not in ('node', 'extensions'):
        abort(400)
    if not request.args.get('observed'):
        return comparison(publication, version)
    scan = _observed_scan(version)
    context = {'stream': version, 'publication': publication, 'role': role}
    if scan is None:
        return render_template(
            'contents.html', **context, error='Build history has changed. Reopen this build from history.'
        ), 409
    build = next((b for b in scan.publications if b.id == publication), None)
    if not build:
        abort(404)
    if role not in build.tags:
        return render_template('contents.html', **context, error=f'No {role} image was published for this build.')
    return render_template(
        'contents.html', **context, observed=scan.observed_at, manifest=f'{scan.repository}:{build.tags[role]}'
    )


@app.get('/api/streams/<version>/builds/<publication>/packages')
def packages(version: str, publication: str):
    return build_data(version, publication, None, full_inventory=True)


@app.get('/api/streams/<version>/builds/<publication>/kernel', defaults={'image': None})
@app.get('/api/streams/<version>/builds/<publication>/pullspecs/<image>')
def build_data(version: str, publication: str, image: str | None, *, full_inventory: bool = False):
    role = image or request.args.get('role', 'node')
    arch = request.args.get('arch', 'x86_64')
    if arch not in ARCHES or role not in ('node', 'extensions'):
        return {'error': 'Invalid image or architecture'}, 400
    if full_inventory and ('arch' not in request.args or not DIGEST.fullmatch(request.args.get('digest', ''))):
        return {'error': 'Expected an architecture and image digest'}, 400
    scan = _observed_scan(version)
    if scan is None:
        return {'error': 'History changed. Reopen the build from history.'}, 409
    build = next((b for b in scan.publications if b.id == publication), None)
    if not build or role not in build.tags:
        return {'error': 'Image tag unavailable'}, 404
    config = str(app.config['REGISTRY_CONFIG'])
    retry = request.args.get('retry') == '1'
    result, status = _job_response(pullspec_job(scan.repository, build.tags[role], scan.observed_at, config, retry))
    if image is not None or status != 200:
        return result, status
    ref = result['pullspecs'].get(arch)
    if not ref:
        return {'error': f'No {arch} {role} image'}, 404
    if request.args.get('digest', ref.partition('@')[2]) != ref.partition('@')[2]:
        return {'error': 'Image changed. Reload the page.'}, 409
    result, status = _job_response(inventory_job(role, arch, ref, config, retry))
    if status != 200:
        return result, status
    if request.args.get('brew') == '1':
        packages = kernels(result['packages'])
        jobs = evidence.brew_jobs(tuple(f'{p.nvr}.{p.rpm_arch}' for p in packages), retry)
        if any(not job.done() for job in jobs.values()):
            return {'state': 'running'}, 202
        return {
            'kernels': [
                {
                    'name': p.name,
                    'nevra': p.nevra,
                    'nvr': p.nvr,
                    'brew': jobs[f'{p.nvr}.{p.rpm_arch}'].result() if jobs else {'status': 'unknown'},
                }
                for p in packages
            ]
        }
    if full_inventory:
        records = sorted(result['packages'], key=lambda rpm: rpm.nevra)
        return {
            'pullspec': ref,
            'image_arch': arch,
            'packages': records if request.args.get('format') == 'records' else [rpm.nevra for rpm in records],
        }
    return {key: value for key, value in result.items() if key != 'packages'}


@app.context_processor
def build_preview():
    identity = (request.view_args or {}).get('identity') or request.args.get('build', '').strip()
    parsed = parse_build_id(identity)
    if not parsed or request.args.get('observed'):
        return {}
    if request.endpoint == 'comparison' and request.headers.get('Sec-Fetch-Mode') == 'navigate':
        # Browsers fetch a cold preview asynchronously. Preserve unfurls for non-JS clients.
        with _summary_lock:
            return {'preview': _summaries.get(parsed[1])}
    return _cached_preview(parsed[1])


def _cached_preview(identity):
    job = _worker.submit(_read_summary, identity)
    try:
        preview = job.result(timeout=0.5)
    except TimeoutError:
        job.cancel()
        return {}
    return {'preview': preview} if preview else {}


_summaries = {}
_summary_lock = Lock()


def _read_summary(identity):
    with _summary_lock:
        local = _summaries.get(identity)
    return local or cache.get('summary:v2:' + identity)


def _row_summaries(builds, stream):
    jobs = {_worker.submit(_read_summary, b.id): b for b in builds}
    done, pending = wait(jobs, timeout=0.5)
    for job in pending:
        job.cancel()
    rows = {}
    for job in done:
        build = jobs[job]
        summary = job.result()
        manifests = {role: f'{build.repository}:{build.tags[role]}' for role in ROLES if role in build.tags}
        if (
            summary
            and summary.get('manifests') == manifests
            and summary.get('configured_arches') == list(stream.arches)
            and summary.get('kernels')
        ):
            rows[build.id] = summary
    return rows


def _remember_summary(identity, images, checks, stream):
    if checks['unavailable']:
        return
    issues = [i for i in checks['issues'] if not i['kind'].startswith(('DTK', 'Assembly'))]
    verdict = ' · '.join(dict.fromkeys(i['kind'] + ' · ' + i['detail'].split(' · ')[0] for i in issues))
    versions = {}
    for arch, platform in images['node']['platforms'].items():
        packages = platform.get('packages', [])
        core = [rpm for rpm in packages if rpm.name in ('kernel-core', 'kernel-rt-core', 'kernel-64k-core')]
        for rpm in core or [rpm for rpm in packages if rpm.name == 'kernel']:
            arches = versions.setdefault(evr(rpm), [])
            if arch not in arches:
                arches.append(arch)
    labels = list(
        dict.fromkeys(
            f'{i["kind"]} · {i["package"]} · {", ".join(i["arches"])}'
            if i.get('arches')
            else i['detail'].split(' · ')[0] + ' · ' + i['kind']
            for i in issues
        )
    )
    summary = {
        'id': identity,
        'configured_arches': list(stream.arches),
        'manifests': {role: image.get('manifest') for role, image in images.items()},
        'kernels': {v.split(':', 1)[-1]: arches for v, arches in versions.items()},
        'labels': labels,
        'verdict': verdict or 'No kernel split detected',
        'description': ' · '.join(
            [i['detail'] for i in issues] + [f'{", ".join(arches)} · {v}' for v, arches in versions.items()]
        ),
    }
    with _summary_lock:
        if len(_summaries) >= 256:
            _summaries.pop(next(iter(_summaries)))
        _summaries[identity] = summary
    _worker.submit(cache.put, 'summary:v2:' + identity, summary)


@app.get('/api/builds/<identity>/summary')
def cached_build_summary(identity):
    parsed = parse_build_id(identity)
    if not parsed:
        return {'error': 'Invalid build ID'}, 400
    return _cached_preview(parsed[1])


@app.get('/builds/<identity>')
def comparison(identity: str, version: str | None = None):
    parsed = parse_build_id(identity)
    if not parsed or (version and version != parsed[0]):
        abort(404)
    return render_template(
        'comparison.html',
        stream=parsed[0],
        identity=parsed[1],
        observed=request.args.get('observed'),
        build_styles=_BUILD_STYLES,
    )


@app.after_request
def api_headers(response):
    if request.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store'
        if response.status_code in (202, 429):
            response.headers.setdefault('Retry-After', '2')
    return response


def _pending(job):
    if not job.done():
        return {'state': 'running'}, 202
    if job.exception():
        return {'error': 'Discovery unavailable'}, 503
    return None


@app.get('/api/streams')
def stream_list():
    job = _catalog()
    if response := _pending(job):
        return response
    catalog = job.result()
    return {'streams': list(catalog.streams), 'unavailable': list(catalog.failures)}


def _with_history(version, render):
    catalog = _catalog()
    if response := _pending(catalog):
        return response
    if version in catalog.result().failures:
        return {'error': 'Stream configuration unavailable'}, 503
    stream = catalog.result().streams.get(version)
    if not stream:
        return {'error': 'Unknown stream'}, 404
    observed = request.args.get('observed')
    history = _history(stream, observed, fresh=request.args.get('fresh') == '1')
    if response := _pending(history):
        return response
    scans = history.result()
    if observed and not any(scan.observed_at == observed for scan in scans):
        return {'error': 'This observation has expired. Open the latest build link.'}, 409
    return render(stream, scans)


def _timeline(stream, scans):
    builds = sorted((b for scan in scans for b in scan.publications), key=lambda b: b.publication_time, reverse=True)
    return {
        'stream': stream.version,
        'from_art': stream.from_art,
        'complete': all(s.complete for s in scans),
        'builds': [
            {
                'id': b.id,
                'rhel': b.rhel_version,
                'time': b.publication_time,
                'images': list(b.tags),
                'url': url_for('comparison', identity=b.id),
            }
            for b in builds
        ],
    }


@app.get('/api/streams/<version>/builds')
def timeline(version: str):
    return _with_history(version, _timeline)


def _collect(stream, scans, identity, manifests_only=False, *, observed=None, retry=False, roles=ROLES):
    matches = [(s, b) for s in scans for b in s.publications if b.id == identity]
    if not matches:
        if any(not scan.complete for scan in scans):
            return {'error': 'Build not found in the incomplete registry scan'}, 503
        return {'error': 'Build not found'}, 404
    if len(matches) > 1:
        return {'error': 'Ambiguous build ID'}, 409
    scan, build = matches[0]
    if observed and observed != scan.observed_at:
        return {'error': 'Observation mismatch'}, 409
    config = str(app.config['REGISTRY_CONFIG'])
    images = {}
    pending = False
    for role in roles:
        image = images[role] = {'platforms': {}, 'tag': build.tags.get(role)}
        if not image['tag']:
            image['error'] = 'Missing image'
            continue
        image['manifest'] = f'{scan.repository}:{image["tag"]}'
        result, status = _job_response(pullspec_job(scan.repository, image['tag'], scan.observed_at, config, retry))
        if status in (202, 429):
            pending = True
            continue
        if status != 200:
            image.update(result)
            continue
        image['list_pullspec'] = result.get('list_pullspec')
        for arch, ref in result['pullspecs'].items():
            if not ref:
                continue
            platform = image['platforms'][arch] = {'pullspec': ref, **result.get('metadata', {}).get(arch, {})}
            if not manifests_only:
                inventory, status = _job_response(inventory_job(role, arch, ref, config, retry))
                if status in (202, 429):
                    pending = True
                elif status == 200:
                    platform['packages'] = inventory['packages']
                else:
                    platform.update(inventory)
    if pending:
        return {'state': 'running'}, 202
    arches = [a for a in ARCHES if a in stream.arches or any(a in i['platforms'] for i in images.values())]
    return {
        'id': identity,
        'stream': stream.version,
        'observed': scan.observed_at,
        'from_art': stream.from_art,
        'rhel': build.rhel_version,
        'arches': arches,
        'images': images,
        'time': build.publication_time,
    }, 200


_evidence_jobs: dict[tuple, Future] = {}


def _report(stream, scans, data):
    images = data['images']
    build = next(b for scan in scans for b in scan.publications if b.id == data['id'])
    available = [p for i in images.values() for p in i['platforms'].values() if 'packages' in p]
    rpms = tuple(sorted({f'{rpm.nvr}.{rpm.rpm_arch}' for p in available for rpm in kernels(p['packages'])}))
    preview = request.args.get('view') == 'dtk'
    key = (preview, stream.configuration_commit, build.id, data['observed'], rpms)
    with _lock:
        job = _evidence_jobs.get(key)
        if job is None:
            if sum(not j.done() for j in _evidence_jobs.values()) >= 12:
                return {'error': 'Checks busy'}, 429
            if len(_evidence_jobs) >= 64:
                del _evidence_jobs[next(k for k, j in _evidence_jobs.items() if j.done())]
            if preview:
                job = _worker.submit(evidence.stream_candidate, stream, build)
            else:
                job = evidence.lookup_job(stream, build, images, rpms, app.config['BUILD_DATA'])
            _evidence_jobs[key] = job
    result, status = _job_response(job)
    if status != 202:
        # Share running work across polls, but reselect the DTK on the next visit.
        with _lock:
            if _evidence_jobs.get(key) is job:
                del _evidence_jobs[key]
    if status != 200:
        return result, status
    data.update({k: v for k, v in result.items() if k != 'brew'})
    if preview or request.args.get('view') == 'evidence':
        packages = [rpm for platform in available for rpm in kernels(platform['packages'])]
        data['dtks'] = compare_dtks(packages, result['dtks'])
        if preview:
            return {'id': build.id, 'dtks': data['dtks']}
    else:
        data.update(analyze(images, data['arches'], result))
        _remember_summary(build.id, images, data, stream)
    for platform in available:
        packages = platform.pop('packages')
        platform['count'] = len(packages)
        platform['kernels'] = [
            {
                'name': p.name,
                'nvr': p.nvr,
                'evr': evr(p),
                'base_evr': base_evr(evr(p)) if p.name.startswith('kernel-rt') else evr(p),
                'nevra': p.nevra,
                'brew': result['brew'].get(f'{p.nvr}.{p.rpm_arch}', {'status': 'unknown'}),
            }
            for p in kernels(packages)
        ]
        if request.args.get('packages') == '1':
            platform['packages'] = sorted(packages, key=lambda rpm: rpm.nevra)
    return data


@app.get('/api/builds/<identity>')
def build_report(identity: str):
    parsed = parse_build_id(identity)
    if not parsed:
        return {'error': 'Invalid build ID'}, 400
    version, identity = parsed
    compare = request.args.get('compare')
    other = parse_build_id(compare) if compare else None
    if request.args.get('view') not in (None, 'images', 'splits', 'evidence', 'dtk') or (
        compare and request.args.get('view')
    ):
        return {'error': 'Invalid build view'}, 400
    if compare and (not other or other[0] != version or other[1] == identity):
        return {'error': 'Choose another build from the same stream'}, 400

    def render(stream, scans):
        manifests_only = request.args.get('view') == 'images'
        options = dict(observed=request.args.get('observed'), retry=request.args.get('retry') == '1')
        if request.args.get('view') == 'dtk':
            options['roles'] = ('node',)
        current, status = _collect(stream, scans, identity, manifests_only, **options)
        if status != 200 or manifests_only:
            return current, status
        if other:
            previous, status = _collect(stream, scans, other[1], **options)
            if status != 200:
                return previous, status
            return {'id': identity, 'compare': other[1], **package_diff(previous['images'], current['images'])}
        if request.args.get('view') == 'splits':
            checks = analyze(current['images'], current['arches'], {'assemblies': [], 'dtks': []})
            _remember_summary(identity, current['images'], checks, stream)
            return {'id': identity, 'issues': checks['issues'], 'unavailable': checks['unavailable']}
        return _report(stream, scans, current)

    return _with_history(version, render)
