import asyncio
import gzip
import hashlib
import io
import tarfile
from unittest.mock import AsyncMock, MagicMock

import pytest
from backports import zstd

from rhcos_dashboard import layer

pytestmark = pytest.mark.asyncio


def _tar():
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode='w') as archive:
        for name, value in [
            ('extensions/repodata/abc-primary.xml.gz', b'index'),
            ('extensions/pkg.rpm', b'large' * 100000),
            ('extensions.json', b'{}'),
        ]:
            member = tarfile.TarInfo('./usr/share/rpm-ostree/' + name)
            member.size = len(value)
            archive.addfile(member, io.BytesIO(value))
    return raw.getvalue()


def _response(data):
    response = MagicMock(status=200)
    response.content = asyncio.StreamReader()
    response.content.feed_data(data)
    response.content.feed_eof()
    return response


@pytest.mark.parametrize('compression', ['gzip', 'zstd', 'tar'])
@pytest.mark.parametrize(
    'destination', ['https://cdn01.quay.io/file', 'https://s3.us-east-1.amazonaws.com/quayio-production-s3/file']
)
async def test_single_download(tmp_path, compression, destination):
    data = {'gzip': gzip.compress, 'zstd': zstd.compress, 'tar': bytes}[compression](_tar())
    descriptor = dict(
        size=len(data), mediaType='layer.' + compression, digest='sha256:' + hashlib.sha256(data).hexdigest()
    )
    redirect = MagicMock(status=302, headers={'Location': destination})
    client = MagicMock(get=AsyncMock(side_effect=[redirect, _response(data)]))
    await layer._download(client, 'https://quay.io/blob', {'Authorization': 'test'}, descriptor, tmp_path)
    assert client.get.await_count == 2
    assert client.get.await_args.kwargs == {'allow_redirects': False}
    assert (tmp_path / 'extensions.json').read_bytes() == b'{}'
    assert (tmp_path / 'repodata/abc-primary.xml.gz').read_bytes() == b'index'
    assert not list(tmp_path.rglob('*.rpm'))


async def test_unverified_layer_never_published(tmp_path):
    data = _tar()
    client = MagicMock(get=AsyncMock(return_value=_response(data)))
    descriptor = dict(size=len(data), mediaType='layer.tar', digest='sha256:' + '0' * 64)
    with pytest.raises(ValueError, match='verification failed'):
        await layer._download(client, 'https://quay.io/blob', {}, descriptor, tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    'destination',
    [
        'https://example.org/blob',
        'https://s3.us-east-1.amazonaws.com/another-bucket/file',
        'https://s3.us-east-1.amazonaws.com/quayio-production-s3-other/file',
        'http://s3.us-east-1.amazonaws.com/quayio-production-s3/file',
    ],
)
async def test_unexpected_redirect(tmp_path, destination):
    redirect = MagicMock(status=302, headers={'Location': destination})
    client = MagicMock(get=AsyncMock(return_value=redirect))
    with pytest.raises(OSError, match='redirect'):
        await layer._download(client, 'https://quay.io/blob', {}, {}, tmp_path)
    client.get.assert_awaited_once()


async def test_corrupt_manifest_rejected_before_blob_request(monkeypatch, tmp_path):
    manifest = MagicMock(status=200)
    manifest.__aenter__.return_value = manifest
    manifest.content.iter_chunked.return_value.__aiter__.return_value = [b'{}']
    client = MagicMock()
    client.__aenter__.return_value = client
    client.get.return_value = manifest
    monkeypatch.setattr(layer.aiohttp, 'ClientSession', MagicMock(return_value=client))
    monkeypatch.setattr(layer, 'authorize', AsyncMock(return_value='test'))
    with pytest.raises(ValueError, match='Manifest verification'):
        await layer.extract_extensions('quay.io/org/repo', 'sha256:' + '0' * 64, '/config', tmp_path, 120)
    client.get.assert_called_once()
    assert not list(tmp_path.iterdir())
