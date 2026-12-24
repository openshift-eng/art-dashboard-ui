"""Read the RPM repository bundled with an extensions image."""

import gzip
from pathlib import Path
from xml.etree.ElementTree import ParseError

from backports import zstd
from defusedxml import ElementTree

from .packages import Package, parse_rows

_LIMIT = 16 * 1024 * 1024


def repository_packages(directory: Path, arch: str) -> list[Package]:
    """Read primary metadata without following links or fetching repository URLs."""
    directory = directory / 'repodata'
    if directory.is_symlink():
        raise ValueError('Invalid repository directory')
    files = list(directory.glob('*-primary.xml*')) + list(directory.glob('primary.xml*'))
    if len(files) != 1:
        raise ValueError('Expected one primary RPM index')
    path = files[0]
    if path.is_symlink() or not path.is_file() or path.stat().st_size > _LIMIT:
        raise ValueError('Invalid primary RPM index')
    reader = {'.gz': gzip.open, '.zst': zstd.open, '.xml': open}.get(path.suffix)
    if not reader:
        raise ValueError('Unsupported primary RPM index compression')
    try:
        with reader(path, 'rb') as stream:
            data = stream.read(_LIMIT + 1)
        if len(data) > _LIMIT:
            raise ValueError('Oversized primary RPM index')
        root = ElementTree.fromstring(data, forbid_dtd=True)
    except (ParseError, EOFError, zstd.ZstdError, OSError) as exc:
        raise ValueError('Unreadable primary RPM index') from exc
    if root.tag != '{http://linux.duke.edu/metadata/common}metadata':
        raise ValueError('Invalid RPM metadata')
    rows = []
    for package in root.findall('{*}package'):
        version = package.find('{*}version')
        if version is None or package.get('type') != 'rpm':
            raise ValueError('Invalid RPM record')
        rows.append(
            [
                package.findtext('{*}name'),
                version.get('epoch'),
                version.get('ver'),
                version.get('rel'),
                package.findtext('{*}arch'),
            ]
        )
    if root.get('packages') != str(len(rows)):
        raise ValueError('Incomplete RPM index')
    return parse_rows('extensions', arch, rows)
