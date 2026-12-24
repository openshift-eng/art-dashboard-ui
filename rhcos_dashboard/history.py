"""Bounded background lookups for the local publication table."""

import asyncio
import os
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from functools import lru_cache
from threading import Lock

from . import cache
from .config import ARCHES, DIGEST
from .inspection import Inventory, extract_inventory, resolve_pullspecs
from .packages import kernels, parse_rows


def _worker_count(name: str, default: int) -> int:
    value = os.environ.get(name, str(default))
    if not value.isdecimal() or not 1 <= int(value) <= 32:
        raise ValueError(f'{name} must be an integer from 1 to 32')
    return int(value)


_rpm_workers = _worker_count('RHCOS_RPM_WORKERS', 8)
_manifest_workers = _worker_count('RHCOS_MANIFEST_WORKERS', 4)
_workers = ThreadPoolExecutor(max_workers=_rpm_workers)
_manifests = ThreadPoolExecutor(max_workers=_manifest_workers)
# Admit a page of three four-architecture builds without forcing clients to resubmit.
_limits = {'inventory': max(24, _rpm_workers), 'tags': max(12, _manifest_workers)}
_lock = Lock()
_jobs: dict[tuple[str, ...], Future] = {}


@lru_cache(maxsize=128)
def _inventory(role: str, arch: str, pullspec: str, registry_config: str) -> Inventory:
    # Cache only successful inventories by immutable platform reference.
    key = f'inventory:{role}:{arch}:{pullspec}'
    cached = cache.get(key)
    # Older collectors treated {} as proof that no RPMs were shipped.
    if cached and cached.get('packages') == [] and not cached.get('verified_empty'):
        cached = None
    if cached and isinstance(cached.get('packages'), list):
        try:
            rows = [[p['name'], p['epoch'], p['version'], p['release'], p['arch']] for p in cached['packages']]
            return Inventory('complete', parse_rows(role, arch, rows), 0)
        except (KeyError, TypeError, ValueError):
            pass
    result = asyncio.run(extract_inventory(role, arch, pullspec, registry_config))
    if result.packages is None:
        raise _InventoryError(result.state)
    cache.put(
        key,
        {
            'verified_empty': not result.packages,
            'packages': [
                {'name': p.name, 'epoch': p.raw_epoch, 'version': p.version, 'release': p.release, 'arch': p.rpm_arch}
                for p in result.packages
            ],
        },
    )
    return result


class _InventoryError(Exception):
    pass


def _valid_manifest(data, repository: str) -> bool:
    if not isinstance(data, dict) or not isinstance(data.get('metadata'), dict):
        return False
    refs = data.get('pullspecs')
    if not isinstance(refs, dict) or set(refs) != set(ARCHES) or 'list_pullspec' not in data:
        return False
    present = {arch for arch, ref in refs.items() if ref is not None}
    if not present or any(not isinstance(data['metadata'].get(arch), dict) for arch in present):
        return False
    for ref in [data['list_pullspec'], *refs.values()]:
        if ref is None:
            continue
        if (
            not isinstance(ref, str)
            or not ref.startswith(repository + '@')
            or not DIGEST.fullmatch(ref.partition('@')[2])
        ):
            return False
    return True


def _pullspecs(repository: str, tag: str, registry_config: str) -> dict:
    # This path only resolves timestamped publications. Floating tags use inspect_image.
    key = f'manifest:v2:{repository}:{tag}'
    cached = cache.get(key)
    if _valid_manifest(cached, repository):
        return cached
    try:
        parent, refs, metadata = asyncio.run(resolve_pullspecs(repository, tag, registry_config))
    except TimeoutError:
        return {'error': 'Image lookup timed out'}
    except (KeyError, TypeError, ValueError, OSError):
        return {'error': 'Image unavailable'}
    result = {'metadata': metadata, 'list_pullspec': parent, 'pullspecs': {arch: refs.get(arch) for arch in ARCHES}}
    if _valid_manifest(result, repository):
        cache.put(key, result)
    return result


def _inventory_data(role: str, arch: str, ref: str, registry_config: str) -> dict:
    try:
        inventory = _inventory(role, arch, ref, registry_config)
    except _InventoryError as error:
        return {'error': str(error)}
    kernel_rpms = kernels(inventory.packages)
    return {
        'pullspec': ref,
        'image': role,
        'image_arch': arch,
        'packages': inventory.packages,
        'package_count': len(inventory.packages),
        'kernels': [{'version': f'{p.version}-{p.release}', 'nevra': p.nevra, 'name': p.name} for p in kernel_rpms],
    }


def _submit(key: tuple[str, ...], retry: bool, work: Callable, *args: str) -> Future | None:
    """Share work across clients, with a finite backlog even on rapid pagination."""
    with _lock:
        job = _jobs.get(key)
        if job and not (retry and job.done() and (job.exception() or 'error' in job.result())):
            return job
        if sum(not pending.done() for k, pending in _jobs.items() if k[0] == key[0]) >= _limits[key[0]]:
            return None
        if len(_jobs) >= 128:
            oldest = next(k for k, existing in _jobs.items() if existing.done())
            del _jobs[oldest]
        pool = _manifests if key[0] == 'tags' else _workers
        job = pool.submit(work, *args)
        _jobs[key] = job
        return job


def pullspec_job(repository: str, tag: str, observed: str, registry_config: str, retry: bool) -> Future | None:
    return _submit(
        ('tags', repository, tag, observed, registry_config), retry, _pullspecs, repository, tag, registry_config
    )


def inventory_job(role: str, arch: str, pullspec: str, registry_config: str, retry: bool) -> Future | None:
    return _submit(
        ('inventory', role, arch, pullspec, registry_config),
        retry,
        _inventory_data,
        role,
        arch,
        pullspec,
        registry_config,
    )
