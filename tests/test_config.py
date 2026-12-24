import json
from copy import deepcopy
from threading import Barrier
from unittest.mock import Mock

import pytest

from rhcos_dashboard import config


@pytest.fixture(autouse=True)
def reset_cache():
    config._read_group.cache_clear()
    yield
    config._read_group.cache_clear()


def test_parallel_github_groups_and_cache(monkeypatch, groups):
    barrier = Barrier(2, timeout=4)

    def read(*args):
        if 'matching-refs' in args[-1]:
            return json.dumps(
                [
                    {'ref': 'refs/heads/openshift-' + v, 'object': {'sha': 'sha' + v}}
                    for v in ('5.10', '5.2', '5.2-test', 'base-python')
                ]
            )
        version = args[-1].split('ref=sha')[1]
        barrier.wait()
        data = deepcopy(groups['5.0']['group'])
        data['vars']['MINOR'] = int(version.split('.')[1])
        return json.dumps(data)

    mock = Mock(side_effect=read)
    monkeypatch.setattr(config, '_read', mock)
    catalog = config.load_catalog(None)
    assert list(catalog.streams) == ['5.2', '5.10']
    assert catalog.streams['5.10'].configuration_commit == 'sha5.10'
    assert config.load_catalog(None) == catalog
    assert mock.call_count == 4


def test_local_layered_flag_failures_and_revisions(tmp_path, monkeypatch, groups):
    group = groups['5.0']['group']
    flag = group['rhcos']
    flag.pop('from_art', None)

    def read(*args):
        if 'for-each-ref' in args:
            return 'openshift-5.0 enabled\nopenshift-5.1 disabled\nopenshift-5.2 missing\nopenshift-5.3 broken'
        return {
            'enabled:group.yml': json.dumps(group),
            'disabled:group.yml': 'rhcos: {layered_rhcos: false}',
            'missing:group.yml': 'rhcos: {}',
            'broken:group.yml': 'rhcos: [broken',
        }[args[-1]]

    monkeypatch.setattr(config, '_read', read)
    catalog = config.load_catalog(tmp_path)
    assert list(catalog.streams) == ['5.0'] and not catalog.streams['5.0'].from_art
    assert catalog.failures == ('5.3',)
    with pytest.raises(ValueError):
        config.load_stream(tmp_path, '5.1')
    with pytest.raises(ValueError):
        config.load_stream(tmp_path, '../5.0')


@pytest.mark.parametrize('value', [False, 'true', 1, None])
def test_requires_explicit_boolean_flags(groups, value):
    group = groups['5.0']['group']
    group['rhcos']['from_art'] = value
    assert not config.render_group('5.0', 'abc', group).from_art
    group['rhcos']['layered_rhcos'] = value
    with pytest.raises(ValueError):
        config.render_group('5.0', 'abc', group)


def test_public_group_reads_pinned_revision(monkeypatch, groups):
    from io import BytesIO

    source = groups['5.0']
    commit = source['commit']
    read = Mock(return_value=f'{commit}\trefs/heads/openshift-5.0\n{commit}\trefs/heads/openshift-5.0-test')
    fetch = Mock(return_value=BytesIO(json.dumps(source['group']).encode()))
    monkeypatch.setattr(config, '_PUBLIC', True)
    monkeypatch.setattr(config, '_read', read)
    monkeypatch.setattr(config, 'urlopen', fetch)
    catalog = config.load_catalog(None)
    assert list(catalog.streams) == ['5.0']
    assert catalog.streams['5.0'].configuration_commit == commit
    read.assert_called_once_with(
        'git', 'ls-remote', '--heads', 'https://github.com/openshift-eng/ocp-build-data.git', 'refs/heads/openshift-*'
    )
    fetch.assert_called_once_with(
        f'https://raw.githubusercontent.com/openshift-eng/ocp-build-data/{commit}/group.yml', timeout=15
    )


def test_consistency_shapes_and_unrecognized_config(groups, caplog):
    # openshift-4.19 through 4.23, then the component map used by 5.x.
    flat = {'driver-toolkit': ['kernel'], 'ose-ovn-kubernetes': ['libreswan']}
    components = {'rhel-coreos', 'rhel-coreos-10'}
    expected = (('rhel-coreos', 'driver-toolkit', ('kernel',)),)
    assert config._dtk_checks(flat, components) == expected
    nested = {'rhel-coreos': flat, 'rhel-coreos-10': {'driver-toolkit-rhel10': ['kernel']}}
    assert config._dtk_checks(nested, components) == expected + (
        ('rhel-coreos-10', 'driver-toolkit-rhel10', ('kernel',)),
    )
    group = deepcopy(groups['5.0']['group'])
    group['rhcos']['require_consistency'] = {'unknown': flat}
    assert not config.render_group('5.0', 'abc', group).dtk_checks
    assert '5.0 require_consistency has no usable DTK' in caplog.text
