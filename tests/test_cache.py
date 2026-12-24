import json
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from redis.exceptions import ConnectionError

from rhcos_dashboard import cache, evidence, history
from rhcos_dashboard.inspection import Inventory
from rhcos_dashboard.packages import parse_inventory

REPO = 'quay.io/org/repo'
TAG = '5.0-9.8-202612161011-node-image'
REF = f'{REPO}@sha256:{"d" * 64}'
PREFIX = 'appdata:layered-rhcos:v1:'


@pytest.fixture
def shared(monkeypatch):
    entries = {}

    client = MagicMock()
    client.get.side_effect = entries.get
    client.mget.side_effect = lambda keys: [entries.get(key) for key in keys]
    client.pipeline.return_value.__enter__.return_value = client

    def save(key, value, *, ex):
        assert ex == 2_592_000
        assert key.startswith(PREFIX)
        assert isinstance(json.loads(value), dict)
        entries[key] = value

    client.set.side_effect = save
    monkeypatch.setenv('REDIS_AUTH_TOKEN', 'test-only')
    monkeypatch.setattr(cache.Redis, 'from_url', Mock(return_value=client))
    history._inventory.cache_clear()
    evidence._brew_jobs.clear()
    evidence._toolkit_nvr.cache_clear()
    yield entries
    history._inventory.cache_clear()
    evidence._brew_jobs.clear()
    evidence._toolkit_nvr.cache_clear()


def test_cache_disabled_without_password(monkeypatch):
    connect = Mock()
    monkeypatch.setattr(cache.Redis, 'from_url', connect)
    assert cache.get('absent') is None
    cache.put('absent', {})
    connect.assert_not_called()


def test_new_scan_reads_shared_manifest_without_oc(shared, monkeypatch):
    resolve = AsyncMock(return_value=(None, {'aarch64': REF}, {'aarch64': {'created': 'test'}}))
    monkeypatch.setattr(history, 'resolve_pullspecs', resolve)
    first = history.pullspec_job(REPO, TAG, 'first', 'config', False).result(timeout=2)
    assert first['pullspecs']['aarch64'] == REF
    assert list(shared) == [f'{PREFIX}manifest:v2:{REPO}:{TAG}']
    assert history.pullspec_job(REPO, TAG, 'later', 'other-config', False).result(timeout=2) == first
    # Reads must not renew the original expiry.
    assert cache._client().set.call_count == 1
    resolve.assert_awaited_once()
    history._pullspecs(REPO, TAG + '-extensions', 'config')
    assert resolve.await_count == 2


@pytest.mark.parametrize(
    'role,doc',
    [
        ('extensions', {}),
        ('extensions', {'libatomic': '1:14.2.1-8.el10.aarch64'}),
        (
            'node',
            {'rpmdb.pkglist': [['kernel-core', None, '5.14', '1.el9', 'aarch64'], ['example', 2, '1', '2', 'noarch']]},
        ),
    ],
)
def test_inventory_survives_local_cache_loss(shared, monkeypatch, role, doc):
    packages = parse_inventory(role, 'aarch64', doc)
    extract = AsyncMock(return_value=Inventory('complete', packages, 1.0))
    monkeypatch.setattr(history, 'extract_inventory', extract)
    first = history._inventory_data(role, 'aarch64', REF, 'config')
    history._inventory.cache_clear()
    assert history._inventory_data(role, 'aarch64', REF, 'other-config') == first
    extract.assert_awaited_once()
    assert list(shared) == [f'{PREFIX}inventory:{role}:aarch64:{REF}']
    assert cache.get(f'inventory:{role}:x86_64:{REF}') is None
    assert cache.get(f'inventory:{role}:aarch64:{REF[:-1]}c') is None


def test_errors_never_written_and_corrupt_entries_replaced(shared, monkeypatch):
    monkeypatch.setattr(history, 'resolve_pullspecs', AsyncMock(side_effect=TimeoutError()))
    assert 'error' in history._pullspecs(REPO, TAG, 'config')
    packages = parse_inventory('node', 'aarch64', {'rpmdb.pkglist': [['kernel', 0, '5.14', '1', 'aarch64']]})
    extract = AsyncMock(side_effect=[Inventory('timeout', None, 2), Inventory('complete', packages, 1)])
    monkeypatch.setattr(history, 'extract_inventory', extract)
    assert history._inventory_data('node', 'aarch64', REF, 'config') == {'error': 'timeout'}
    assert not shared
    key = f'{PREFIX}inventory:node:aarch64:{REF}'
    shared[key] = b'corrupt'
    assert history._inventory_data('node', 'aarch64', REF, 'config')['packages'] == packages
    assert json.loads(shared[key])['packages'] == [
        {'name': 'kernel', 'epoch': 0, 'version': '5.14', 'release': '1', 'arch': 'aarch64'}
    ]


