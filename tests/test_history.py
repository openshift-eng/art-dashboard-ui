import asyncio
import json
from threading import Barrier
from unittest.mock import AsyncMock

import pytest

from rhcos_dashboard import history, inspection
from rhcos_dashboard.discovery import discover_repositories
from rhcos_dashboard.packages import parse_inventory

REPO = 'quay.io/org/repo'
TAG = '5.0-9.8-202612161011-node-image'
DIGEST = 'sha256:' + '1' * 64


@pytest.fixture(autouse=True)
def reset_jobs(monkeypatch):
    monkeypatch.setattr(history, '_jobs', {})
    history._inventory.cache_clear()
    yield
    history._inventory.cache_clear()


def test_background_inventory_job_deduplicates_and_reuses_inventory(monkeypatch):
    info = AsyncMock(return_value=json.dumps({'config': {'architecture': 'amd64'}, 'digest': DIGEST}))
    monkeypatch.setattr(inspection.oc_image_info, 'oc_image_info__cached_async', info)
    rpms = parse_inventory(
        'node',
        'x86_64',
        {
            'rpmdb.pkglist': [
                ['kernel', 0, '5.14.0', '42.el9', 'x86_64'],
                ['kernel-core', 0, '5.14.0', '42.el9', 'x86_64'],
            ]
        },
    )
    extract = AsyncMock(return_value=inspection.Inventory('complete', rpms, 1))
    monkeypatch.setattr(history, 'extract_inventory', extract)
    job = history.pullspec_job(REPO, TAG, 'today', '/config', False)
    assert history.pullspec_job(REPO, TAG, 'today', '/config', False) is job
    refs = job.result(timeout=3)['pullspecs']
    assert job.result()['list_pullspec'] is None
    assert refs['x86_64'] == f'{REPO}@{DIGEST}' and refs['aarch64'] is None
    result = history.inventory_job('node', 'x86_64', refs['x86_64'], '/config', False).result(timeout=3)
    assert result['kernels'][:1] == [
        {'name': 'kernel-core', 'version': '5.14.0-42.el9', 'nevra': 'kernel-core-0:5.14.0-42.el9.x86_64'}
    ]
    info.assert_awaited_once_with(f'{REPO}:{TAG}', '--show-multiarch', registry_config='/config')
    assert history.pullspec_job(REPO, TAG, 'later', '/config', False).result(timeout=3)['pullspecs'] == refs
    assert history.inventory_job('node', 'x86_64', refs['x86_64'], '/config', False).result(timeout=3) == result
    assert info.await_count == 2
    extract.assert_awaited_once_with('node', 'x86_64', f'{REPO}@{DIGEST}', '/config')


def test_failed_lookup_retry(monkeypatch):
    resolve = AsyncMock(side_effect=[ChildProcessError('private'), (None, {'x86_64': f'{REPO}@{DIGEST}'}, {})])
    monkeypatch.setattr(history, 'resolve_pullspecs', resolve)
    monkeypatch.setattr(
        history, 'extract_inventory', AsyncMock(return_value=inspection.Inventory('missing metadata', None, 1))
    )
    job = history.pullspec_job(REPO, TAG, 'today', '/config', False)
    assert job.result(timeout=3) == {'error': 'Image unavailable'}
    assert history.pullspec_job(REPO, TAG, 'today', '/config', False) is job
    retry = history.pullspec_job(REPO, TAG, 'today', '/config', True)
    ref = retry.result(timeout=3)['pullspecs']['x86_64']
    assert history.inventory_job('node', 'x86_64', ref, '/config', False).result(timeout=3) == {
        'error': 'missing metadata'
    }


def test_inventory_jobs_overlap(monkeypatch):
    barrier = Barrier(2, timeout=3)

    def lookup(*args):
        barrier.wait()
        return {'kernels': []}

    monkeypatch.setattr(history, '_inventory_data', lookup)
    jobs = [history.inventory_job('node', 'x86_64', ref, '/config', False) for ref in ('ref1', 'ref2')]
    assert all(j.result(timeout=4) == {'kernels': []} for j in jobs)


@pytest.mark.asyncio
async def test_concurrent_registry_scans(monkeypatch, stream, tmp_path):
    from dataclasses import replace

    barrier = asyncio.Barrier(2)

    async def scan(client, config, repo, *args, **kwargs):
        await asyncio.wait_for(barrier.wait(), timeout=2)
        return repo

    monkeypatch.setattr('rhcos_dashboard.discovery.discover', scan)
    stream = replace(stream, payloads=(stream.payloads[0], replace(stream.payloads[1], repository=REPO)))
    assert await discover_repositories(stream, tmp_path) == list(stream.repositories)


