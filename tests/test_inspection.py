import asyncio
import json
import os
from unittest.mock import AsyncMock

import pytest

from rhcos_dashboard import inspection, service

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize('rhel,publication', [('9.8', '5.0-9.8-202612161011'), ('10.2', '5.0-10.2-202612141623')])
async def test_assembly_pins(stream, release, rhel, publication, monkeypatch):
    assert stream.configuration_commit == release['configuration_commit']
    for payload in stream.payloads:
        if payload.rhel_version != rhel:
            continue
        records = release['image_info'][payload.name]
        lookup = AsyncMock(return_value=json.dumps(records))
        selected = next(r for r in records if r['config']['architecture'] == 'arm64')
        verify = AsyncMock(return_value=selected)
        monkeypatch.setattr(inspection.oc_image_info, 'oc_image_info__cached_async', lookup)
        monkeypatch.setattr(inspection.util, 'oc_image_info_for_arch_async', verify)
        image = await inspection.inspect_image(payload, 'aarch64', '/config')
        lookup.assert_awaited_once_with(
            f'{payload.repository}:{payload.tag}', '--show-multiarch', registry_config='/config'
        )
        verify.assert_awaited_once_with(
            f'{payload.repository}@{selected["listDigest"]}', 'arm64', registry_config='/config'
        )
        assert not image.errors
        assert set(image.platforms) == set(stream.arches)
        for arch, platform in image.platforms.items():
            pin = release['pins'][payload.name]['images'][arch]
            assert platform.pullspec.split('@')[1] == pin.split('@')[1]
            assert platform.publication_id == publication
            assert platform.source_commit == 'af327a9f3e72622db82543d9c210946a9453958f'
            assert platform.nvr and platform.base_os_build_id != publication


async def test_refresh_resolves_moving_tag_without_lru(stream, release, monkeypatch):
    payload = stream.payloads[0]
    first = next(r for r in release['image_info'][payload.name] if r['config']['architecture'] == 'amd64')
    first.pop('listDigest')
    second = dict(first, digest='sha256:' + 'a' * 64)
    run = AsyncMock(side_effect=[(0, json.dumps(info), '') for info in (first, second)])
    monkeypatch.setattr(inspection.exectools, 'cmd_gather_async', run)
    before = await inspection.inspect_image(payload, 'x86_64', '/config')
    after = await inspection.inspect_image(payload, 'x86_64', '/config')
    assert run.await_count == 2
    assert after.platforms['x86_64'].pullspec != before.platforms['x86_64'].pullspec
    assert before.platforms['x86_64'].pullspec.endswith(first['digest'])
    assert before.list_pullspec is None


async def test_timestamp_match_commit_mismatch_and_missing_arch(stream, release, monkeypatch):
    # Synthetic post-build #1049 scenario based on the known-good 5.0.7 inputs.
    records = release['image_info']
    extensions = records['rhel-coreos-extensions']
    extensions[:] = [r for r in extensions if r['config']['architecture'] != 'amd64']
    extensions[0]['config']['config']['Labels']['io.openshift.build.commit.id'] = 'c' * 40
    node = records['rhel-coreos']
    amd64 = next(r for r in node if r['config']['architecture'] == 'amd64')
    lookup = AsyncMock(side_effect=[json.dumps(node), json.dumps(extensions)])
    monkeypatch.setattr(inspection.oc_image_info, 'oc_image_info__cached_async', lookup)
    monkeypatch.setattr(inspection.util, 'oc_image_info_for_arch_async', AsyncMock(return_value=amd64))
    extract = AsyncMock(return_value=inspection.Inventory('missing metadata', None, 1))
    monkeypatch.setattr(service, 'extract_inventory', extract)
    result = await service.inspect_pair(stream, '9.8', 'x86_64', '/config', '5.0-9.8-202612161011')
    assert result['source_consistency'] == 'mismatched' and result['common_commit'] is None
    assert result['integration']['status'] == 'unknown'
    assert result['missing_arches']['extensions'] == ['x86_64']
    assert result['collection']['state'] == 'partial'
    assert result['package_counts']['node'] is None
    extract.assert_awaited_once_with('node', 'x86_64', f'{stream.repositories[0]}@{amd64["digest"]}', '/config')


async def test_invalid_publication_cannot_become_a_command(stream, monkeypatch):
    lookup = AsyncMock()
    monkeypatch.setattr(service, 'inspect_image', lookup)
    for publication in ['4.19-9.8-202612161011', '5.0-10.2-202612161011', '5.0-9.8-202612161011 --help']:
        with pytest.raises(ValueError):
            await service.inspect_pair(stream, '9.8', 'x86_64', '/config', publication)
    lookup.assert_not_called()


