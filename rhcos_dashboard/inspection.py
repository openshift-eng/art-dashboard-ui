"""Resolve mutable tags once and extract only verified platform digests."""

import asyncio
import json
import re
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

from artcommonlib import arch_util, exectools, oc_image_info, util

from .config import ARCHES, DIGEST, REPOSITORY, Payload
from .discovery import parse_tag
from .layer import extract_extensions
from .packages import Package, parse_inventory
from .repodata import repository_packages

_METADATA = {'node': '/usr/share/openshift/base/meta.json', 'extensions': '/usr/share/rpm-ostree/extensions.json'}
_LABELS = (
    'coreos.build.manifest-list-tag',
    'io.openshift.build.commit.id',
    'com.redhat.component',
    'version',
    'release',
    'org.opencontainers.image.version',
)


@dataclass
class Platform:
    pullspec: str
    labels: dict[str, str | None]
    publication_id: str | None
    source_commit: str | None
    nvr: str | None
    base_os_build_id: str | None
    final_layer_bytes: int | None


@dataclass
class Image:
    tag: str
    observed_at: str
    list_pullspec: str | None
    platforms: dict[str, Platform]
    errors: dict[str, str] = field(default_factory=dict)


@dataclass
class Inventory:
    state: str
    packages: list[Package] | None
    elapsed_seconds: float


def _reference(repository: str, digest: str) -> str:
    if not REPOSITORY.fullmatch(repository) or not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise ValueError('Invalid immutable reference')
    return f'{repository}@{digest}'


def _platform(payload: Payload, info: dict) -> Platform:
    raw = (info['config'].get('config') or {}).get('Labels') or {}
    labels = {key: raw.get(key) or None for key in _LABELS}
    if any(value is not None and not isinstance(value, str) for value in labels.values()):
        raise ValueError('Invalid image labels')
    parts = [labels[key] for key in ('com.redhat.component', 'version', 'release')]
    manifest_tag = labels['coreos.build.manifest-list-tag']
    parsed = parse_tag(manifest_tag, payload.tag.split('-')[0]) if manifest_tag else None
    layers = info.get('layers')
    return Platform(
        _reference(payload.repository, info['digest']),
        labels,
        parsed[0] if parsed and parsed[3] == payload.image else None,
        labels['io.openshift.build.commit.id'],
        '-'.join(parts) if all(parts) else None,
        labels['org.opencontainers.image.version'],
        layers[-1].get('size') if layers else None,
    )


async def _image_records(
    repository: str, tag: str, registry_config: str, timeout: float
) -> tuple[str, str | None, dict]:
    ref = f'{repository}:{tag}'
    async with asyncio.timeout(timeout):
        raw = await oc_image_info.oc_image_info__cached_async(ref, '--show-multiarch', registry_config=registry_config)
    observed = datetime.now(UTC).isoformat()
    records = json.loads(raw)
    if isinstance(records, dict):
        records = [records]
    if not isinstance(records, list) or not records or not all(isinstance(r, dict) for r in records):
        raise ValueError('Invalid image info')
    parents = {item.get('listDigest') or None for item in records}
    if len(parents) != 1 or (len(records) > 1 and None in parents):
        raise ValueError('Ambiguous manifest list')
    parent = parents.pop()
    platforms = {}
    for item in records:
        go_arch = item['config']['architecture']
        if go_arch not in arch_util.GO_ARCHES or go_arch == 'multi':
            continue
        platform_arch = arch_util.brew_arch_for_go_arch(go_arch)
        if platform_arch in platforms:
            raise ValueError('Duplicate image architecture')
        platforms[platform_arch] = item
    return observed, _reference(repository, parent) if parent else None, platforms


def _build_labels(labels: dict, role: str) -> dict:
    """Separate the layered OS source from the base image's inherited labels."""

    def label(key):
        value = labels.get(key)
        return value if isinstance(value, str) and value else None

    result = {'commit': label('io.openshift.build.commit.id'), 'tag': label('coreos.build.manifest-list-tag')}
    if role == 'node':
        versions = label('io.openshift.build.versions') or ''
        machine_os = re.search(r'(?:^|[,\s])machine-os=([^,\s]+)', versions)
        result['base_os_build'] = machine_os[1] if machine_os else label('org.opencontainers.image.version')
        if (label('vcs-url') or '').removesuffix('.git') == 'https://github.com/coreos/rhel-coreos-config':
            revision = label('vcs-ref') or ''
            if re.fullmatch(r'[0-9a-f]{40}', revision):
                result['base_config_revision'] = revision

    # Non-ART builds can inherit the component and version of UBI or the base OS.
    component = label('com.redhat.component') or ''
    expected = 'rhcos-node-image' if role == 'node' else 'rhcos-node-extensions'
    version, release = label('version') or '', label('release') or ''
    if re.fullmatch(expected + r'(?:-rhel[0-9]+)?-container', component) and all(
        re.fullmatch(r'[a-zA-Z0-9._-]+', value) for value in (version, release)
    ):
        result['art_nvr'] = f'{component}-{version}-{release}'
    return result


