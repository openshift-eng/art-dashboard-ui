from copy import deepcopy
from unittest.mock import AsyncMock, Mock

import pytest

from rhcos_dashboard import tag_index as index


def _tags(stream, day):
    return [p.tag.replace('-node-image', f'-202612{day:02}0100-node-image') for p in stream.payloads]


@pytest.fixture
def history(stream, monkeypatch):
    repo = stream.repositories[0]
    store = {'tags:5.0': {repo: [tag for day in range(1, 6) for tag in _tags(stream, day)]}}
    monkeypatch.setattr(index.cache, 'get', lambda k: deepcopy(store.get(k)))
    monkeypatch.setattr(index.cache, 'put', store.__setitem__)
    monkeypatch.setattr(index, 'authorize', AsyncMock(return_value='test'))
    monkeypatch.setattr(index, 'discover_repositories', AsyncMock(side_effect=AssertionError('unexpected full scan')))
    return store


def test_hit_and_multiple_new_builds(stream, history, monkeypatch, tmp_path):
    labels = AsyncMock(return_value=_tags(stream, 5))
    monkeypatch.setattr(index, '_labels', labels)
    pages = AsyncMock(return_value=(_tags(stream, 6) + _tags(stream, 7), None))
    monkeypatch.setattr(index, 'tag_page', pages)
    assert len(index.scan_stream(stream, tmp_path)[0].publications) == 10
    pages.assert_not_awaited()
    labels.return_value = _tags(stream, 7)
    scan = index.scan_stream(stream, tmp_path)[0]
    assert len(scan.publications) == 14 and scan.pages_read == 2
    assert {call.args[-1] for call in pages.await_args_list} == {
        t for t in _tags(stream, 2) if t.endswith('extensions')
    }
    assert index.scan_stream(stream, tmp_path)[0].pages_read == 0


def test_partner_and_incomplete_fallback(stream, history, monkeypatch, tmp_path):
    tags = _tags(stream, 5)
    history['tags:5.0'][stream.repositories[0]].remove(tags[1])
    monkeypatch.setattr(index, '_labels', AsyncMock(return_value=tags))
    monkeypatch.setattr(index, 'tag_page', AsyncMock(return_value=([tags[1]], None)))
    assert index.scan_stream(stream, tmp_path)[0].pages_read == 1
    prior = deepcopy(history)
    monkeypatch.setattr(index, '_labels', AsyncMock(return_value=_tags(stream, 6)))
    partial = Mock(complete=False)
    monkeypatch.setattr(index, 'discover_repositories', AsyncMock(return_value=[partial]))
    assert index.scan_stream(stream, tmp_path) == [partial]
    assert history == prior


@pytest.mark.asyncio
async def test_live_digest_matches_or_changes(stream, history, monkeypatch):
    payload = stream.payloads[0]
    digest = 'sha256:' + 'a' * 64
    parent = payload.repository + '@' + digest
    history[f'floating:{payload.repository}:{payload.tag}'] = {'parent': parent, 'tag': _tags(stream, 5)[0]}
    client = Mock()
    response = Mock(status=200, headers={'Docker-Content-Digest': digest})
    client.head.return_value = AsyncMock()
    client.head.return_value.__aenter__.return_value = response
    resolve = AsyncMock(return_value=(_tags(stream, 6)[0], None))
    monkeypatch.setattr(index, 'floating_tag', resolve)
    assert await index._label(client, payload, 'config', 'test') == _tags(stream, 5)[0]
    resolve.assert_not_awaited()
    response.headers = {}
    assert await index._label(client, payload, 'config', 'test') == _tags(stream, 6)[0]
