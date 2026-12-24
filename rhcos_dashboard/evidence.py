"""Read bounded, public release evidence and the operator's Konflux DTK snapshot."""

import gzip
import hashlib
import json
import logging
import os
import re
import ssl
import subprocess
import xmlrpc.client as rpc
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from threading import Lock
from time import sleep, time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from . import cache
from .config import DIGEST, Stream, read_yaml
from .discovery import Publication

_CONTROLLER = 'https://amd64.ocp.releases.ci.openshift.org'
_ARTIFACTS = 'https://openshift-release-artifacts.apps.ci.l2s4.p1.openshiftapps.com'
_BREW = 'https://brewhub.engineering.redhat.com/brewhub'
_LOG = logging.getLogger(__name__)
_downloads = ThreadPoolExecutor(max_workers=6)
_sources = ThreadPoolExecutor(max_workers=6)


def _digest(ref: str | None) -> str:
    digest = (ref or '').partition('@')[2]
    return digest if DIGEST.fullmatch(digest) else ''


def _brew(rpms: tuple[str, ...]) -> dict:
    context = ssl.create_default_context()
    ca = Path('/etc/rhcos/ca.crt')
    if ca.exists():
        context.load_verify_locations(cafile=ca)
    calls = [{'methodName': 'getRPM', 'params': [rpm]} for rpm in rpms]
    data = rpc.dumps((calls,), methodname='multiCall').encode()
    with urlopen(Request(_BREW, data, {'Content-Type': 'text/xml'}), timeout=10, context=context) as response:
        results = rpc.loads(response.read(4 * 1024 * 1024))[0][0]
    records = {}
    for rpm, result in zip(rpms, results, strict=True):
        if result == [None]:
            records[rpm] = {'status': 'not found'}
        elif isinstance(result, list) and result and isinstance(result[0], dict) and result[0].get('id'):
            info = result[0]
            records[rpm] = {
                'status': 'draft' if info.get('draft') else 'recorded',
                'url': f'https://brewweb.engineering.redhat.com/brew/rpminfo?rpmID={int(info["id"])}',
                'build_id': info.get('build_id'),
            }
    return records


_brew_pool = ThreadPoolExecutor(max_workers=4)
_brew_lock = Lock()
_brew_jobs: dict[str, tuple[float, Future]] = {}


def _resolve_brew(jobs):
    try:
        saved = cache.get_many(['brew:' + rpm for rpm in jobs])
        missing = []
        for rpm, job in jobs.items():
            record = saved.get('brew:' + rpm, {})
            if record.get('status') == 'recorded' and record.get('url'):
                job.set_result(record)
            else:
                missing.append(rpm)
        if not missing:
            return
        records = _brew(tuple(missing))
        cache.put_many({'brew:' + rpm: rec for rpm, rec in records.items() if rec['status'] == 'recorded'})
        for rpm in missing:
            jobs[rpm].set_result(records.get(rpm, {'status': 'unknown'}))
    except Exception as error:
        _LOG.warning('Brew lookup unavailable (%s)', type(error).__name__)
        for job in jobs.values():
            if not job.done():
                job.set_result({'status': 'unknown'})


def brew_jobs(rpms: tuple[str, ...], retry=False):
    """Share individual RPM lookups between platform requests and the full report."""
    if len(rpms) > 128:
        return {}
    now = time()
    fresh = {}
    with _brew_lock:
        for rpm, (started, job) in list(_brew_jobs.items()):
            if job.done() and (
                now - started >= 1800 or (retry and rpm in rpms and job.result()['status'] != 'recorded')
            ):
                del _brew_jobs[rpm]
        for rpm in rpms:
            if rpm not in _brew_jobs:
                fresh[rpm] = Future()
                _brew_jobs[rpm] = (now, fresh[rpm])
        result = {rpm: _brew_jobs[rpm][1] for rpm in rpms}
        if len(_brew_jobs) > 4096:
            for rpm in list(_brew_jobs):
                if _brew_jobs[rpm][1].done():
                    del _brew_jobs[rpm]
                    if len(_brew_jobs) <= 4096:
                        break
    if fresh:
        _brew_pool.submit(_resolve_brew, fresh)
    return result


