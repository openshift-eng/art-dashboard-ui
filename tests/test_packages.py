from pathlib import Path

import pytest

from rhcos_dashboard.inspection import exectools, extract_inventory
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
        ('{}', 'complete'),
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

    async def run(command, check, timeout):
        source, directory = command[5].split(':')
        assert command == [
            'oc',
            'image',
            'extract',
            ref + '[-1]',
            '--path',
            f'/usr/share/rpm-ostree/extensions.json:{directory}',
            '--confirm',
            '--registry-config=/config path',
        ]
        assert not check and timeout == 120 * (len(directories) + 1)
        directories.append(Path(directory))
        if content == 'timeout' or (content == 'recover' and len(directories) < 3):
            raise TimeoutError
        if content is not None:
            Path(directory, Path(source).name).write_text('{}' if content == 'recover' else content)
        return int(content == 'fail'), '', 'sensitive'

    monkeypatch.setattr(exectools, 'cmd_gather_async', run)
    result = await extract_inventory('extensions', 'x86_64', ref, '/config path')
    assert result.state == state
    assert result.packages == ([] if state == 'complete' else None)
    assert len(directories) == (3 if content in ('timeout', 'recover') else 1)
    assert all(not directory.exists() for directory in directories)
