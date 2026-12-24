"""Collect independent observations for one RHEL flavor."""

import asyncio
from dataclasses import asdict, replace
from time import monotonic

from .config import ARCHES, SUFFIX, Payload, Stream
from .discovery import parse_tag
from .inspection import Image, extract_inventory, inspect_image
from .packages import kernels


def _select(stream: Stream, rhel: str, publication: str | None) -> list[Payload]:
    if not publication:
        selected = [p for p in stream.payloads if p.rhel_version == rhel]
    else:
        parsed = parse_tag(f'{publication}-node-image', stream.version)
        if not parsed or parsed[1] != rhel:
            raise ValueError('Invalid publication ID')
        # Current RHEL minors may have changed since this publication.
        selected = [
            replace(p, rhel_version=rhel, tag=f'{publication}-{SUFFIX[p.image]}')
            for p in stream.payloads
            if p.rhel_version.split('.')[0] == rhel.split('.')[0]
        ]
    if not selected:
        raise ValueError('No configured payloads for this flavor')
    return selected


def evidence(images: dict[str, Image], expected: tuple[str, ...], requested: str | None) -> dict:
    platforms = [platform for img in images.values() for platform in img.platforms.values()]
    identities = {p.publication_id for p in platforms if p.publication_id}
    if len(identities) > 1 or (requested and identities - {requested}):
        identity_status = 'mismatched'
    elif len(images) < 2 or any(not img.platforms for img in images.values()):
        identity_status = 'unknown'
    elif any(not p.publication_id for p in platforms):
        identity_status = 'missing labels'
    else:
        identity_status = 'matching'

    commits = {p.source_commit for p in platforms if p.source_commit}
    if len(commits) > 1:
        consistency = 'mismatched'
    elif not platforms:
        consistency = 'not yet inspected'
    elif any(not p.source_commit for p in platforms):
        consistency = 'missing labels'
    elif len(images) < 2 or any(not img.platforms for img in images.values()):
        consistency = 'unknown'
    else:
        consistency = 'matching'
    missing = {role: sorted(set(expected) - set(img.platforms)) for role, img in images.items()}
    complete = len(images) == 2 and not any(missing.values())
    return {
        'publication_consistency': identity_status,
        'publication_ids': sorted(identities),
        'source_consistency': consistency,
        'common_commit': next(iter(commits)) if consistency == 'matching' else None,
        'architecture_coverage': 'complete' if complete else 'partial' if images else 'unknown',
        'missing_arches': missing,
        'integration': {'status': 'unknown', 'evidence_url': None, 'tested_arches': []},
    }


async def inspect_pair(
    stream: Stream, rhel: str, arch: str, registry_config: str, publication: str | None = None
) -> dict:
    if arch not in ARCHES:
        raise ValueError('Unsupported architecture')
    payloads = _select(stream, rhel, publication)
    images = {}
    inventories = {}
    errors = {}
    timings = {}

    async def collect(payload: Payload) -> None:
        role = payload.image
        start = monotonic()
        try:
            image = await inspect_image(payload, arch, registry_config)
        except TimeoutError:
            errors[role] = 'image inspection timed out'
            return
        except (KeyError, TypeError, AttributeError, ValueError, OSError):
            errors[role] = 'image inspection failed'
            return
        finally:
            timings[role] = monotonic() - start
        images[role] = image
        if arch in image.errors:
            errors[role] = image.errors[arch]
            return
        inventory = await extract_inventory(role, arch, image.platforms[arch].pullspec, registry_config)
        inventories[role] = inventory
        if inventory.state != 'complete':
            errors[role] = inventory.state

    async with asyncio.timeout(300):
        await asyncio.gather(*(collect(payload) for payload in payloads))
    packages = [pkg for inventory in inventories.values() for pkg in inventory.packages or []]
    observed = evidence(images, stream.arches, publication)
    partial = errors or observed['architecture_coverage'] != 'complete'
    return {
        'stream': stream.version,
        'configuration_commit': stream.configuration_commit,
        'rhel_version': rhel,
        'arch': arch,
        'requested_publication': publication,
        'images': {key: asdict(value) for key, value in images.items()},
        'inspection_seconds': timings,
        'inventories': {key: asdict(value) for key, value in inventories.items()},
        'package_counts': {
            key: len(value.packages) if value.packages is not None else None for key, value in inventories.items()
        },
        'kernels': [asdict(pkg) for pkg in kernels(packages)],
        'collection': {'state': 'failed' if not images else 'partial' if partial else 'complete', 'errors': errors},
        **observed,
    }
