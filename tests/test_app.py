from concurrent.futures import Future
from time import monotonic

import pytest

import app
from rhcos_dashboard.config import Catalog
from rhcos_dashboard.discovery import Publication, Scan


@pytest.fixture
def history(monkeypatch, stream):
    monkeypatch.setattr(app, '_previous', {})
    catalog = Future()
    catalog.set_result(Catalog({'5.0': stream}, ()))
    monkeypatch.setattr(app, '_catalog_job', (monotonic(), catalog))
    job = Future()
    monkeypatch.setattr(app, '_scans', {'5.0': (stream.configuration_commit, monotonic(), job)})
    return app.app.test_client(), job


def test_local_history(history):
    client, job = history
    assert client.get('/healthz').json == {'status': 'ok'}
    assert client.get('/').status_code == 202
    builds = [
        Publication(
            f'5.0-9.8-2026121610{i:02}',
            '5.0',
            '9.8',
            f'2026-12-16T10:{i:02}:00+00:00',
            'quay.io/org/repo',
            {'node': 'node-tag'},
        )
        for i in range(4)
    ]
    job.set_result([Scan('quay.io/org/repo', '2026-12-16T10:30:00+00:00', '5.0-', 'next', 1, builds, False, 1.0)])
    first = client.get('/')
    assert 'Build history' in first.text and '<th>Build ID</th>' in first.text
    assert first.status_code == 200 and first.text.count('class="toggle"') == 1
    assert 'Truncated' in first.text and 'Missing extensions' in first.text
    assert builds[-1].id in first.text and builds[0].id not in first.text
    second = client.get('/?stream=5.0&page=2')
    assert second.status_code == 200 and second.text.count('class="toggle"') == 3
    assert builds[-1].id not in second.text and all(build.id in second.text for build in builds[:-1])
    assert 'id="load-more"' not in second.text
    assert client.get('/?page=3').status_code == 404


def test_local_history_error(history):
    client, job = history
    job.set_exception(RuntimeError('private details'))
    result = client.get('/')
    assert result.status_code == 503 and 'private details' not in result.text


@pytest.mark.parametrize('query', ['stream=unknown', 'page=0', 'page=bad'])
def test_invalid_selection(history, query):
    client, _ = history
    assert client.get('/?' + query).status_code == 400


def test_art_header_and_mixed_source(monkeypatch, groups):
    from rhcos_dashboard.config import render_group

    group = groups['5.1']['group']
    source = render_group('5.1', 'abc', group)
    group['vars']['MINOR'] = 2
    group['rhcos']['from_art'] = False
    for p in group['rhcos']['payload_tags']:
        p['rhcos_index_tag'] = p['rhcos_index_tag'].replace('{MAJOR}.{MINOR}', '5.1')
    target = render_group('5.2', 'def', group)
    catalog = Future()
    catalog.set_result(Catalog({'5.1': source, '5.2': target}, ('4.20',)))
    monkeypatch.setattr(app, '_catalog_job', (monotonic(), catalog))
    job = Future()
    repo = source.repositories[0]
    node = Publication('5.1-9.8-202612161011', '5.1', '9.8', '2026-12-16T10:11:00+00:00', repo, {'node': 'tag'})
    job.set_result([Scan(repo, 'today', '5.1-', None, 1, [node], True, 1.0)])
    monkeypatch.setattr(app, '_scans', {'5.1': ('abc', monotonic(), job), '5.2': ('def', monotonic(), Future())})
    client = app.app.test_client()
    first = client.get('/?stream=5.1')
    assert first.text.count('Build source') == 1
    assert 'Build source <strong>ART</strong>' in first.text.split('<table')[0]
    assert '<th>Build source</th>' not in first.text
    assert '4.20' in first.text and client.get('/?stream=4.20').status_code == 503
    loading = client.get('/')
    assert loading.status_code == 202 and 'Build source <strong>RHCOS team</strong>' in loading.text
    assert 'OpenShift 5.2 uses floating tags from' in loading.text


