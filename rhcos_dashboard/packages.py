"""Normalize installed node RPMs and extension contents without mixing provenance."""

from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class Package:
    image: str
    image_arch: str
    name: str
    epoch: str
    raw_epoch: str | int | None
    epoch_defaulted: bool
    version: str
    release: str
    rpm_arch: str
    nvr: str
    nevra: str


def _rpm(
    image: str, arch: str, name: str, raw_epoch: str | int | None, version: str, release: str, rpm_arch: str
) -> Package:
    for value in (name, version, release, rpm_arch):
        if not isinstance(value, str) or not value or any(c.isspace() or c == ':' for c in value):
            raise ValueError('Invalid RPM field')
    defaulted = raw_epoch is None
    epoch = '0' if defaulted else str(raw_epoch)
    if not epoch.isascii() or not epoch.isdigit():
        raise ValueError('Invalid RPM epoch')
    return Package(
        image,
        arch,
        name,
        epoch,
        raw_epoch,
        defaulted,
        version,
        release,
        rpm_arch,
        f'{name}-{version}-{release}',
        f'{name}-{epoch}:{version}-{release}.{rpm_arch}',
    )


def parse_rows(image: str, arch: str, rows: object) -> list[Package]:
    if not isinstance(rows, list) or (not rows and image == 'node'):
        raise ValueError('Missing or empty node package list')
    packages = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 5:
            raise ValueError('Unsupported RPM record')
        packages.append(_rpm(image, arch, *row))
    return packages


def parse_inventory(image: str, arch: str, document: object) -> list[Package]:
    if not isinstance(document, dict):
        raise ValueError('Expected a metadata object')
    packages = []
    if image == 'node':
        return parse_rows(image, arch, document.get('rpmdb.pkglist'))
    elif image == 'extensions':
        for name, evra in document.items():
            if not isinstance(evra, str):
                raise ValueError('Unsupported extension RPM record')
            evr, rpm_arch = evra.rsplit('.', 1)
            ev, release = evr.rsplit('-', 1)
            epoch, separator, version = ev.partition(':')
            packages.append(
                _rpm(image, arch, name, epoch if separator else None, version if separator else ev, release, rpm_arch)
            )
    else:
        raise ValueError('Unknown image role')
    return packages


def kernels(packages: Iterable[Package]) -> list[Package]:
    return sorted(
        (pkg for pkg in packages if pkg.name.startswith('kernel')),
        key=lambda pkg: (pkg.name != 'kernel-core', pkg.name, pkg.image_arch, pkg.image),
    )
