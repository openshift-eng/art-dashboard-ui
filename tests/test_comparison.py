from dataclasses import replace
from unittest.mock import Mock

from rhcos_dashboard import evidence
from rhcos_dashboard.comparison import analyze, package_diff
from rhcos_dashboard.discovery import Publication
from rhcos_dashboard.packages import parse_inventory


def _pair(arch='aarch64', base='68.el9', extra=None):
    node = parse_inventory(
        'node',
        arch,
        {'rpmdb.pkglist': [[name, None, '5.14', base, arch] for name in ['kernel-core', 'kernel-modules']]},
    )
    extensions = parse_inventory('extensions', arch, extra or {})
    return {
        'node': {'platforms': {arch: {'packages': node, 'created': '2026-11-20T12:00:00Z'}}},
        'extensions': {'platforms': {arch: {'packages': extensions, 'created': '2026-11-20T12:01:00Z'}}},
    }


def _issues(images, **more):
    return analyze(images, list(images['node']['platforms']), {'dtks': [], 'assemblies': [], **more})


def test_kernel_splits_and_gaps():
    images = _pair(extra={'kernel-64k-core': '5.14-69.el9.aarch64', 'kernel-core': '5.14-69.el9.aarch64'})
    images['extensions']['platforms']['aarch64']['created'] = '2026-11-20T12:31:00Z'
    for role, image in _pair('s390x', '67.el9').items():
        images[role]['platforms'].update(image['platforms'])
    result = _issues(images)
    assert result['gap_seconds']['aarch64'] == 1860
    assert {i['kind'] for i in result['issues']} == {
        '64K / base split',
        'Cross-arch split',
        'Node / extensions split',
        'Build gap',
    }
    assert 'Would block' in result['payload']
    assert any('s390x' in issue['detail'] and 'kernel-modules' in issue['detail'] for issue in result['issues'])


def test_old_rt_release_suffix_is_compatible():
    assert not _issues(_pair('x86_64', extra={'kernel-rt-core': '5.14-68.rt7.200.el9.x86_64'}))['issues']
    issues = _issues(_pair('x86_64', extra={'kernel-rt-core': '5.14-67.rt7.200.el9.x86_64'}))['issues']
    assert issues[0]['code'] == 'FAILED_CROSS_RPM_VERSIONS_REQUIREMENT' and issues[0]['permittable']


def test_payload_scope_and_permits():
    dtk = {
        'pinned': False,
        'target': 'stream',
        'packages': ['kernel'],
        'arches': ['aarch64'],
        'kernels': ['kernel-devel-5.14-69.el9'],
    }
    pair = _pair(extra={'kernel-64k-core': '5.14-69.el9.aarch64'})
    result = _issues(pair, dtks=[dtk])
    assert result['payload'] == 'Payload impact unknown'
    assert result['dtks'][0]['required'] == ['kernel-devel-5.14-68.el9']
    dtk['pinned'] = True
    assembly = {'name': '5.0.7', 'complete': False, 'kernels': ['kernel-5.14-69.el9']}
    result = _issues(pair, dtks=[dtk], assemblies=[assembly])
    assert result['issues'][-1]['code'] == 'FAILED_CONSISTENCY_REQUIREMENT'
    assert result['issues'][-1]['permittable']
    assembly['complete'] = True
    result = _issues(pair, dtks=[dtk], assemblies=[assembly])
    assert 'non-permittable' in result['payload']
    assert any(i['code'] == 'CONFLICTING_INHERITED_DEPENDENCY' for i in result['issues'])


def test_diff_empty_missing_and_multilib():
    old = _pair(extra={'old': '1-1.noarch'})
    new = _pair(base='69.el9', extra={'new': '1-1.noarch'})
    changes = package_diff(old, new)['changes']
    assert {item['change'] for item in changes} == {'changed', 'added', 'removed'}
    assert changes[0]['before'] == ['0:5.14-68.el9']
    new['extensions']['platforms']['aarch64'] = {'error': 'timeout'}
    result = package_diff(old, new)
    assert result['unavailable'] == ['aarch64 extensions']
    assert len(result['changes']) == 2
    assert _issues(new)['unavailable'] == ['aarch64 extensions']


def test_digest_and_phase_evidence(stream, release, monkeypatch):
    pins = release['pins']
    image_map = {'node': 'rhel-coreos', 'extensions': 'rhel-coreos-extensions'}
    images = {
        role: {
            'platforms': {
                a: {'pullspec': ref.replace('ocp-v5.0', 'ocp-v4.0')} for a, ref in pins[key]['images'].items()
            }
        }
        for role, key in image_map.items()
    }
    build = Publication('test', '5.0', '9.8', 'today', 'example')
    stream = replace(stream, dtk_checks=())
    releases = {'5.0.7': {'assembly': {'rhcos': pins, 'basis': {'reference_releases': {'x86_64': 'test'}}}}}
    monkeypatch.setattr(evidence, '_releases', lambda *_: releases)
    nightly = {
        'name': 'test',
        'phase': 'Accepted',
        'pins': {key: pins[key]['images']['x86_64'] for key in image_map.values()},
    }
    monkeypatch.setattr(evidence, '_nightlies', lambda *_: [nightly])
    monkeypatch.setattr(evidence, '_dtks', lambda *_: [])
    monkeypatch.setattr(evidence, 'brew_records', Mock(side_effect=TimeoutError('secret details')))
    result = evidence.lookup(stream, build, images, (), None)
    assert result['assemblies'][0]['complete'] and result['assemblies'][0]['phase'] == 'Accepted'
    assert result['nightlies'][0]['roles'] == ['node', 'extensions']
    assert result['errors'] == ['Brew'] and result['brew'] == {}
    images['node']['platforms']['x86_64']['pullspec'] = 'other'
    result = evidence.lookup(stream, build, images, (), None)
    assert not result['assemblies'] and result['nightlies'][0]['roles'] == ['extensions']