def test_kernel_endpoint_requires_observed_node(history, monkeypatch):
    from unittest.mock import Mock

    client, job = history
    build = Publication(
        '5.0-9.8-202612161011',
        '5.0',
        '9.8',
        '2026-12-16T10:11:00+00:00',
        'quay.io/org/repo',
        {'node': '5.0-9.8-202612161011-node-image'},
    )
    job.set_result([Scan(build.repository, 'today', '5.0-', None, 1, [build], True, 0.1)])
    pending = Future()
    submit = Mock(return_value=pending)
    monkeypatch.setattr(app, 'pullspec_job', submit)
    html = client.get('/').text
    assert '<th>Kernel</th>' in html and 'Registry tags' not in html
    url = f'/api/streams/5.0/builds/{build.id}/kernel'
    assert client.get(url + '?observed=expired').status_code == 409
    assert client.get(url.replace(build.id, 'unknown') + '?observed=today').status_code == 404
    submit.assert_not_called()
    assert client.get(url + '?observed=today').status_code == 202
    submit.assert_called_once_with(
        build.repository, build.tags['node'], 'today', str(app.app.config['REGISTRY_CONFIG']), False
    )
    ref = 'quay.io/org/repo@sha256:' + 'a' * 64
    pending.set_result({'pullspecs': {'x86_64': ref, 'aarch64': None}})
    image_url = url.removesuffix('kernel') + 'pullspecs/'
    assert client.get(image_url + 'node?observed=today').json == pending.result()
    assert client.get(image_url + 'extensions?observed=today').status_code == 404
    assert client.get(image_url + 'unknown?observed=today').status_code == 400
    inventory = Future()
    inventory.set_result({'kernels': [{'version': '5.14.0-1'}]})
    lookup = Mock(return_value=inventory)
    monkeypatch.setattr(app, 'inventory_job', lookup)
    assert client.get(url + '?observed=today').json == inventory.result()
    lookup.assert_called_once_with('node', 'x86_64', ref, str(app.app.config['REGISTRY_CONFIG']), False)


def test_kernel_uses_exact_image_arch_and_digest(history, monkeypatch):
    from unittest.mock import Mock

    client, job = history
    identity = '5.0-9.8-202612161011'
    repo = 'quay.io/org/repo'
    tag = identity + '-node-image-extensions'
    build = Publication(identity, '5.0', '9.8', 'today', repo, {'extensions': tag})
    job.set_result([Scan(repo, 'today', '5.0-', None, 1, [build], True, 0.1)])
    digest = 'sha256:' + 'a' * 64
    ref = repo + '@' + digest
    refs = Future()
    refs.set_result({'pullspecs': {'aarch64': ref, 'x86_64': None}})
    resolve = Mock(return_value=refs)
    lookup = Mock(return_value=Future())
    monkeypatch.setattr(app, 'pullspec_job', resolve)
    monkeypatch.setattr(app, 'inventory_job', lookup)
    url = f'/api/streams/5.0/builds/{identity}/kernel?observed=today&role=extensions'
    assert client.get(url + '&arch=other').status_code == 400
    assert client.get(url + '&arch=x86_64').status_code == 404
    assert client.get(url + '&arch=aarch64&digest=wrong').status_code == 409
    lookup.assert_not_called()
    assert client.get(url + '&arch=aarch64&digest=' + digest).status_code == 202
    resolve.assert_called_with(repo, tag, 'today', str(app.app.config['REGISTRY_CONFIG']), False)
    lookup.assert_called_once_with('extensions', 'aarch64', ref, str(app.app.config['REGISTRY_CONFIG']), False)


def test_refresh_rechecks_only_selected_group(history, monkeypatch, stream):
    from dataclasses import replace
    from threading import Event
    from unittest.mock import Mock

    client, job = history
    repo = stream.repositories[0]
    job.set_result([Scan(repo, 'old', '5.0-', None, 1, [], True, 0.1)])
    other = Future()
    app._scans['5.1'] = ('other', monotonic(), other)
    monkeypatch.setattr(app, '_refreshes', {})
    refreshed = replace(stream, configuration_commit='new-config', from_art=True)
    load = Mock(return_value=refreshed)
    monkeypatch.setattr(app, 'load_stream', load)
    release = Event()

    async def discover(selected, config):
        assert selected == refreshed
        assert release.wait(5)
        build = Publication('new-build', '5.0', '9.8', 'today', repo, {'node': 'new-tag'})
        return [Scan(repo, 'new', '5.0-', None, 1, [build], True, 0.1)]

    monkeypatch.setattr('rhcos_dashboard.tag_index.discover_repositories', discover)
    url = '/api/streams/5.0/refresh'
    assert f'data-url="{url}"' in client.get('/').text
    assert client.post('/api/streams/unknown/refresh').status_code == 404
    assert client.get(url).status_code == 404
    try:
        assert client.post(url).status_code == 202
        assert client.post(url).status_code == 202
        assert client.get(url).status_code == 202
        assert 'data-observed="old"' in client.get('/').text
    finally:
        release.set()
    app._refreshes['5.0'][1].result(timeout=5)
    load.assert_called_once_with(app.app.config['BUILD_DATA'], '5.0')
    result = client.get(url)
    assert result.status_code == 200
    html = client.get(result.json['url']).text
    assert 'data-observed="new"' in html and 'new-build' in html
    assert 'Build source <strong>ART</strong>' in html
    assert app._scans['5.1'][2] is other
    assert client.post(url).status_code == 429


