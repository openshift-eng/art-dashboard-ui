"""Stream a Quay extensions layer once, retaining only inventory metadata."""

import asyncio
import gzip
import hashlib
import io
import json
import re
import tarfile
import zlib
from pathlib import Path

import aiohttp
from backports import zstd
from yarl import URL

from .config import DIGEST
from .registry import DiscoveryError, authorize

_ACCEPT = 'application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json'
_PRIMARY = re.compile(r'usr/share/rpm-ostree/extensions/repodata/(?:[a-f0-9]+-)?primary\.xml(?:\.gz|\.zst)?')
_LIMIT = 16 * 1024 * 1024
_CHUNK = 256 * 1024


class _Reader(io.RawIOBase):
    """Bridge the async response to a blocking tar reader running outside the event loop."""

    def __init__(self, response, size):
        self.loop = asyncio.get_running_loop()
        self.content = response.content
        self.remaining = size
        self.digest = hashlib.sha256()

    def readable(self):
        return True

    def readinto(self, buffer):
        size = len(buffer)
        chunk = asyncio.run_coroutine_threadsafe(self.content.read(min(size, _CHUNK)), self.loop).result()
        self.remaining -= len(chunk)
        if self.remaining < 0:
            raise ValueError('Layer exceeds declared size')
        self.digest.update(chunk)
        buffer[: len(chunk)] = chunk
        return len(chunk)


def _extract(reader, media):
    reader = io.BufferedReader(reader, buffer_size=_CHUNK)
    entries = {}
    if media.endswith('gzip'):
        stream = gzip.GzipFile(fileobj=reader)
    elif media.endswith('zstd'):
        stream = zstd.ZstdFile(reader)
    elif media.endswith('.tar'):
        stream = reader
    else:
        raise ValueError('Unsupported layer compression')
    with tarfile.open(fileobj=stream, mode='r|', bufsize=_CHUNK) as archive:
        for member in archive:
            name = member.name.removeprefix('./')
            if name == 'usr/share/rpm-ostree/extensions.json':
                target = Path('extensions.json')
            elif _PRIMARY.fullmatch(name):
                target = Path('repodata') / Path(name).name
            else:
                continue
            if not member.isfile() or not 0 <= member.size <= _LIMIT or target in entries or len(entries) >= 2:
                raise ValueError('Invalid inventory entry')
            with archive.extractfile(member) as source:
                entries[target] = source.read()
    # tarfile stops at the end marker, before any trailing compressed bytes.
    while reader.read(_CHUNK):
        pass
    return entries


async def _download(client, url, headers, layer, directory):
    response = await client.get(url, headers=headers, allow_redirects=False)
    if response.status in (302, 307):
        response.release()
        location = URL(response.headers.get('Location', ''), encoded=True)
        # Quay may serve in-region clients directly from its production bucket.
        quay_bucket = location.host == 's3.us-east-1.amazonaws.com' and location.raw_path.startswith(
            '/quayio-production-s3/'
        )
        quay_cdn = re.fullmatch(r'cdn[0-9]*\.quay\.io', location.host or '')
        if (
            location.scheme != 'https'
            or location.user is not None
            or location.port != 443
            or not (quay_bucket or quay_cdn)
        ):
            raise OSError('Unexpected Quay redirect')
        # Signed CDN requests must never carry the registry token.
        response = await client.get(location, allow_redirects=False)
    async with response:
        if response.status != 200:
            raise OSError('Layer unavailable')
        reader = _Reader(response, layer['size'])
        entries = await asyncio.to_thread(_extract, reader, layer['mediaType'])
        if reader.remaining or 'sha256:' + reader.digest.hexdigest() != layer['digest']:
            raise ValueError('Layer verification failed')
        for path, data in entries.items():
            target = directory / path
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(data)


async def extract_extensions(repository, digest, config, directory, timeout):
    """Verify the platform manifest and its final blob before returning either file."""
    base = 'https://quay.io/v2/' + repository.removeprefix('quay.io/')
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=None, sock_connect=20, sock_read=timeout),
            read_bufsize=_CHUNK,
            auto_decompress=False,
            headers={'Accept-Encoding': 'identity'},
        ) as client:
            token = await authorize(client, repository, Path(config))
            headers = {'Authorization': f'Bearer {token}'}
            async with client.get(
                f'{base}/manifests/{digest}', headers={**headers, 'Accept': _ACCEPT}, allow_redirects=False
            ) as response:
                if response.status != 200:
                    raise OSError('Manifest unavailable')
                raw = bytearray()
                async for chunk in response.content.iter_chunked(_CHUNK):
                    raw.extend(chunk)
                    if len(raw) > _LIMIT:
                        raise ValueError('Oversized manifest')
            if 'sha256:' + hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError('Manifest verification failed')
            layer = json.loads(raw)['layers'][-1]
            if (
                not DIGEST.fullmatch(layer['digest'])
                or not isinstance(layer['size'], int)
                or not isinstance(layer['mediaType'], str)
            ):
                raise ValueError('Invalid layer descriptor')
            await _download(client, f'{base}/blobs/{layer["digest"]}', headers, layer, directory)
    except TimeoutError:
        raise
    except (DiscoveryError, aiohttp.ClientError) as exc:
        raise OSError('Registry transfer failed') from exc
    except (KeyError, IndexError, TypeError, tarfile.TarError, EOFError, zlib.error, zstd.ZstdError) as exc:
        raise ValueError('Invalid layer metadata') from exc
