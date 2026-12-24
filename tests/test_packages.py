import pytest

from rhcos_dashboard import inspection
from rhcos_dashboard.inspection import extract_inventory
from rhcos_dashboard.packages import kernels, parse_inventory


def test_kernel_order_provenance_and_epoch():
    node = parse_inventory(
        'node',
        'aarch64',
        {
            'rpmdb.pkglist': [
                ['kernel-64k-core', 0, '5.14.0', '1.el9', 'aarch64'],
                ['kernel-core', '0', '5.14.0', '1.el9', 'aarch64'],
            ]
        },
    )
    extensions = parse_inventory(
        'extensions',
        'aarch64',
        {
            'qemu-img': '15:6.2.0-11.module+el8.6.0+16538+01ea313d.6.noarch',
            'kernel-rt-core': '5.14.0-1.rt.el9.aarch64',
            'kernel-core': '5.14.0-1.el9.aarch64',
        },
    )
    qemu, rt, core = extensions
    assert qemu.image_arch == 'aarch64' and qemu.rpm_arch == 'noarch'
    assert qemu.epoch == qemu.raw_epoch == '15'
    assert rt.epoch_defaulted and rt.raw_epoch is None
    assert rt.nevra == 'kernel-rt-core-0:5.14.0-1.rt.el9.aarch64'
    assert node[0].raw_epoch == 0 and not node[0].epoch_defaulted
    assert kernels(node + extensions) == [core, node[1], node[0], rt]


@pytest.mark.parametrize(
    'document',
    [{}, {'rpmdb.pkglist': []}, {'rpmdb.pkglist': [[]]}, {'rpmdb.pkglist': [['pkg', 'x', '1', '2', 'noarch']]}],
)
def test_invalid_node_inventory(document):
    with pytest.raises(ValueError):
        parse_inventory('node', 'x86_64', document)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'content,state',
    [
        ('{}', 'unsupported metadata'),
        ('{"kernel":"6.12-1.el10.x86_64"}', 'complete'),
        (None, 'missing metadata'),
        ('[]', 'unsupported metadata'),
        ('{"pkg":"bad"}', 'unsupported metadata'),
        ('{', 'unsupported metadata'),
        ('fail', 'extraction failed'),
        ('timeout', 'timeout'),
        ('recover', 'complete'),
    ],
)
async def test_extraction(monkeypatch, content, state):
    ref = 'quay.io/org/repo@sha256:' + '1' * 64
    directories = []

    async def run(repository, digest, config, directory, timeout):
        assert repository + '@' + digest == ref
        assert config == '/config path'
        assert timeout == 120 * (len(directories) + 1)
        directories.append(directory)
        if content == 'fail':
            raise OSError
        if content == 'timeout' or (content == 'recover' and len(directories) < 3):
            raise TimeoutError
        if content is not None:
            (directory / 'extensions.json').write_text(
                '{"kernel":"6.12-1.el10.x86_64"}' if content == 'recover' else content
            )

    monkeypatch.setattr(inspection, 'extract_extensions', run)
    result = await extract_inventory('extensions', 'x86_64', ref, '/config path')
    assert result.state == state
    if state == 'complete':
        assert result.packages[0].name == 'kernel'
    else:
        assert result.packages is None
    assert len(directories) == (3 if content in ('timeout', 'recover') else 1)
    assert all(not directory.exists() for directory in directories)


@pytest.mark.asyncio
@pytest.mark.parametrize('suffix', ['gz', 'zst'])
async def test_repo_fallback(monkeypatch, suffix):
    import gzip
    from unittest.mock import AsyncMock

    from backports import zstd

    def run(repository, digest, config, directory, timeout):
        (directory / 'extensions.json').write_text('{}')
        xml = b"""<metadata xmlns="http://linux.duke.edu/metadata/common" packages="2">
          <package type="rpm"><name>kernel-core</name><arch>ppc64le</arch>
            <version epoch="0" ver="6.12.0" rel="211.84.1.el10_2"/></package>
          <package type="rpm"><name>example</name><arch>noarch</arch>
            <version epoch="2" ver="1" rel="3"/></package>
        </metadata>"""
        compress = gzip.compress if suffix == 'gz' else zstd.compress
        (directory / 'repodata').mkdir()
        (directory / 'repodata' / f'abc-primary.xml.{suffix}').write_bytes(compress(xml))
        return 0, '', ''

    extract = AsyncMock(side_effect=run)
    monkeypatch.setattr(inspection, 'extract_extensions', extract)
    result = await extract_inventory('extensions', 'ppc64le', 'quay.io/org/repo@sha256:' + '1' * 64, '/config')
    extract.assert_awaited_once()
    assert [p.nevra for p in result.packages] == [
        'kernel-core-0:6.12.0-211.84.1.el10_2.ppc64le',
        'example-2:1-3.noarch',
    ]


@pytest.mark.parametrize(
    'payload', [b'<metadata/>', b'broken', b'<metadata xmlns="http://linux.duke.edu/metadata/common" packages="1"/>']
)
def test_incomplete_repo_index_rejected(tmp_path, payload):
    from rhcos_dashboard.repodata import repository_packages

    repo = tmp_path / 'repodata'
    repo.mkdir()
    (repo / 'primary.xml').write_bytes(payload)
    with pytest.raises(ValueError):
        repository_packages(tmp_path, 'ppc64le')