def test_failed_refresh_retains_history(history, monkeypatch, stream):
    from concurrent.futures import wait
    from unittest.mock import AsyncMock

    client, job = history
    job.set_result([Scan(stream.repositories[0], 'old', '5.0-', None, 1, [], True, 0.1)])
    monkeypatch.setattr(app, '_refreshes', {})
    monkeypatch.setattr(app, 'load_stream', lambda checkout, version: stream)
    monkeypatch.setattr(
        'rhcos_dashboard.tag_index.discover_repositories', AsyncMock(side_effect=RuntimeError('private details'))
    )
    url = '/api/streams/5.0/refresh'
    client.post(url)
    wait([app._refreshes['5.0'][1]], timeout=5)
    result = client.get(url)
    assert result.status_code == 503 and 'private details' not in result.text
    assert 'data-observed="old"' in client.get('/').text


def test_os_contents_fetches_packages_only_for_observed_node(history, monkeypatch):
    from dataclasses import asdict
    from unittest.mock import Mock

    from rhcos_dashboard.packages import parse_inventory

    client, job = history
    repo = 'quay.io/org/repo'
    build = Publication('5.0-9.8-202612161011', '5.0', '9.8', 'today', repo, {'node': 'node-tag'})
    job.set_result([Scan(repo, 'today', '5.0-', None, 1, [build], True, 0.1)])
    digest = 'sha256:' + 'a' * 64
    ref = f'{repo}@{digest}'
    refs = Future()
    refs.set_result({'pullspecs': {'aarch64': ref, 's390x': None}})
    resolve = Mock(return_value=refs)
    inventory = Future()
    lookup = Mock(return_value=inventory)
    monkeypatch.setattr(app, 'pullspec_job', resolve)
    monkeypatch.setattr(app, 'inventory_job', lookup)
    base = f'/streams/5.0/builds/{build.id}'
    contents = base + '/contents?observed=today'
    html = client.get('/').text
    assert 'target="_blank" rel="noopener"' in html and f'href="/builds/{build.id}"' in html
    assert 'Node RPMs' not in html
    assert client.get(contents + '&role=unknown').status_code == 400
    assert '/packages?' not in html and 'contents.js' not in html
    assert client.get(base + '/contents?observed=old').status_code == 409
    assert client.get(contents.replace(build.id, 'unknown')).status_code == 404
    tab = client.get(contents)
    assert tab.status_code == 200 and 'contents.js' in tab.text
    assert '<code>quay.io/org/repo:node-tag</code>' in tab.text
    url = '/api' + base + '/packages?observed=today'
    assert url + '&amp;format=records' in tab.text
    assert '<details class="platform">' in tab.text and '<th scope="col">EVR</th>' in tab.text
    assert 'RPM arch' not in tab.text
    assert client.get(url).status_code == 400
    url += '&arch=aarch64&digest=' + digest
    assert client.get(url + '&role=extensions').status_code == 404
    assert client.get(url + '&role=unknown').status_code == 400
    assert client.get(url.replace('today', 'expired')).status_code == 409
    resolve.assert_not_called()
    assert client.get(url.replace('aarch64', 's390x')).status_code == 404
    assert client.get(url.replace(digest, 'sha256:' + 'b' * 64)).status_code == 409
    lookup.assert_not_called()
    assert client.get(url).status_code == 202
    packages = parse_inventory(
        'node', 'aarch64', {'rpmdb.pkglist': [['zlib', 1, '2', '3', 'aarch64'], ['basesystem', 0, '1', '2', 'noarch']]}
    )
    inventory.set_result({'packages': packages, 'kernels': [], 'package_count': 2})
    assert client.get(url.replace('/packages?', '/kernel?')).json == {'kernels': [], 'package_count': 2}
    assert client.get(url).json == {
        'pullspec': ref,
        'image_arch': 'aarch64',
        'packages': ['basesystem-0:1-2.noarch', 'zlib-1:2-3.aarch64'],
    }
    assert client.get(url + '&format=records').json['packages'] == [asdict(packages[1]), asdict(packages[0])]
    lookup.assert_called_with('node', 'aarch64', ref, str(app.app.config['REGISTRY_CONFIG']), False)