@pytest.mark.parametrize('operation', ['get', 'set'])
def test_redis_outage_does_not_block_collection_or_log_credentials(shared, monkeypatch, caplog, operation):
    client = cache._client()
    getattr(client, operation).side_effect = ConnectionError('sensitive detail')
    monkeypatch.setattr(history, 'extract_inventory', AsyncMock(return_value=Inventory('complete', [], 1)))
    assert history._inventory_data('extensions', 'aarch64', REF, 'config')['package_count'] == 0
    assert cache.get('other') is None
    assert client.get.call_count == 1
    assert 'Redis unavailable' in caplog.text and 'sensitive detail' not in caplog.text


def test_dtk_cache_is_digest_specific(shared, monkeypatch):
    ref = 'quay.io/openshift-release-dev/ocp-v4.0-art-dev@sha256:' + '1' * 64
    labels = {'com.redhat.component': 'driver-toolkit-container', 'version': 'v5.0', 'release': '1'}
    run = Mock(return_value=json.dumps({'config': {'config': {'Labels': labels}}}))
    monkeypatch.setattr(evidence.subprocess, 'check_output', run)
    assert evidence._toolkit_nvr(ref) == 'driver-toolkit-container-v5.0-1'
    evidence._brew_jobs.clear()
    evidence._toolkit_nvr.cache_clear()
    assert evidence._toolkit_nvr(ref) == 'driver-toolkit-container-v5.0-1'
    assert list(shared) == [PREFIX + 'dtk:' + ref]
    run.assert_called_once()


def test_old_empty_extensions_are_rechecked(shared, monkeypatch):
    key = f'{PREFIX}inventory:extensions:aarch64:{REF}'
    shared[key] = b'{"packages":[]}'
    packages = parse_inventory('extensions', 'aarch64', {'kernel': '6.12-1.el10.aarch64'})
    extract = AsyncMock(return_value=Inventory('complete', packages, 1))
    monkeypatch.setattr(history, 'extract_inventory', extract)
    assert history._inventory('extensions', 'aarch64', REF, 'config').packages == packages
    assert json.loads(shared[key])['packages'][0]['name'] == 'kernel'


def test_nightly_pins_survive_restart(shared, monkeypatch):
    tag = '5.1.0-0.nightly-2026-12-23-232321'
    download = Mock(return_value=f'Name: {tag}\n  rhel-coreos {REF}\n'.encode())
    monkeypatch.setattr(evidence, '_nightly_download', download)
    for _ in range(2):
        evidence._payload.cache_clear()
        assert evidence._payload(tag) == {'rhel-coreos': REF}
    download.assert_called_once()
    evidence._payload.cache_clear()


def test_confirmed_brew_records_survive_restart(shared, monkeypatch):
    from io import BytesIO
    from xmlrpc.client import dumps

    response = BytesIO(dumps(([[{'id': 17, 'build_id': 42}]],), methodresponse=True).encode())
    fetch = Mock(return_value=response)
    monkeypatch.setattr(evidence, 'urlopen', fetch)
    for _ in range(2):
        evidence._brew_jobs.clear()
        assert evidence.brew_records(('kernel-1-1.x86_64',))['kernel-1-1.x86_64']['build_id'] == 42
    fetch.assert_called_once()
    evidence._brew_jobs.clear()


def test_assembly_cache_tracks_revision(shared, monkeypatch, stream):
    from dataclasses import replace

    from rhcos_dashboard.discovery import Publication

    releases = Mock(return_value={})
    monkeypatch.setattr(evidence, '_releases', releases)
    build = Publication('test', '5.0', '9.8', 'today', REPO)
    for config in (stream, stream, replace(stream, configuration_commit='updated')):
        assert evidence._assemblies(config, build, {}, {('node', 'aarch64'): REF}, None) == []
    assert releases.call_count == 2


def test_brew_only_queries_missing_nvras(shared, monkeypatch):
    a, b, c = 'kernel-1-1.aarch64', 'kernel-1-1.x86_64', 'kernel-2-1.x86_64'
    record = {'status': 'recorded', 'url': 'https://brew.example/1'}
    lookup = Mock(side_effect=[{a: record, b: {'status': 'draft'}}, {b: {'status': 'not found'}, c: record}])
    monkeypatch.setattr(evidence, '_brew', lookup)
    assert evidence.brew_records((a, b))[a] == record
    evidence._brew_jobs.clear()
    assert evidence.brew_records((a, b, c))[a] == record
    lookup.assert_called_with((b, c))
    assert set(shared) == {PREFIX + 'brew:' + a, PREFIX + 'brew:' + c}


def test_overlapping_brew_lookups_reuse_inflight_jobs(shared, monkeypatch):
    from threading import Event

    release = Event()
    a, b = 'kernel-1-1.aarch64', 'kernel-1-1.x86_64'

    def lookup(rpms):
        if a in rpms:
            assert release.wait(3)
        return {rpm: {'status': 'recorded', 'url': 'https://brew.example/1'} for rpm in rpms}

    monkeypatch.setattr(evidence, '_brew', lookup)
    first = evidence.brew_jobs((a,))
    try:
        second = evidence.brew_jobs((a, b))
        assert first[a] is second[a]
        assert second[b].result(timeout=2)['status'] == 'recorded'
    finally:
        release.set()
    assert first[a].result(timeout=2)['status'] == 'recorded'