def brew_records(rpms: tuple[str, ...]) -> dict:
    return {rpm: job.result() for rpm, job in brew_jobs(rpms).items()}


def _nightly_download(url: str) -> bytes:
    for attempt in range(3):
        try:
            with urlopen(url, timeout=5) as response:
                return response.read(1024 * 1024)
        except OSError as error:
            if attempt == 2 or (isinstance(error, HTTPError) and error.code not in (408, 429, 500, 502, 503, 504)):
                raise
            sleep(0.5 * 2**attempt)


def _reason(error):
    if isinstance(error, HTTPError):
        return f'HTTP {error.code}'
    if isinstance(error, TimeoutError):
        return 'Timeout'
    return 'Download failed' if error else 'No matching image references'


@lru_cache(maxsize=256)
def _payload(tag: str) -> dict:
    key = 'nightly:' + tag
    pins = (cache.get(key) or {}).get('pins')
    if isinstance(pins, dict) and pins and all(isinstance(ref, str) and _digest(ref) for ref in pins.values()):
        return pins
    text = _nightly_download(f'{_ARTIFACTS}/{tag}/release.txt').decode()
    if not re.search(rf'^Name:\s+{re.escape(tag)}$', text, re.M):
        raise ValueError('Unexpected release manifest')
    pins = dict(re.findall(r'^\s+((?:rhel-coreos|driver-toolkit)[\w-]*)\s+(\S+@sha256:[a-f0-9]{64})$', text, re.M))
    if pins:
        cache.put(key, {'pins': pins})
    return pins


@lru_cache(maxsize=128)
def _toolkit_nvr(ref: str) -> str:
    if not re.fullmatch(r'quay\.io/openshift-release-dev/ocp-v[45]\.0-art-dev@sha256:[a-f0-9]{64}', ref):
        raise ValueError('Unexpected DTK reference')
    key = f'dtk:{ref}'
    cached = (cache.get(key) or {}).get('nvr')
    if isinstance(cached, str) and cached.startswith('driver-toolkit-'):
        return cached
    config = os.path.expanduser(os.getenv('REGISTRY_CONFIG', '~/.docker/config.json'))
    output = subprocess.check_output(
        ['oc', 'image', 'info', ref, '--registry-config', config, '-o', 'json'], timeout=12, stderr=subprocess.PIPE
    )
    labels = json.loads(output)['config']['config']['Labels']
    nvr = '-'.join(labels[field] for field in ('com.redhat.component', 'version', 'release'))
    if nvr.startswith('driver-toolkit-'):
        cache.put(key, {'nvr': nvr})
    return nvr


@lru_cache(maxsize=32)
def _nightlies(version: str, interval: int) -> list[dict]:
    stream = f'{version}.0-0.nightly'
    tags = json.loads(_nightly_download(f'{_CONTROLLER}/api/v1/releasestream/{stream}/tags'))['tags']
    jobs = [
        (tag, _downloads.submit(_payload, tag['name']))
        for tag in tags[:30]
        if re.fullmatch(rf'{re.escape(stream)}-\d{{4}}-\d{{2}}-\d{{2}}-\d{{6}}', tag['name'])
    ]
    return [
        {
            'name': tag['name'],
            'phase': tag.get('phase', 'Unknown'),
            'url': f'{_CONTROLLER}/releasetag/{tag["name"]}',
            'pins': {} if job.exception() else job.result(),
            'failure': _reason(job.exception()) if job.exception() or not job.result() else None,
        }
        for tag, job in jobs
    ]


@lru_cache(maxsize=12)
def _releases(checkout: Path | None, commit: str) -> dict:
    return read_yaml(checkout, commit, 'releases.yml').get('releases') or {}