def test_os_contents_handles_missing_node(history):
    client, job = history
    build = Publication('5.0-9.8-202612161011', '5.0', '9.8', 'today', 'quay.io/org/repo', {'extensions': 'tag'})
    job.set_result([Scan(build.repository, 'today', '5.0-', None, 1, [build], True, 0.1)])
    tab = client.get(f'/streams/5.0/builds/{build.id}/contents?observed=today')
    assert 'No node image' in tab.text and 'contents.js' not in tab.text
    html = client.get('/').text
    assert 'Extensions RPMs' not in html and 'Compare RPMs' in html


@pytest.mark.parametrize('rpms', [{}, {'libatomic': '1:14.2.1-8.el10.aarch64'}])
def test_extensions_tab_uses_extensions_manifest_and_inventory(history, monkeypatch, rpms):
    from unittest.mock import Mock

    from rhcos_dashboard.packages import parse_inventory

    client, job = history
    repo = 'quay.io/org/repo'
    build = Publication('5.0-9.8-202612161011', '5.0', '9.8', 'today', repo, {'node': 'base', 'extensions': 'extra'})
    job.set_result([Scan(repo, 'today', '5.0-', None, 1, [build], True, 0.1)])
    base = f'/streams/5.0/builds/{build.id}'
    html = client.get('/').text
    assert 'Node RPMs' not in html and 'Extensions RPMs' not in html and '<th>Packages</th>' not in html
    assert html.count(f'href="/builds/{build.id}"') == 1
    tab = client.get(base + '/contents?observed=today&role=extensions')
    assert 'Multi-arch manifest' in tab.text and 'Filter extension RPMs' in tab.text
    assert '<code>quay.io/org/repo:extra</code>' in tab.text and 'Extensions RPMs' in tab.text
    assert '/pullspecs/extensions?' in tab.text and 'format=records&amp;role=extensions' in tab.text

    parent = repo + '@sha256:' + 'b' * 64
    digest = 'sha256:' + 'a' * 64
    child = repo + '@' + digest
    refs = Future()
    refs.set_result({'list_pullspec': parent, 'pullspecs': {'aarch64': child}})
    resolve = Mock(return_value=refs)
    inventory = Future()
    inventory.set_result({'packages': parse_inventory('extensions', 'aarch64', rpms)})
    lookup = Mock(return_value=inventory)
    monkeypatch.setattr(app, 'pullspec_job', resolve)
    monkeypatch.setattr(app, 'inventory_job', lookup)
    url = '/api' + base + '/packages?observed=today&role=extensions&arch=aarch64&digest='
    assert client.get(url + parent.split('@')[1]).status_code == 409
    lookup.assert_not_called()
    result = client.get(url + digest)
    assert result.json['packages'] == (['libatomic-1:14.2.1-8.el10.aarch64'] if rpms else [])
    config = str(app.app.config['REGISTRY_CONFIG'])
    resolve.assert_called_with(repo, 'extra', 'today', config, False)
    lookup.assert_called_once_with('extensions', 'aarch64', child, config, False)


@pytest.mark.parametrize('query', ['4.22.9.8.202611200836-0', '4.22-9.8-202611200836'])
def test_search_finds_older_build_across_streams(history, stream, query):
    from dataclasses import replace

    client, default_job = history
    target = replace(stream, version='4.22')
    app._catalog_job[1].result().streams[target.version] = target
    job = Future()
    app._scans[target.version] = (target.configuration_commit, monotonic(), job)
    params = {'stream': '5.0', 'build': f' {query} '}
    waiting = client.get('/', query_string=params)
    assert waiting.status_code == 202 and 'Looking up OpenShift 4.22' in waiting.text
    repo = target.repositories[0]
    identity = '4.22-9.8-202611200836'
    tags = {'node': f'{identity}-node-image', 'extensions': f'{identity}-node-image-extensions'}
    builds = [
        Publication(f'4.22-9.8-20261121083{i}', '4.22', '9.8', f'2026-11-21T08:3{i}', repo, {'node': 'later'})
        for i in range(5)
    ]
    builds.append(Publication(identity, '4.22', '9.8', '2026-11-20T08:36', repo, tags))
    job.set_result([Scan(repo, 'observed', '4.22-', None, 1, builds, True, 1.0)])
    response = client.get('/', query_string=params)
    assert response.status_code == 200 and not default_job.done()
    assert response.text.count('class="toggle"') == 1
    assert f'aria-expanded="true"><code>{identity}</code>' in response.text
    assert '<tr id="build-1-1">' in response.text
    assert all(f'{repo}:{tag}' in response.text for tag in tags.values())
    assert 'View all builds' in response.text and 'id="load-more"' not in response.text
    assert '20261121083' not in response.text
    assert 'observed=observed' in response.text
    assert client.get('/?stream=4.22').text.count('class="toggle"') == 1