async def resolve_pullspecs(repository: str, tag: str, registry_config: str) -> tuple[str | None, dict[str, str], dict]:
    """Resolve the manifest list and its children from the same tag lookup."""
    parsed = parse_tag(tag, tag.partition('-')[0])
    if not REPOSITORY.fullmatch(repository) or not parsed:
        raise ValueError('Expected a timestamped image tag')
    _, parent, records = await _image_records(repository, tag, registry_config, 60)
    metadata = {}
    for arch, item in records.items():
        config = item['config']
        labels = (config.get('config') or {}).get('Labels') or {}
        metadata[arch] = {
            'created': config.get('created'),
            'final_layer_bytes': item['layers'][-1].get('size') if item.get('layers') else None,
            **_build_labels(labels, parsed[3]),
        }
    return parent, {arch: _reference(repository, info['digest']) for arch, info in records.items()}, metadata


async def inspect_image(payload: Payload, arch: str, registry_config: str, *, timeout: float = 60) -> Image:
    """Capture all reported platforms and verify the selected platform against the frozen list."""
    ref = f'{payload.repository}:{payload.tag}'
    observed, list_pullspec, records = await _image_records(payload.repository, payload.tag, registry_config, timeout)
    image = Image(ref, observed, list_pullspec, {key: _platform(payload, item) for key, item in records.items()})
    if arch not in image.platforms:
        image.errors[arch] = 'missing platform'
    elif image.list_pullspec:
        go_arch = arch_util.go_arch_for_brew_arch(arch)
        try:
            async with asyncio.timeout(timeout):
                info = await util.oc_image_info_for_arch_async(
                    image.list_pullspec, go_arch, registry_config=registry_config
                )
            if (
                info['config']['architecture'] != go_arch
                or info.get('listDigest') not in (None, '', image.list_pullspec.split('@')[1])
                or _reference(payload.repository, info['digest']) != image.platforms[arch].pullspec
            ):
                image.errors[arch] = 'inconsistent platform digest or architecture'
        except (OSError, ValueError, KeyError, TypeError):
            image.errors[arch] = 'platform verification failed'
    return image


async def extract_inventory(
    image: str, arch: str, pullspec: str, registry_config: str, *, timeout: int = 120
) -> Inventory:
    repository, digest = pullspec.split('@', 1)
    if arch not in ARCHES or image not in _METADATA or _reference(repository, digest) != pullspec:
        raise ValueError('Invalid extraction parameters')
    source = _METADATA[image]
    start = monotonic()
    packages = None
    # Each timed-out transfer may leave partial metadata. Retry in a fresh directory.
    for deadline in (timeout, 2 * timeout, 3 * timeout):
        with tempfile.TemporaryDirectory(prefix='rhcos-') as directory:
            try:
                if image == 'extensions':
                    # Keep a progressing download alive, but cap all attempts at 1+2+3 timeout periods.
                    remaining = 6 * timeout - (monotonic() - start)
                    if remaining <= 0:
                        state = 'timeout'
                        break
                    async with asyncio.timeout(remaining):
                        await extract_extensions(repository, digest, registry_config, Path(directory), deadline)
                    rc = 0
                else:
                    command = [
                        'oc',
                        'image',
                        'extract',
                        f'{pullspec}[-1]',
                        '--path',
                        f'{source}:{directory}',
                        '--confirm',
                        f'--registry-config={registry_config}',
                    ]
                    rc, _, _ = await exectools.cmd_gather_async(command, check=False, timeout=deadline)
                path = Path(directory, Path(source).name)
                if rc:
                    state = 'extraction failed'
                elif not path.is_file():
                    state = 'missing metadata'
                elif path.is_symlink() or path.stat().st_size > 16 * 1024 * 1024:
                    state = 'unsupported metadata'
                else:
                    document = json.loads(path.read_bytes())
                    if image == 'extensions' and document == {}:
                        packages = repository_packages(Path(directory), arch)
                    else:
                        packages = parse_inventory(image, arch, document)
                    state = 'complete'
            except TimeoutError:
                continue
            except OSError:
                state = 'extraction failed'
            except (ValueError, RecursionError):
                state = 'unsupported metadata'
        break
    else:
        state = 'timeout'
    return Inventory(state, packages, monotonic() - start)


async def floating_tag(payload: Payload, registry_config: str) -> tuple[str, str | None]:
    """Resolve the current timestamped tag only when every platform agrees."""
    _, parent, records = await _image_records(payload.repository, payload.tag, registry_config, 60)
    labels = {_platform(payload, record).labels['coreos.build.manifest-list-tag'] for record in records.values()}
    if len(labels) != 1:
        raise ValueError('Inconsistent floating tag labels')
    tag = labels.pop()
    parsed = parse_tag(tag, payload.tag.partition('-')[0]) if tag else None
    if not parsed or parsed[1] != payload.rhel_version or parsed[3] != payload.image:
        raise ValueError('Unexpected floating tag label')
    return tag, parent