def _assemblies(stream, build, names, refs, checkout):
    # Only cache matches against a specific build-data revision and platform set.
    fingerprint = hashlib.sha256(json.dumps(sorted(refs.items())).encode()).hexdigest()
    key = f'assemblies:{build.id}:{stream.configuration_commit}:{fingerprint}'
    saved = (cache.get(key) or {}).get('matches')
    if isinstance(saved, list):
        return saved
    matches = []
    el = 'el' + build.rhel_version.partition('.')[0]
    for name, entry in _releases(checkout, stream.configuration_commit).items():
        assembly = (entry or {}).get('assembly') or {}
        images = assembly.get('rhcos') or {}
        pins = {
            (role, arch): _digest(ref)
            for role, component in names.items()
            for arch, ref in ((images.get(component) or {}).get('images') or {}).items()
            if arch in stream.arches
        }
        if not pins or any(not pin or pin != refs.get(key) for key, pin in pins.items()):
            continue
        complete = all((role, arch) in pins for role in ('node', 'extensions') for arch in stream.arches)
        members = (assembly.get('members') or {}).get('images') or []
        dtk = {
            m['distgit_key']: ((m.get('metadata') or {}).get('is') or {}).get('nvr')
            for m in members
            if 'driver-toolkit' in m.get('distgit_key', '')
        }
        deps = ((assembly.get('group') or {}).get('dependencies') or {}).get('rpms') or []
        kernels = [p[el] for p in deps if re.match(r'^kernel(-rt)?-[0-9]', str(p.get(el)))]
        basis = assembly.get('basis') or {}
        matches.append(
            {
                'name': str(name),
                'complete': complete,
                'dtk': dtk,
                'kernels': kernels,
                'time': str(basis.get('time') or ''),
                'nightly': (basis.get('reference_releases') or {}).get('x86_64'),
                'url': f'https://github.com/openshift-eng/ocp-build-data/blob/{stream.configuration_commit}/releases.yml',
            }
        )
    cache.put(key, {'matches': matches})
    return matches


@lru_cache(maxsize=2)
def _snapshot(path: Path, modified: int) -> list[dict]:
    with gzip.open(path, 'rt') as source:
        return json.load(source)


def _snapshot_rows():
    path = Path(os.getenv('DTK_SNAPSHOT') or os.getenv('DTK_LOCAL_SNAPSHOT', '/etc/rhcos/dtk.json.gz'))
    if os.getenv('DTK_SNAPSHOT'):
        return _snapshot(path, path.stat().st_mtime_ns)
    rows = (cache.get('dtk-snapshot') or {}).get('builds') or []
    if path.is_file():
        local = _snapshot(path, path.stat().st_mtime_ns)
        if local and (not rows or local[0]['exported'] > rows[0]['exported']):
            return local
    return rows


def _dtks(stream, build, component, assemblies, nightly, rows=None):
    if rows is None:
        rows = _snapshot_rows()
    checks = [(key, packages) for name, key, packages in stream.dtk_checks if name == component]
    matches = []
    for key, packages in checks:
        candidates = [
            row
            for row in rows
            if row['stream'] == f'openshift-{stream.version}' and row['nvr'].startswith(f'{key}-container-')
        ]
        for assembly in [a for a in assemblies if a['complete']] or [nightly]:
            pin = assembly['dtk'].get(key) if assembly else None
            cutoff = (assembly and assembly['time']) or build.publication_time
            if pin:
                found = next((row for row in candidates if row['nvr'] == pin), None)
            else:
                stamp = datetime.fromisoformat(cutoff).timestamp()
                found = next(
                    (
                        row
                        for row in candidates
                        if row['assembly'] == 'stream'
                        and datetime.fromisoformat(row['end_time'] + '+00:00').timestamp() <= stamp
                    ),
                    None,
                )
            if found:
                matches.append(
                    {
                        **found,
                        'packages': packages,
                        'pinned': bool(pin),
                        'target': assembly['name'] if assembly else 'stream',
                    }
                )
    return matches