@pytest.mark.parametrize('complete', [True, False])
def test_search_miss_distinguishes_incomplete_scan(history, complete):
    client, job = history
    job.set_result([Scan('quay.io/org/repo', 'now', '5.0-', None, 1, [], complete, 0.1)])
    result = client.get('/?build=5.0.10.2.202612161011-0')
    assert result.status_code == 200 and 'No match for' in result.text
    assert ('scan was incomplete' in result.text) is not complete
    assert 'id="load-more"' not in result.text


@pytest.mark.parametrize(
    'query', ['invalid', '5.0.9.8.202602290836-0', '5.0.9.8.202611200836-1', '5.0-9.8-202611202460']
)
def test_invalid_build_search(history, query):
    client, _ = history
    result = client.get('/', query_string={'build': query})
    assert result.status_code == 400 and 'Enter a build ID' in result.text
    assert 'Retry in 30 seconds' not in result.text


def test_build_search_unsupported_stream(history):
    client, _ = history
    result = client.get('/?build=8.1.10.2.202612161011-0')
    assert result.status_code == 404 and 'OpenShift 8.1 is not an available' in result.text


def test_report_is_shareable_and_polls_all_platforms(history, monkeypatch):
    from unittest.mock import Mock

    from rhcos_dashboard.packages import parse_inventory

    client, scans = history
    identity = '5.0-9.8-202612161011'
    repo = 'quay.io/org/repo'
    publication = Publication(
        identity, '5.0', '9.8', '2026-12-16T10:11:00+00:00', repo, {'node': 'base', 'extensions': 'extra'}
    )
    api = '/api/builds/5.0.9.8.202612161011-0'
    assert client.get('/builds/' + identity).status_code == 200
    response = client.get(api)
    assert response.status_code == 202 and response.headers['Retry-After'] == '2'
    scans.set_result([Scan(repo, 'today', '', None, 1, [publication], True, 0.1)])
    assert client.get('/api/streams').json['streams'] == ['5.0']
    assert client.get('/api/streams/5.0/builds').json['builds'][0]['url'] == '/builds/' + identity
    assert client.get(api + '?observed=expired').status_code == 409
    assert client.get(api + '?compare=' + identity).status_code == 400
    assert client.get('/api/builds/invalid').status_code == 400
    assert client.get('/api/builds/5.0-9.8-202612161012').status_code == 404

    def done(value):
        job = Future()
        job.set_result(value)
        return job

    pullspecs = {'x86_64': repo + '@sha256:' + 'a' * 64, 'aarch64': repo + '@sha256:' + 'b' * 64}
    monkeypatch.setattr(app, 'pullspec_job', lambda *_: done({'pullspecs': pullspecs}))
    lookup = Mock(return_value=Future())
    monkeypatch.setattr(app, 'inventory_job', lookup)
    monkeypatch.setattr(app, '_evidence_jobs', {})
    candidate = dict(
        arches=['aarch64'], kernels=['kernel-devel-5.14-69.el9'], packages=['kernel'], pinned=False, target='stream'
    )
    source = Mock(return_value=done({'dtks': [candidate], 'assemblies': [], 'nightlies': [], 'brew': {}, 'errors': []}))
    monkeypatch.setattr(app.evidence, 'lookup_job', source)
    images = client.get(api + '?view=images').json['images']
    assert images['node']['manifest'] == repo + ':base'
    lookup.assert_not_called()
    assert client.get(api).status_code == 202
    assert lookup.call_count == 4
    packages = parse_inventory(
        'node', 'aarch64', {'rpmdb.pkglist': [['kernel-core', None, '5.14', '68.el9', 'aarch64']]}
    )
    lookup.return_value.set_result({'packages': packages})
    assert client.get(api + '?view=splits').status_code == 200
    source.assert_not_called()
    with monkeypatch.context() as patch:
        analyze = Mock(wraps=app.analyze)
        patch.setattr(app, 'analyze', analyze)
        details = client.get(api + '?view=evidence').json
        assert details['dtks'][0]['unmatched'] == ['kernel-devel-5.14-68.el9']
        assert details['images']['node']['platforms']['aarch64']['kernels']
        analyze.assert_not_called()
    updated = {**candidate, 'kernels': ['kernel-devel-5.14-68.el9']}
    source.return_value = done({**source.return_value.result(), 'dtks': [updated]})
    result = client.get(api).json
    assert result['dtks'][0]['unmatched'] == []
    assert result['id'] == identity
    platform = result['images']['node']['platforms']['aarch64']
    assert platform['kernels'][0]['brew']['status'] == 'unknown'
    assert 'packages' not in platform
    assert (
        client.get(api + '?packages=1').json['images']['node']['platforms']['aarch64']['packages'][0]['name']
        == 'kernel-core'
    )
    assert source.call_count == 3


