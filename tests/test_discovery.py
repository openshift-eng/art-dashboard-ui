import asyncio
import json
from base64 import b64encode
from unittest.mock import AsyncMock, Mock

import pytest
from yarl import URL

from rhcos_dashboard.config import render_group
from rhcos_dashboard.discovery import DiscoveryError, discover

OLD = '5.0-9.6-202601020304-node-image'
NEW = '5.0-10.2-202612141623-node-image'


@pytest.mark.parametrize('version,flavors', [('4.19', ['9.6']), ('5.0', ['9.8', '10.2']), ('5.1', ['9.8', '10.2'])])
def test_groups(groups, version, flavors):
    record = groups[version]
    config = render_group(version, record['commit'], record['group'])
    assert config.configuration_commit == record['commit']
    assert [p.tag for p in config.payloads if p.image == 'node'] == [f'{version}-{rhel}-node-image' for rhel in flavors]
    assert [p.name for p in config.payloads if p.primary] == ['rhel-coreos']
    assert config.from_art == (version == '5.1')
    assert config.repositories == (
        (
            'quay.io/redhat-user-workloads/ocp-art-tenant/art-images'
            if config.from_art
            else 'quay.io/openshift-release-dev/ocp-v4.0-art-dev'
        ),
    )


def test_reject_foreign_registry(groups):
    group = groups['5.0']['group']
    group['rhcos']['payload_tags'][0]['rhcos_index_tag'] = 'quay.io.example.com/a/b:5.0-9.8-node-image'
    with pytest.raises(ValueError):
        render_group('5.0', 'revision', group)


def _entry(name):
    return {'auth': b64encode(f'{name}:private'.encode()).decode()}


@pytest.fixture
def registry_config(tmp_path):
    config = tmp_path / 'config.json'
    config.write_text(
        json.dumps(
            {
                'auths': {
                    'quay.io': _entry('registry'),
                    'quay.io/openshift-release-dev': _entry('namespace'),
                    'quay.io/openshift-release-dev/ocp-v4.0': _entry('wrong-prefix'),
                    'quay.io/redhat-user-workloads/ocp-art-tenant/art-images': _entry('repository'),
                }
            }
        )
    )
    return config


def _response(data, status=200, cursor=None):
    context = AsyncMock()
    response = context.__aenter__.return_value
    response.status = status
    response.json.return_value = data
    response.links = {'next': {'url': URL('https://other.example/page').with_query(last=cursor)}} if cursor else {}
    return context


def _page(stream, tags, more=False):
    return _response(
        {'name': stream.repositories[0].removeprefix('quay.io/'), 'tags': tags}, cursor=tags[-1] if more else None
    )


@pytest.mark.asyncio
async def test_cross_page_pair_and_unpaired_newer_publication(stream, registry_config):
    client = Mock()
    client.get.side_effect = [
        _response({'token': 'temporary'}),
        _page(stream, [NEW, NEW + '-staging', OLD], True),
        _page(
            stream,
            [
                OLD + '-extensions',
                '5.0-9.8-202602291010-node-image',
                '5.0-9.8-node-image',
                '5.1-9.8-202612222223-node-image',
            ],
            True,
        ),
    ]
    scan = await discover(client, stream, stream.repositories[0], registry_config)
    assert scan.complete and scan.next_cursor is None and scan.pages_read == 2
    new, old = scan.publications
    assert new.tags == {'node': NEW}
    assert old.tags == {'node': OLD, 'extensions': OLD + '-extensions'}
    assert old.publication_time == '2026-01-02T03:04:00+00:00'
    auth, first, second = client.get.call_args_list
    assert auth.args == ('https://quay.io/v2/auth',)
    assert auth.kwargs['params'] == {
        'service': 'quay.io',
        'scope': 'repository:openshift-release-dev/ocp-v4.0-art-dev:pull',
    }
    assert auth.kwargs['auth'].login == 'namespace'
    assert not auth.kwargs['allow_redirects']
    for call, last in [(first, '5.0-'), (second, OLD)]:
        assert call.args == ('https://quay.io/v2/openshift-release-dev/ocp-v4.0-art-dev/tags/list',)
        assert call.kwargs['params'] == {'n': 100, 'last': last}
        assert not call.kwargs['allow_redirects']
        assert call.kwargs['headers'] == {'Authorization': 'Bearer temporary'}