def stream_candidate(stream, build):
    """Preview the stream DTK before assembly and extension checks are requested."""
    component = next(
        (p.name for p in stream.payloads if p.image == 'node' and p.rhel_version == build.rhel_version), None
    )
    return {'dtks': _dtks(stream, build, component, [], None) if component else []}


def lookup(stream: Stream, build: Publication, images: dict, rpms: tuple, checkout: Path | None) -> dict:
    """Keep each data source independent. No error details escape to the public API."""
    names = {
        p.image: p.name for p in stream.payloads if p.rhel_version.split('.')[0] == build.rhel_version.split('.')[0]
    }
    refs = {
        (role, arch): _digest(data.get('pullspec'))
        for role, image in images.items()
        for arch, data in image['platforms'].items()
    }
    result = {'errors': [], 'brew': {}, 'nightlies': [], 'assemblies': [], 'dtks': []}

    def collect(name, func, *args):
        try:
            return func(*args)
        except Exception as exc:
            _LOG.warning('%s unavailable (%s)', name, type(exc).__name__)
            result['errors'].append(name)
            return None

    releases = _sources.submit(_assemblies, stream, build, names, refs, checkout)
    brew = _sources.submit(brew_records, rpms)
    nightlies = _sources.submit(_nightlies, stream.version, int(time() // 900))
    result['assemblies'] = collect('Assemblies', releases.result) or []
    result['brew'] = collect('Brew', brew.result) or {}
    tags = collect('Nightlies', nightlies.result) or []
    phases = {tag['name']: tag['phase'] for tag in tags}
    for assembly in result['assemblies']:
        assembly['phase'] = phases.get(assembly['nightly'], 'Unknown')
    nightly = None
    result['nightly_coverage'] = {
        'checked': sum(bool(tag['pins']) for tag in tags),
        'total': len(tags),
        'unavailable': [
            {'nightly': tag['name'], 'url': f'{_ARTIFACTS}/{tag["name"]}/release.txt', 'reason': tag['failure']}
            for tag in tags
            if not tag['pins']
        ],
    }
    for tag in tags:
        roles = [
            role
            for role, key in names.items()
            if refs.get((role, 'x86_64')) and _digest(tag['pins'].get(key)) == refs[role, 'x86_64']
        ]
        if roles:
            result['nightlies'].append(
                {k: v for k, v in tag.items() if k not in ('pins', 'failure')} | {'roles': roles}
            )
        if len(roles) == 2 and not nightly and not any(a['complete'] for a in result['assemblies']):
            # A release payload establishes the exact DTK for this nightly, even without an assembly.
            for component, key, _ in stream.dtk_checks:
                if component != names.get('node') or key not in tag['pins']:
                    continue
                pin = collect('Nightly DTK', _toolkit_nvr, tag['pins'][key])
                if pin:
                    nightly = {'name': tag['name'], 'dtk': {key: pin}, 'time': None}
    rows = collect('Konflux', _snapshot_rows) or []
    exported = rows[0].get('exported') if rows else None
    result['dtk_snapshot'] = {'exported': exported, 'stale': False}
    if exported:
        stamp = datetime.fromisoformat(exported).replace(tzinfo=UTC)
        result['dtk_snapshot']['stale'] = (datetime.now(UTC) - stamp).total_seconds() > 86400
    result['dtk_configured'] = any(component == names.get('node') for component, _, _ in stream.dtk_checks)
    result['dtks'] = (
        collect('Konflux', _dtks, stream, build, names.get('node'), result['assemblies'], nightly, rows) or []
    )
    result['errors'].sort()
    return result


# Expensive external checks must never occupy extraction or HTTP workers.
_pool = ThreadPoolExecutor(max_workers=3)


def lookup_job(*args):
    return _pool.submit(lookup, *args)
