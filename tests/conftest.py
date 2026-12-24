import json
from pathlib import Path

import pytest

from rhcos_dashboard.config import render_group

FIXTURES = Path(__file__).parent / 'fixtures'


@pytest.fixture
def groups():
    return json.loads((FIXTURES / 'groups.json').read_text())


@pytest.fixture
def stream(groups):
    source = groups['5.0']
    return render_group('5.0', source['commit'], source['group'])


@pytest.fixture
def release():
    return json.loads((FIXTURES / '5.0.7.json').read_text())


@pytest.fixture(autouse=True)
def offline_redis(monkeypatch):
    """Unit tests never contact the shared ART cache, even with local credentials."""
    from rhcos_dashboard import cache

    monkeypatch.delenv('REDIS_AUTH_TOKEN', raising=False)
    monkeypatch.delenv('REDIS_SERVER_PASSWORD', raising=False)
    monkeypatch.setattr(cache, '_retry_after', 0.0)
    cache._client.cache_clear()
    yield
    cache._client.cache_clear()