def test_select_exact_dtk_or_label_time_based_candidate(tmp_path, monkeypatch, stream):
    import gzip
    import json

    stream = replace(stream, dtk_checks=(('rhel-coreos', 'driver-toolkit', ('kernel',)),))
    build = Publication('test', '5.0', '9.8', '2026-12-16T10:00:00+00:00', 'example')

    def record(hour):
        return {
            'stream': 'openshift-5.0',
            'assembly': 'stream',
            'end_time': f'2026-12-16 {hour:02}:00:00',
            'nvr': f'driver-toolkit-container-v5.0-{hour}',
        }

    path = tmp_path / 'dtk.json.gz'
    path.write_bytes(gzip.compress(json.dumps([record(h) for h in [12, 9, 7]]).encode()))
    monkeypatch.setenv('DTK_SNAPSHOT', str(path))
    (candidate,) = evidence._dtks(stream, build, 'rhel-coreos', [], None)
    assert candidate['nvr'] == record(9)['nvr'] and not candidate['pinned']
    assembly = {'name': '5.0.7', 'complete': True, 'dtk': {'driver-toolkit': record(7)['nvr']}, 'time': ''}
    (exact,) = evidence._dtks(stream, build, 'rhel-coreos', [assembly], None)
    assert exact['nvr'] == record(7)['nvr'] and exact['pinned']
    assert evidence._dtks(stream, build, 'rhel-coreos-10', [assembly], None) == []
    assembly['dtk']['driver-toolkit'] = 'unavailable'
    assert evidence._dtks(stream, build, 'rhel-coreos', [assembly], None) == []


def test_brew_requires_explicit_not_found(monkeypatch):
    from io import BytesIO
    from xmlrpc.client import dumps

    results = [[None], [{'id': 17, 'build_id': 42}], {'faultString': 'unavailable'}]
    response = BytesIO(dumps((results,), methodresponse=True, allow_none=True).encode())
    monkeypatch.setattr(evidence, 'urlopen', Mock(return_value=response))
    records = evidence._brew(('a', 'b', 'c'), 123)
    assert records['a'] == {'status': 'not found'}
    assert records['b']['url'].endswith('rpmID=17')
    assert 'c' not in records


def test_nightly_retry_transient_only(monkeypatch):
    from io import BytesIO
    from urllib.error import HTTPError

    missing = HTTPError('url', 404, 'missing', {}, None)
    fetch = Mock(side_effect=[TimeoutError(), BytesIO(b'ok'), missing])
    monkeypatch.setattr(evidence, 'urlopen', fetch)
    monkeypatch.setattr(evidence, 'sleep', Mock())
    assert evidence._nightly_download('url') == b'ok'
    try:
        evidence._nightly_download('url')
    except HTTPError as error:
        assert evidence._reason(error) == 'HTTP 404'
    assert fetch.call_count == 3


def test_el8_rt_and_s390x_divergence():
    from rhcos_dashboard.comparison import base_evr

    assert base_evr('0:4.18.0-372.43.1.rt7.200.el8_6') == '0:4.18.0-372.43.1.el8_6'
    images = _pair(base='372.43.1.el8_6')
    for arch, release in [('x86_64', '372.43.1.el8_6'), ('s390x', '372.41.1.el8_6')]:
        for role, image in _pair(arch, release).items():
            images[role]['platforms'].update(image['platforms'])
    issues = _issues(images)['issues']
    assert {issue['package'] for issue in issues} == {'kernel-core', 'kernel-modules'}
    assert all(issue['arches'] == ['s390x'] and issue['code'] == 'INCONSISTENT_RHCOS_RPMS' for issue in issues)


def test_arm_build_202611200836():
    images = _pair(extra={'kernel-64k-core': '5.14.0-687.69.1.el9_8.aarch64'})
    images['node']['platforms']['aarch64']['packages'] = parse_inventory(
        'node', 'aarch64', {'rpmdb.pkglist': [['kernel-core', None, '5.14.0', '687.68.1.el9_8', 'aarch64']]}
    )
    result = _issues(images)
    assert result['issues'][0]['kind'] == '64K / base split'
    assert 'unknown' in result['payload']


def test_scheduled_snapshot_rejects_empty_export(monkeypatch):
    from datetime import UTC, datetime

    import pytest

    from rhcos_dashboard import sync_dtk

    store = {}
    monkeypatch.setattr(sync_dtk.cache, 'put', store.__setitem__)
    monkeypatch.setattr(sync_dtk.cache, 'get', store.get)
    stamp = datetime(2026, 12, 22, tzinfo=UTC)
    sync_dtk.publish([dict(nvr='driver-toolkit-v5.0-1', stream='openshift-5.0', exported=stamp, end_time=stamp)])
    with pytest.raises(ValueError):
        sync_dtk.publish([])
    assert store['dtk-snapshot']['builds'][0]['exported'] == '2026-12-22 00:00:00'
