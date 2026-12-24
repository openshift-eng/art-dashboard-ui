"""Read Quay Registry V2 tag pages using a Docker pull configuration."""

import json
import re
from pathlib import Path

import aiohttp

from .config import REPOSITORY

PAGE_SIZE = 100
TAG = re.compile(r'[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}')


class DiscoveryError(Exception):
    """Safe to report without including credentials, headers or response bodies."""


def _pull_auth(config: Path, repository: str) -> aiohttp.BasicAuth:
    """Use the most specific auths entry on a repository path boundary."""
    try:
        auths = json.loads(config.read_bytes())['auths']
        if not isinstance(auths, dict):
            raise ValueError
        matches = []
        for key, entry in auths.items():
            scope = key.removeprefix('https://').rstrip('/')
            if repository == scope or repository.startswith(scope + '/'):
                matches.append((scope, entry))
        if not matches:
            raise DiscoveryError('No matching registry pull credentials')
        _, entry = max(matches, key=lambda pair: len(pair[0]))
        return aiohttp.BasicAuth.decode('Basic ' + entry['auth'])
    except (OSError, ValueError, TypeError, KeyError):
        raise DiscoveryError('Cannot read registry pull credentials from the Docker auths configuration') from None


async def _get(client: aiohttp.ClientSession, operation: str, path: str, **kwargs) -> tuple[dict, str | None]:
    try:
        async with client.get(
            f'https://quay.io/v2/{path}', allow_redirects=False, timeout=aiohttp.ClientTimeout(total=20), **kwargs
        ) as response:
            if response.status != 200:
                raise DiscoveryError(f'Registry {operation} returned HTTP {response.status}')
            data = await response.json()
            if not isinstance(data, dict):
                raise DiscoveryError(f'Invalid registry {operation} response')
            # Only reuse the cursor. Never forward credentials to a URL from a response.
            link = response.links.get('next')
            cursor = link['url'].query.get('last') if link else None
            if link and not cursor:
                raise DiscoveryError('Invalid registry continuation link')
            return data, cursor
    except (aiohttp.ClientError, TimeoutError, ValueError, KeyError):
        raise DiscoveryError(f'Registry {operation} failed') from None


async def authorize(client: aiohttp.ClientSession, repository: str, registry_config: Path) -> str:
    if not REPOSITORY.fullmatch(repository):
        raise ValueError('Invalid registry repository')
    name = repository.removeprefix('quay.io/')
    data, _ = await _get(
        client,
        'pull authorization',
        'auth',
        params={'service': 'quay.io', 'scope': f'repository:{name}:pull'},
        auth=_pull_auth(registry_config, repository),
    )
    token = data.get('token') or data.get('access_token')
    if not isinstance(token, str) or not token or not token.isprintable() or not token.isascii():
        raise DiscoveryError('Invalid registry authorization response')
    return token


async def tag_page(
    client: aiohttp.ClientSession, repository: str, token: str, last: str
) -> tuple[list[str], str | None]:
    name = repository.removeprefix('quay.io/')
    data, cursor = await _get(
        client,
        'tag listing',
        f'{name}/tags/list',
        params={'n': PAGE_SIZE, 'last': last},
        headers={'Authorization': f'Bearer {token}'},
    )
    tags = data.get('tags')
    if (
        data.get('name') != name
        or not isinstance(tags, list)
        or len(tags) > PAGE_SIZE
        or any(not isinstance(tag, str) or not TAG.fullmatch(tag) for tag in tags)
    ):
        raise DiscoveryError('Invalid registry tag page')
    if cursor and (not tags or cursor != tags[-1]):
        raise DiscoveryError('Invalid registry continuation cursor')
    if not cursor and len(tags) == PAGE_SIZE:
        cursor = tags[-1]
    return tags, cursor