def test_latest_then_two_batches_and_partial_page(history):
    import re

    client, job = history
    repo = 'quay.io/org/repo'
    builds = [
        Publication(f'5.0-9.8-2026121610{i:02}', '5.0', '9.8', f'2026-12-16T10:{i:02}', repo, {'node': 'tag'})
        for i in range(9)
    ]
    job.set_result([Scan(repo, 'today', '', None, 1, builds, True, 0.1)])
    seen = []
    for page, count in enumerate([1, 3, 3, 2], start=1):
        response = client.get('/', query_string={'page': page, 'observed': 'today'})
        ids = re.findall(r'<button class="toggle"[^>]*><code>([^<]+)</code>', response.text)
        assert len(ids) == count
        assert ('id="load-more"' in response.text) == (page < 4)
        seen.extend(ids)
    assert seen == [build.id for build in reversed(builds)]
    assert client.get('/?page=5').status_code == 404


def test_old_hostname_redirects_preserve_queries_and_migrate_contents(monkeypatch):
    client = app.app.test_client()
    old = 'https://layered-rhcos-layered-rhcos.example.org'
    new = 'https://layered-rhcos.example.org'
    monkeypatch.setitem(app.app.config, 'LEGACY_HOST', old.removeprefix('https://'))
    monkeypatch.setitem(app.app.config, 'PUBLIC_HOST', new.removeprefix('https://'))
    for path in ['/', '/?stream=4.22', '/?build=4.22.9.8.202611200836-0', '/api/streams/4.22/builds?observed=abc%2B00']:
        response = client.get(path, base_url=old)
        assert response.status_code == 308 and response.location == new + path
    path = '/streams/4.22/builds/4.22-9.8-202611200836/contents?observed=old&role=extensions'
    assert client.get(path, base_url=old).location == new + '/builds/4.22-9.8-202611200836'
    assert client.post('/api/streams/4.22/refresh', base_url=old).status_code == 308
    assert client.get('/healthz', base_url=new).status_code == 200
    assert client.get('/healthz').status_code == 200


def test_dual_rhel_latest_then_older(history, stream):
    client, job = history
    repo = stream.repositories[0]
    builds = [
        Publication(f'build-{i}', '5.0', rhel, str(i), repo, {'node': 'node'})
        for i, rhel in enumerate(['10.2', '9.8', '10.2', '9.8', '9.8'])
    ]
    job.set_result([Scan(repo, 'today', '', None, 1, builds, True, 0.1)])
    first = client.get('/').text
    second = client.get('/?page=2').text
    for i in range(5):
        assert (f'<code>build-{i}</code>' in first) == (i in (4, 2))
        assert (f'<code>build-{i}</code>' in second) == (i not in (4, 2))


def test_cached_build_preview_without_javascript(monkeypatch):
    identity = '4.22-9.8-202611200836'
    preview = {'id': identity, 'verdict': '64K / base split · aarch64', 'description': 'kernel-core 687.68.1'}
    monkeypatch.setattr(app.cache, 'get', lambda key: preview)
    page = app.app.test_client().get('/builds/' + identity)
    assert 'property="og:title"' in page.text and preview['description'] in page.text
    assert '<title>64K / base split · aarch64' in page.text


