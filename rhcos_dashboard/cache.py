"""Shared Redis cache for immutable results, accessed only by background workers."""

import json
import logging
import os
from contextlib import contextmanager
from functools import lru_cache
from time import monotonic
from urllib.parse import quote

from artcommonlib import redis as art_redis
from redis import Redis, RedisError
from redis.backoff import NoBackoff
from redis.retry import Retry

_LOG = logging.getLogger(__name__)
_PREFIX = 'appdata:layered-rhcos:v1:'
_TTL_SECONDS = 30 * 24 * 60 * 60
_MAX_BYTES = 16 * 1024 * 1024
_retry_after = 0.0


@lru_cache(maxsize=1)
def _client() -> Redis | None:
    if not os.environ.get('REDIS_SERVER_PASSWORD'):
        token = os.environ.get('REDIS_AUTH_TOKEN')
        if not token:
            return None
        # The ART URL helper interpolates the password directly into the URL.
        os.environ['REDIS_SERVER_PASSWORD'] = quote(token, safe='')
    # Reuse TLS connections across worker jobs and bound the cost of an outage.
    return Redis.from_url(
        art_redis.redis_url(),
        ssl_check_hostname=True,
        socket_connect_timeout=2,
        socket_timeout=2,
        retry=Retry(NoBackoff(), 0),
    )


@contextmanager
def _connection():
    global _retry_after
    if monotonic() < _retry_after:
        yield None
        return
    try:
        client = _client()
    except (RedisError, art_redis.RedisError, OSError, ValueError) as error:
        _unavailable(error)
        client = None
    try:
        yield client
    except (RedisError, art_redis.RedisError, OSError) as error:
        _unavailable(error)


def _unavailable(error):
    global _retry_after
    _retry_after = monotonic() + 30
    _LOG.warning('Redis unavailable (%s). Bypassing cache for 30 seconds.', type(error).__name__)


def get(key: str) -> dict | None:
    with _connection() as client:
        if client is not None:
            return _decode(client.get(_PREFIX + key))
    return None


def _decode(raw):
    if raw is None:
        return None
    try:
        if len(raw) <= _MAX_BYTES:
            document = json.loads(raw)
            if isinstance(document, dict):
                return document
    except (ValueError, RecursionError):
        pass
    _LOG.warning('Ignoring unreadable Redis cache entry')
    return None


def put(key: str, data: dict) -> None:
    document = json.dumps(data, separators=(',', ':')).encode()
    if len(document) <= _MAX_BYTES:
        with _connection() as client:
            if client is not None:
                client.set(_PREFIX + key, document, ex=_TTL_SECONDS)


def get_many(keys: list[str]) -> dict[str, dict]:
    """Read a batch of small records in one round trip."""
    with _connection() as client:
        if client is not None and keys:
            values = client.mget([_PREFIX + key for key in keys])
            return {key: data for key, raw in zip(keys, values, strict=True) if (data := _decode(raw))}
    return {}


def put_many(records: dict[str, dict]) -> None:
    with _connection() as client:
        if client is not None and records:
            with client.pipeline(transaction=False) as batch:
                for key, record in records.items():
                    document = json.dumps(record, separators=(',', ':')).encode()
                    if len(document) <= _MAX_BYTES:
                        batch.set(_PREFIX + key, document, ex=_TTL_SECONDS)
                batch.execute()
