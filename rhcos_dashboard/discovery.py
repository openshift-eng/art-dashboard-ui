"""Bounded Quay tag scans. A timestamp groups candidates, never test evidence."""

import asyncio
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

import aiohttp

from .config import Stream
from .registry import TAG, DiscoveryError, authorize, tag_page

_TAG = re.compile(
    r'(?P<stream>[0-9]+\.[0-9]+)-(?P<rhel>[0-9]+\.[0-9]+)-(?P<stamp>[0-9]{12})-node-image(?P<ext>-extensions)?'
)


@dataclass
class Publication:
    id: str
    stream: str
    rhel_version: str
    publication_time: str
    repository: str
    tags: dict[str, str] = field(default_factory=dict)


def parse_tag(tag: str, stream: str) -> tuple[str, str, str, str] | None:
    match = _TAG.fullmatch(tag)
    if not match or match['stream'] != stream:
        return None
    try:
        timestamp = datetime.strptime(match['stamp'], '%Y%m%d%H%M').replace(tzinfo=UTC)
    except ValueError:
        return None
    role = 'extensions' if match['ext'] else 'node'
    return tag.split('-node-image')[0], match['rhel'], timestamp.isoformat(), role


def parse_build_id(value: str) -> tuple[str, str] | None:
    """Return the stream and registry ID for a layered ART or dashboard build ID."""
    match = re.fullmatch(r'([0-9]+\.[0-9]+)\.([0-9]+\.[0-9]+)\.([0-9]{12})-0', value)
    identity = '-'.join(match.groups()) if match else value
    stream = identity.partition('-')[0]
    if not parse_tag(f'{identity}-node-image', stream):
        return None
    return stream, identity


@dataclass
class Scan:
    repository: str
    observed_at: str
    start_after: str
    next_cursor: str | None
    pages_read: int
    publications: list[Publication]
    complete: bool
    elapsed_seconds: float


def _in_stream_range(tag: str, stream: str) -> bool:
    # Quay interleaves 419.96... with 4.19-9.6-... in the registry index.
    # Ignore punctuation for the range boundary only. parse_tag stays strict.
    return re.sub(r'[._-]', '', tag).startswith(stream.replace('.', ''))


async def discover(
    client: aiohttp.ClientSession,
    stream: Stream,
    repository: str,
    registry_config: Path,
    *,
    after: str | None = None,
    max_pages: int = 100,
    budget: float = 240,
) -> Scan:
    if repository not in stream.repositories or not 1 <= max_pages <= 100 or not 0 < budget <= 300:
        raise ValueError('Invalid discovery parameters')
    if after is not None and (not TAG.fullmatch(after) or not _in_stream_range(after, stream.version)):
        raise DiscoveryError('Invalid continuation tag for this stream')
    start = monotonic()
    observed = datetime.now(UTC).isoformat()
    grouped = {}
    first = after or f'{stream.version}-'
    cursor = first
    seen = {first}
    pages = 0
    try:
        async with asyncio.timeout(budget):
            token = await authorize(client, repository, registry_config)
            while cursor and pages < max_pages:
                tags, following = await tag_page(client, repository, token, cursor)
                if following in seen:
                    raise DiscoveryError('Registry pagination cursor repeated')
                for tag in tags:
                    parsed = parse_tag(tag, stream.version)
                    if parsed:
                        identity, rhel, built, role = parsed
                        candidate = grouped.setdefault(
                            identity, Publication(identity, stream.version, rhel, built, repository)
                        )
                        candidate.tags[role] = tag
                pages += 1
                cursor = following if following and _in_stream_range(following, stream.version) else None
                if cursor:
                    seen.add(cursor)
    except TimeoutError:
        if not pages:
            raise DiscoveryError('Discovery deadline reached before first page') from None
    builds = sorted(grouped.values(), key=lambda item: item.publication_time, reverse=True)
    return Scan(
        repository, observed, first, cursor, pages, builds, after is None and cursor is None, monotonic() - start
    )


async def discover_repositories(
    stream: Stream, registry_config: Path, *, after: str | None = None, max_pages: int = 100
) -> list[Scan]:
    """Scan independent repositories concurrently. Pages within one scan depend on the preceding cursor."""
    async with aiohttp.ClientSession() as client:
        return await asyncio.gather(
            *(
                discover(client, stream, repo, registry_config, after=after, max_pages=max_pages)
                for repo in stream.repositories
            )
        )