def test_navigation_rechecks_quay_and_preserves_previous_page(history, stream, monkeypatch):
    from unittest.mock import AsyncMock

    client, old = history
    repo = stream.repositories[0]
    old.set_result([Scan(repo, 'before', '', None, 1, [], True, 1)])
    discover = AsyncMock(return_value=[Scan(repo, 'after', '', None, 1, [], True, 1)])
    monkeypatch.setattr('rhcos_dashboard.tag_index.discover_repositories', discover)
    client.get('/', headers={'Sec-Fetch-Mode': 'navigate'})
    app._scans['5.0'][2].result(timeout=3)
    assert 'data-observed="after"' in client.get('/').text
    assert app._history(stream, 'before') is old
    discover.assert_awaited_once()


def test_failed_scan_metric(monkeypatch):
    from unittest.mock import Mock

    import pytest

    monkeypatch.setattr(app, '_scan_counts', dict(failed=0))
    monkeypatch.setattr(app, 'scan_stream', Mock(side_effect=TimeoutError))
    with pytest.raises(TimeoutError):
        app._scan_stream(None)
    assert b'rhcos_scans_total{result="failed"} 1' in app.app.test_client().get('/metrics').data


def test_stream_renders_completed_split_from_memory_and_redis(history, stream, monkeypatch):
    from rhcos_dashboard.packages import parse_inventory

    client, job = history
    repo = 'quay.io/org/repo'
    identity = '5.0-9.8-202612161015'
    tags = {'node': 'base', 'extensions': 'extra'}
    build = Publication(identity, '5.0', '9.8', 'today', repo, tags)
    job.set_result([Scan(repo, 'today', '', None, 1, [build], True, 0.1)])
    monkeypatch.setattr(app, '_summaries', {})
    images = {role: {'manifest': f'{repo}:{tag}', 'platforms': {}} for role, tag in tags.items()}
    for arch in stream.arches:
        packages = parse_inventory('node', arch, {'rpmdb.pkglist': [['kernel-core', None, '5.14', '68.el9', arch]]})
        images['node']['platforms'][arch] = {'packages': packages}
    checks = {'issues': [], 'unavailable': ['aarch64 extensions']}
    app._remember_summary(identity, images, checks, stream)
    assert not app._summaries
    assert 'Loading kernel inventories and build checks…' in client.get('/builds/' + identity).text
    assert 'Expand for split check' in client.get('/?stream=5.0').text
    checks['unavailable'] = []
    app._remember_summary(identity, images, checks, stream)
    for source in ('memory', 'redis'):
        if source == 'redis':
            store = {'summary:v2:' + identity: app._summaries.pop(identity)}
            monkeypatch.setattr(app.cache, 'get', store.get)
        html = client.get('/?stream=5.0').text
        details = client.get('/builds/' + identity).text.split('id="split"', 1)[1].split('id="matrix"', 1)[0]
        assert 'No kernel split detected' in details
        assert 'Checking DTK compatibility and Brew availability…' in details
        assert 'Expand for split check' not in html
        assert 'No kernel split detected' in html and '5.14-68.el9' in html
        assert 'data-complete="true"' in html and 'Loading kernel…' not in html
    tags['extensions'] = 'changed'
    assert 'data-complete="true"' not in client.get('/?stream=5.0').text


def test_collapsed_dtk_uses_only_node(history, monkeypatch):
    from unittest.mock import Mock

    from rhcos_dashboard.packages import parse_inventory

    client, job = history
    identity = '5.0-9.8-202612161015'
    build = Publication(identity, '5.0', '9.8', 'today', 'quay.io/org/repo', {'node': 'base', 'extensions': 'extra'})
    job.set_result([Scan(build.repository, 'today', '', None, 1, [build], True, 0.1)])
    manifest = Future()
    manifest.set_result({'pullspecs': {'x86_64': 'ref'}})
    manifests = Mock(return_value=manifest)
    monkeypatch.setattr(app, 'pullspec_job', manifests)
    inventory = Future()
    inventory.set_result(
        {
            'packages': parse_inventory(
                'node', 'x86_64', {'rpmdb.pkglist': [['kernel-core', None, '6.12.0', '211.84.1.el10_2', 'x86_64']]}
            )
        }
    )
    monkeypatch.setattr(app, 'inventory_job', Mock(return_value=inventory))
    monkeypatch.setattr(app, '_evidence_jobs', {})
    monkeypatch.setattr(
        app.evidence,
        'stream_candidate',
        lambda *_: {
            'dtks': [dict(arches=['x86_64'], packages=['kernel'], kernels=['kernel-devel-6.12.0-211.86.1.el10_2'])]
        },
    )
    api = f'/api/builds/{identity}?view=dtk'
    result = client.get(api)
    if result.status_code == 202:
        next(iter(app._evidence_jobs.values())).result(timeout=2)
        result = client.get(api)
    assert result.json['dtks'][0]['unmatched'] == ['kernel-devel-6.12.0-211.84.1.el10_2']
    assert all(call.args[1] == 'base' for call in manifests.call_args_list)


