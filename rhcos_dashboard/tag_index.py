"""Verify the Redis history against live floating tags before serving it."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import aiohttp

from . import cache
from .config import DIGEST, Stream
from .discovery import Publication, Scan, discover_repositories, parse_tag
from .inspection import floating_tag
from .registry import DiscoveryError, authorize, tag_page


def _group(stream, repository, tags):
    builds = {}
    for tag in tags:
        parsed = parse_tag(tag, stream.version)
        if not parsed:
            raise ValueError('Unexpected timestamped tag')
        identity, rhel, built, role = parsed
        build = builds.setdefault(identity, Publication(identity, stream.version, rhel, built, repository))
        build.tags[role] = tag
    return sorted(builds.values(), key=lambda b: b.publication_time, reverse=True)


async def _updates(client, stream, config, repo, rhel, builds, targets):
    # Start before the last three publications to catch late partner images.
    previous = [b for b in builds if b.rhel_version == rhel]
    prefix = f'{stream.version}-{rhel}-'
    cursor = max(previous[3].tags.values()) if len(previous) > 3 else prefix
    token = await authorize(client, repo, config)
    added = set()
    for page in range(1, 101):
        tags, following = await tag_page(client, repo, token, cursor)
        added.update(t for t in tags if t.startswith(prefix) and parse_tag(t, stream.version))
        if targets <= added:
            return repo, added, page
        if not following or following == cursor:
            break
        cursor = following
    raise DiscoveryError('Floating tags absent from incremental listing')


async def _label(client, payload, config, token):
    key = f'floating:{payload.repository}:{payload.tag}'
    known = await asyncio.to_thread(cache.get, key)
    if known:
        repo = payload.repository.removeprefix('quay.io/')
        headers = {
            'Authorization': f'Bearer {token}',
            'Accept': 'application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json',
        }
        async with client.head(
            f'https://quay.io/v2/{repo}/manifests/{payload.tag}',
            headers=headers,
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=10),
        ) as response:
            digest = response.headers.get('Docker-Content-Digest', '')
            if (
                response.status == 200
                and DIGEST.fullmatch(digest)
                and known.get('parent') == f'{payload.repository}@{digest}'
            ):
                return known['tag']
    tag, parent = await floating_tag(payload, str(config))
    if parent:
        await asyncio.to_thread(cache.put, key, {'parent': parent, 'tag': tag})
    return tag


async def _labels(stream, config):
    async with aiohttp.ClientSession() as client:
        tokens = dict(
            zip(
                stream.repositories,
                await asyncio.gather(*(authorize(client, repo, config) for repo in stream.repositories)),
                strict=True,
            )
        )
        return await asyncio.gather(*(_label(client, p, config, tokens[p.repository]) for p in stream.payloads))


async def _verify(stream, config, index):
    observed = datetime.now(UTC).isoformat()
    if set(index) != set(stream.repositories):
        raise ValueError('Repository configuration changed')
    scans = {}
    for repo, tags in index.items():
        if not isinstance(tags, list):
            raise ValueError('Invalid index')
        scans[repo] = Scan(repo, observed, stream.version + '-', None, 0, _group(stream, repo, tags), True, 0)
    labels = await _labels(stream, config)
    missing = {}
    for payload, tag in zip(stream.payloads, labels, strict=True):
        if not parse_tag(tag, stream.version):
            # A group consuming another stream must keep its own history separate.
            raise ValueError('Different floating stream')
        if tag not in index[payload.repository]:
            missing.setdefault((payload.repository, payload.rhel_version), set()).add(tag)
    if missing:
        async with aiohttp.ClientSession() as client, asyncio.timeout(240):
            updates = await asyncio.gather(
                *(
                    _updates(client, stream, config, repo, rhel, scans[repo].publications, targets)
                    for (repo, rhel), targets in missing.items()
                )
            )
        for repo, tags, pages in updates:
            index[repo] = sorted(set(index[repo]) | tags)
            scans[repo].pages_read += pages
            scans[repo].publications = _group(stream, repo, index[repo])
    return list(scans.values())


def scan_stream(stream: Stream, config: Path, *, full=False) -> list[Scan]:
    key = f'tags:{stream.version}'
    index = None if full else cache.get(key)
    if index:
        try:
            scans = asyncio.run(_verify(stream, config, index))
        except (aiohttp.ClientError, DiscoveryError, ValueError, TypeError, KeyError, AttributeError, OSError):
            pass
        else:
            if any(s.pages_read for s in scans):
                cache.put(key, index)
            return scans
    scans = asyncio.run(discover_repositories(stream, config))
    if scans and all(s.complete for s in scans):
        cache.put(key, {s.repository: [tag for b in s.publications for tag in b.tags.values()] for s in scans})
    return scans