@pytest.mark.parametrize('immutable', [False, True])
async def test_deadline_kills_oc_child(stream, release, tmp_path, monkeypatch, immutable):
    # Exercise the locked ART wrapper and subprocess cancellation, without registry I/O.
    oc = tmp_path / 'oc'
    pidfile = tmp_path / 'pid'
    oc.write_text("""#!/bin/sh
if [ "$5" = "--show-multiarch" ] && [ -n "$TEST_IMAGE_INFO" ]; then
    echo "$TEST_IMAGE_INFO"
    exit 0
fi
echo $$ > "$TEST_PIDFILE"
exec sleep 30
""")
    oc.chmod(0o700)
    monkeypatch.setenv('PATH', f'{tmp_path}:{os.environ["PATH"]}')
    monkeypatch.setenv('TEST_PIDFILE', str(pidfile))
    monkeypatch.delenv('REDIS_SERVER_PASSWORD', raising=False)
    payload = stream.payloads[0]
    if immutable:
        records = release['image_info'][payload.name]
        monkeypatch.setenv('TEST_IMAGE_INFO', json.dumps(records))
        image = await inspection.inspect_image(payload, 'x86_64', '/config', timeout=0.5)
        assert image.errors['x86_64'] == 'platform verification failed'
    else:
        with pytest.raises(TimeoutError):
            await inspection.inspect_image(payload, 'x86_64', '/config', timeout=0.5)
    pid = int(pidfile.read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        await asyncio.sleep(0.02)
    pytest.fail('oc child still alive after deadline')


async def test_mixed_floating_publications_are_independent_of_commit_evidence(stream, release, monkeypatch):
    records = release['image_info']
    node = records['rhel-coreos']
    extensions = records['rhel-coreos-extensions']
    for record in extensions:
        record['config']['config']['Labels']['coreos.build.manifest-list-tag'] = (
            '5.0-9.8-202612170101-node-image-extensions'
        )
    lookups = AsyncMock(side_effect=[json.dumps(node), json.dumps(extensions)])
    monkeypatch.setattr(inspection.oc_image_info, 'oc_image_info__cached_async', lookups)
    selected = [next(r for r in rows if r['config']['architecture'] == 'amd64') for rows in (node, extensions)]
    monkeypatch.setattr(inspection.util, 'oc_image_info_for_arch_async', AsyncMock(side_effect=selected))
    images = {
        p.image: await inspection.inspect_image(p, 'x86_64', '/config')
        for p in stream.payloads
        if p.rhel_version == '9.8'
    }
    result = service.evidence(images, stream.arches, None)
    assert result['publication_consistency'] == 'mismatched'
    assert result['publication_ids'] == ['5.0-9.8-202612161011', '5.0-9.8-202612170101']
    assert result['source_consistency'] == 'matching'
    assert result['integration']['status'] == 'unknown'
    images['extensions'].platforms['s390x'].source_commit = None
    result = service.evidence(images, stream.arches, None)
    assert result['source_consistency'] == 'missing labels'
    assert result['common_commit'] is None


async def test_partner_failure_preserves_verified_inventory(stream, release, monkeypatch):
    records = release['image_info']['rhel-coreos']
    selected = next(r for r in records if r['config']['architecture'] == 'amd64')
    monkeypatch.setattr(
        inspection.oc_image_info,
        'oc_image_info__cached_async',
        AsyncMock(side_effect=[json.dumps(records), ChildProcessError('sensitive failure')]),
    )
    monkeypatch.setattr(inspection.util, 'oc_image_info_for_arch_async', AsyncMock(return_value=selected))
    packages = inspection.parse_inventory(
        'node', 'x86_64', {'rpmdb.pkglist': [['kernel-core', 0, '5.14.0', '1.el9', 'x86_64']]}
    )
    monkeypatch.setattr(
        service, 'extract_inventory', AsyncMock(return_value=inspection.Inventory('complete', packages, 1))
    )
    result = await service.inspect_pair(stream, '9.8', 'x86_64', '/config')
    assert result['collection'] == {'state': 'partial', 'errors': {'extensions': 'image inspection failed'}}
    assert result['package_counts'] == {'node': 1}
    assert result['kernels'][0]['nevra'] == 'kernel-core-0:5.14.0-1.el9.x86_64'
    assert result['source_consistency'] == 'unknown'
    assert 'sensitive' not in json.dumps(result)