def test_brew_links_need_only_one_platform(history, monkeypatch):
    from unittest.mock import Mock

    from rhcos_dashboard.packages import parse_inventory

    client, scans = history
    repo = 'quay.io/org/repo'
    build = Publication('5.0-9.8-202612161011', '5.0', '9.8', 'today', repo, {'node': 'base', 'extensions': 'extra'})
    scans.set_result([Scan(repo, 'today', '', None, 1, [build], True, 0.1)])
    digest = 'sha256:' + 'a' * 64
    manifest = Future()
    manifest.set_result({'pullspecs': {'x86_64': repo + '@' + digest}})
    monkeypatch.setattr(app, 'pullspec_job', lambda *_: manifest)
    inventory = Future()
    inventory.set_result(
        {
            'packages': parse_inventory(
                'node', 'x86_64', {'rpmdb.pkglist': [['kernel-core', None, '6.12', '1', 'x86_64']]}
            )
        }
    )
    lookup = Mock(return_value=inventory)
    monkeypatch.setattr(app, 'inventory_job', lookup)
    pending = Future()
    brew = Mock(return_value={'kernel-core-6.12-1.x86_64': pending})
    monkeypatch.setattr(app.evidence, 'brew_jobs', brew)
    base = f'/api/streams/5.0/builds/{build.id}'
    args = f'?role=node&arch=x86_64&digest={digest}&observed=today&brew=1'
    assert client.get(base + '/kernel' + args).status_code == 202
    pending.set_result({'status': 'recorded', 'url': 'https://brew.example/1'})
    for endpoint in ('kernel', 'packages'):
        result = client.get(f'{base}/{endpoint}{args}').json
        assert result['kernels'][0]['brew']['url'] == 'https://brew.example/1'
    assert all(call.args[:2] == ('node', 'x86_64') for call in lookup.call_args_list)
    brew.assert_called_with(('kernel-core-6.12-1.x86_64',), False)


def test_browser_build_shell_does_not_wait_for_data(monkeypatch):
    from unittest.mock import Mock

    identity = '5.1-9.8-202612241123'
    client = app.app.test_client()
    monkeypatch.setattr(app, '_summaries', {})
    lookup = Mock(return_value={'id': identity, 'verdict': 'No kernel split detected'})
    monkeypatch.setattr(app, '_read_summary', lookup)
    monkeypatch.setattr(app, '_catalog', Mock(side_effect=AssertionError('unexpected catalog lookup')))
    headers = {'Sec-Fetch-Mode': 'navigate'}
    page = client.get('/builds/' + identity, headers=headers)
    assert page.status_code == 200
    assert f'<h1>{identity}</h1>' in page.text
    assert '<th>Node kernel</th>' in page.text
    assert '<summary><strong>Build identity</strong></summary>' in page.text
    for label in ('Source commit', 'Base OS build', 'Base OS configuration', 'Node ART NVR', 'Extensions ART NVR'):
        assert f'<th scope="row">{label}</th>' in page.text
    for role in ('node', 'extensions'):
        assert f'<tr id="{role}">' in page.text
        assert f'<th scope="row">{role.capitalize()} manifest</th>' in page.text
    assert 'Resolving image pullspecs…' in page.text
    assert '<style>' in page.text and '<script defer' in page.text
    url = f'/api/builds/{identity}/summary'
    assert f'data-summary="{url}"' in page.text
    assert 'data-summary=' not in client.get('/builds/' + identity + '?observed=old', headers=headers).text
    lookup.assert_not_called()
    assert client.get(url).json['preview']['id'] == identity
    assert client.get('/api/builds/bad/summary').status_code == 400