@pytest.mark.asyncio
async def test_repository_specific_access(groups, registry_config):
    record = groups['5.1']
    config = render_group('5.1', record['commit'], record['group'])
    client = Mock()
    client.get.side_effect = [_response({'access_token': 'temporary'}), _page(config, [])]
    scan = await discover(client, config, config.repositories[0], registry_config)
    assert scan.complete and not scan.publications
    assert client.get.call_args_list[0].kwargs['auth'].login == 'repository'


@pytest.mark.asyncio
async def test_legacy_tags_do_not_end_419_scan(groups, registry_config):
    record = groups['4.19']
    config = render_group('4.19', record['commit'], record['group'])
    legacy = '419.96.202501222336-0-coreos'
    tag = '4.19-9.6-202612230154-node-image'
    client = Mock()
    client.get.side_effect = [
        _response({'token': 'temporary'}),
        _page(config, [legacy], True),
        _page(config, [tag, tag + '-extensions', '420.8.20190714.0'], True),
    ]
    scan = await discover(client, config, config.repositories[0], registry_config)
    assert scan.complete and scan.pages_read == 2
    assert [p.id for p in scan.publications] == ['4.19-9.6-202612230154']
    assert client.get.call_args_list[-1].kwargs['params']['last'] == legacy


@pytest.mark.asyncio
async def test_resume_and_missing_link_on_full_page(stream, registry_config):
    client = Mock()
    client.get.side_effect = [
        _response({'token': 'temporary'}),
        _page(stream, [f'5.0-{i:03}' for i in range(99)] + [NEW]),
        _response({'token': 'refreshed'}),
        _page(stream, [OLD]),
    ]
    first = await discover(client, stream, stream.repositories[0], registry_config, max_pages=1)
    assert not first.complete and first.next_cursor == NEW
    resumed = await discover(client, stream, stream.repositories[0], registry_config, after=first.next_cursor)
    assert resumed.next_cursor is None and not resumed.complete
    assert resumed.start_after == NEW and resumed.pages_read == 1
    assert client.get.call_args_list[-1].kwargs['params']['last'] == NEW


@pytest.mark.asyncio
async def test_bad_parameters_and_missing_credentials(stream, registry_config):
    client = Mock()
    repo = stream.repositories[0]
    with pytest.raises(ValueError):
        await discover(client, stream, 'quay.io/unconfigured/repo', registry_config)
    for cursor in ('5.1-', '5.0-/other', ''):
        with pytest.raises(DiscoveryError):
            await discover(client, stream, repo, registry_config, after=cursor)
    for data in ({'auths': {}}, {'auths': {'quay.io': {'auth': 'bad'}}}, {}):
        registry_config.write_text(json.dumps(data))
        with pytest.raises(DiscoveryError):
            await discover(client, stream, repo, registry_config)
    client.get.assert_not_called()


@pytest.mark.asyncio
async def test_no_false_empty_history(stream, registry_config):
    client = Mock()
    repo = stream.repositories[0]
    auth = _response({'token': 'private'})
    for responses in [
        [_response({'error': 'private'}, 401)],
        [_response({'invalid': 'private'})],
        [auth, _response({'error': 'private'}, 403)],
        [auth, _response({'name': 'other', 'tags': []})],
        [auth, _page(stream, [None])],
        [auth, _page(stream, [OLD], True), _page(stream, [OLD], True)],
    ]:
        client.get.side_effect = responses
        with pytest.raises(DiscoveryError) as error:
            await discover(client, stream, repo, registry_config)
        assert 'private' not in str(error.value)


@pytest.mark.asyncio
async def test_deadline_keeps_last_successful_cursor(stream, registry_config):
    client = Mock()
    slow = _page(stream, [])

    async def wait_for_timeout():
        await asyncio.sleep(60)

    slow.__aenter__.return_value.json.side_effect = wait_for_timeout
    client.get.side_effect = [_response({'token': 'temporary'}), _page(stream, [NEW], True), slow]
    scan = await discover(client, stream, stream.repositories[0], registry_config, budget=0.05)
    assert not scan.complete and scan.next_cursor == NEW
    assert scan.pages_read == 1 and scan.publications[0].tags == {'node': NEW}