@pytest.mark.parametrize('key,extension', [('rhel-coreos', ''), ('rhel-coreos-extensions', '-extensions')])
def test_per_arch_references_use_child_digests(release, key, extension, monkeypatch):
    records = release['image_info'][key]
    info = AsyncMock(return_value=json.dumps(records))
    monkeypatch.setattr(inspection.oc_image_info, 'oc_image_info__cached_async', info)
    extract = AsyncMock()
    monkeypatch.setattr(history, 'extract_inventory', extract)
    job = history.pullspec_job(REPO, TAG + extension, 'today', '/config', False)
    result = job.result(timeout=3)
    assert result['list_pullspec'] == f'{REPO}@{records[0]["listDigest"]}'
    assert result['pullspecs'] == {
        arch: f'{REPO}@{pin.split("@")[1]}' for arch, pin in release['pins'][key]['images'].items()
    }
    extract.assert_not_called()


def test_distinct_arch_and_role_kernel_records(monkeypatch):
    async def extract(role, arch, ref, config):
        if role == 'extensions':
            doc = {'kernel-rt-core': '6.12.0-3.rt.el10.aarch64'} if arch == 'aarch64' else {}
        else:
            release = '1.el10' if arch == 'aarch64' else '2.el10'
            doc = {
                'rpmdb.pkglist': [
                    ['kernel-core', 0, '6.12.0', release, arch],
                    ['kernel-modules', 0, '6.12.0', release, arch],
                ]
            }
        return inspection.Inventory('complete', parse_inventory(role, arch, doc), 1)

    monkeypatch.setattr(history, 'extract_inventory', extract)

    def result(role, arch):
        return history.inventory_job(role, arch, f'{REPO}@{DIGEST}', '/config', False).result(timeout=3)

    assert result('node', 'aarch64')['kernels'][0]['nevra'] == 'kernel-core-0:6.12.0-1.el10.aarch64'
    assert result('node', 'x86_64')['kernels'][0]['nevra'] == 'kernel-core-0:6.12.0-2.el10.x86_64'
    assert result('node', 'x86_64')['kernels'][1]['name'] == 'kernel-modules'
    assert result('extensions', 'aarch64')['kernels'][0]['nevra'] == 'kernel-rt-core-0:6.12.0-3.rt.el10.aarch64'
    empty = result('extensions', 'x86_64')
    assert not empty['kernels'] and empty['package_count'] == 0


def test_worker_count(monkeypatch):
    name = 'RHCOS_RPM_WORKERS'
    monkeypatch.delenv(name, raising=False)
    assert history._worker_count(name, 8) == 8
    monkeypatch.setenv(name, '6')
    assert history._worker_count(name, 8) == 6
    for invalid in ('0', '-1', '33', 'abc'):
        monkeypatch.setenv(name, invalid)
        with pytest.raises(ValueError, match=name):
            history._worker_count(name, 8)


def test_three_builds_fit_inventory_queue(monkeypatch):
    from threading import Event

    release = Event()
    monkeypatch.setattr(history, '_inventory_data', lambda *_: release.wait(5))
    try:
        jobs = [history.inventory_job('node', 'x86_64', str(i), '', False) for i in range(24)]
        assert all(jobs)
    finally:
        release.set()
    assert all(job.result(timeout=5) for job in jobs)


def test_build_labels_distinguish_base_and_layered_revisions():
    labels = {
        'io.openshift.build.commit.id': 'a' * 40,
        'io.openshift.build.versions': 'machine-os=9.8.20261222-2',
        'vcs-url': 'https://github.com/coreos/rhel-coreos-config',
        'vcs-ref': 'b' * 40,
        'com.redhat.component': 'rhcos-node-image-container',
        'version': 'v5.1.0',
        'release': '202612241123.p2.g44645a4.assembly.stream.el9',
    }
    metadata = inspection._build_labels(labels, 'node')
    assert metadata['commit'] == 'a' * 40
    assert metadata['base_os_build'] == '9.8.20261222-2'
    assert metadata['base_config_revision'] == 'b' * 40
    assert metadata['art_nvr'] == 'rhcos-node-image-container-v5.1.0-202612241123.p2.g44645a4.assembly.stream.el9'
    labels['com.redhat.component'] = 'rhcos-node-extensions-rhel10-container'
    extensions = inspection._build_labels(labels, 'extensions')
    assert extensions['art_nvr'].startswith('rhcos-node-extensions-rhel10-container-')
    assert 'base_os_build' not in extensions and 'base_config_revision' not in extensions
    labels['com.redhat.component'] = 'ubi9-container'
    assert 'art_nvr' not in inspection._build_labels(labels, 'extensions')


def test_base_version_fallback_and_invalid_source():
    metadata = inspection._build_labels(
        {
            'org.opencontainers.image.version': '10.2.20261217-3',
            'vcs-url': 'https://github.com/openshift/os',
            'vcs-ref': 'c' * 40,
        },
        'node',
    )
    assert metadata['base_os_build'] == '10.2.20261217-3'
    assert 'base_config_revision' not in metadata
