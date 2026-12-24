"""Discover layered streams from revision-pinned ocp-build-data groups."""

import json
import logging
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.request import urlopen

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

_PROJECT = 'openshift-eng/ocp-build-data'
_REPO = f'repos/{_PROJECT}'
_PUBLIC = os.environ.get('PUBLIC_BUILD_DATA') == '1'
_VERSION = re.compile(r'[0-9]+\.[0-9]+')
ARCHES = ('x86_64', 'aarch64', 'ppc64le', 's390x')
SUFFIX = {'node': 'node-image', 'extensions': 'node-image-extensions'}
REPOSITORY = re.compile(r'quay\.io/[a-z0-9][a-z0-9._-]*(?:/[a-z0-9][a-z0-9._-]*)+')
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')


@dataclass(frozen=True)
class Payload:
    name: str
    image: str
    rhel_version: str
    repository: str
    tag: str
    primary: bool


@dataclass(frozen=True)
class Stream:
    version: str
    configuration_commit: str
    arches: tuple[str, ...]
    from_art: bool
    payloads: tuple[Payload, ...]
    dtk_checks: tuple[tuple[str, str, tuple[str, ...]], ...] = ()

    @property
    def repositories(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(p.repository for p in self.payloads))

    @property
    def floating_streams(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(p.tag.split('-', 1)[0] for p in self.payloads))


def _dtk_checks(checks, components):
    if not isinstance(checks, dict):
        return ()
    if all(isinstance(value, list) for value in checks.values()):
        checks = {'rhel-coreos': checks}
    return tuple(
        (component, key, tuple(packages))
        for component, requirements in checks.items()
        if component in components and isinstance(requirements, dict)
        for key, packages in requirements.items()
        if isinstance(key, str)
        and 'driver-toolkit' in key
        and isinstance(packages, list)
        and all(isinstance(name, str) for name in packages)
        and {'kernel', 'kernel-rt'}.intersection(packages)
    )


def render_group(version: str, commit: str, group: dict) -> Stream:
    variables = group['vars']
    if not _VERSION.fullmatch(version) or version != f'{variables["MAJOR"]}.{variables["MINOR"]}':
        raise ValueError('Unexpected build-data stream')
    arches = tuple(group['arches'])
    if not arches or not set(arches) <= set(ARCHES):
        raise ValueError('Unsupported group architectures')
    rhcos = group['rhcos']
    if rhcos.get('layered_rhcos') is not True:
        raise ValueError('Layered RHCOS is disabled')
    payloads = []
    seen = set()
    for entry in rhcos['payload_tags']:
        rhel = str(entry['rhel_version']).format_map(variables)
        repository, tag = entry['rhcos_index_tag'].format_map(variables).rsplit(':', 1)
        if not REPOSITORY.fullmatch(repository) or not re.fullmatch(r'[0-9]+\.[0-9]+', rhel):
            raise ValueError('Invalid payload repository or RHEL version')
        image = {'commitmeta': 'node', 'meta': 'extensions'}[entry['meta_type']]
        # A new stream can temporarily consume another stream's floating tags.
        source, _, suffix = tag.partition('-')
        if not _VERSION.fullmatch(source) or suffix != f'{rhel}-{SUFFIX[image]}' or (rhel, image) in seen:
            raise ValueError('Unexpected or duplicate payload tag')
        seen.add((rhel, image))
        payloads.append(Payload(entry['name'], image, rhel, repository, tag, entry.get('primary', False)))
    if not payloads:
        raise ValueError('Missing RHCOS payload tags')
    checks = rhcos.get('require_consistency')
    dtk_checks = _dtk_checks(checks, {p.name for p in payloads})
    if 'require_consistency' in rhcos and not dtk_checks:
        logging.getLogger(__name__).warning('OpenShift %s require_consistency has no usable DTK kernel checks', version)
    return Stream(version, commit, arches, rhcos.get('from_art') is True, tuple(payloads), dtk_checks)


@dataclass
class Catalog:
    streams: dict[str, Stream]
    failures: tuple[str, ...]


def _read(*args: str | Path) -> str:
    return subprocess.check_output(args, text=True, timeout=15, stderr=subprocess.PIPE)


def _revisions(checkout: Path | None) -> dict[str, str]:
    if checkout is not None:
        lines = _read(
            'git',
            '-C',
            checkout,
            'for-each-ref',
            '--format=%(refname:strip=3) %(objectname)',
            'refs/remotes/origin/openshift-*',
        )
        refs = (line.split() for line in lines.splitlines())
    elif _PUBLIC:
        lines = _read('git', 'ls-remote', '--heads', f'https://github.com/{_PROJECT}.git', 'refs/heads/openshift-*')
        refs = ((ref.removeprefix('refs/heads/'), sha) for sha, ref in (line.split() for line in lines.splitlines()))
    else:
        data = json.loads(_read('gh', 'api', f'{_REPO}/git/matching-refs/heads/openshift-'))
        refs = ((item['ref'].removeprefix('refs/heads/'), item['object']['sha']) for item in data)
    return {
        branch.removeprefix('openshift-'): revision
        for branch, revision in refs
        if re.fullmatch(r'openshift-[0-9]+\.[0-9]+', branch)
    }


def read_yaml(checkout: Path | None, commit: str, filename: str) -> dict:
    if checkout is not None:
        content = _read('git', '-C', checkout, 'show', f'{commit}:{filename}')
    elif _PUBLIC:
        with urlopen(f'https://raw.githubusercontent.com/{_PROJECT}/{commit}/{filename}', timeout=15) as response:
            content = response.read()
    else:
        content = _read(
            'gh', 'api', '-H', 'Accept: application/vnd.github.raw+json', f'{_REPO}/contents/{filename}?ref={commit}'
        )
    return YAML(typ='safe').load(content)


@lru_cache(maxsize=128)
def _read_group(checkout: Path | None, version: str, commit: str) -> Stream | None:
    group = read_yaml(checkout, commit, 'group.yml')
    if not isinstance(group, dict):
        raise ValueError('Invalid group configuration')
    rhcos = group.get('rhcos')
    if not isinstance(rhcos, dict) or rhcos.get('layered_rhcos') is not True:
        return None
    return render_group(version, commit, group)


def load_catalog(checkout: Path | None) -> Catalog:
    revisions = _revisions(checkout)
    streams = {}
    failures = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = {version: pool.submit(_read_group, checkout, version, commit) for version, commit in revisions.items()}
        for version in sorted(jobs, key=lambda v: tuple(map(int, v.split('.')))):
            try:
                stream = jobs[version].result()
            except (OSError, subprocess.SubprocessError, YAMLError, ValueError, KeyError, TypeError, AttributeError):
                failures.append(version)
                continue
            if stream is not None:
                streams[version] = stream
    return Catalog(streams, tuple(failures))


def load_stream(checkout: Path | None, version: str) -> Stream:
    if not _VERSION.fullmatch(version):
        raise ValueError('Invalid stream')
    commit = _revisions(checkout).get(version)
    stream = _read_group(checkout, version, commit) if commit else None
    if stream is None:
        raise ValueError('Unsupported stream')
    return stream
