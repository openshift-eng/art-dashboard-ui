"""Compare like-for-like RPMs, and separate observations from payload predictions."""

import re
from collections import defaultdict
from datetime import datetime

from .packages import Package, kernels

ROLES = ('node', 'extensions')
_BASE = ('kernel', 'kernel-core', 'kernel-modules', 'kernel-modules-core', 'kernel-modules-extra')
_CONFLICT = 'CONFLICTING_INHERITED_DEPENDENCY'


def evr(rpm: Package) -> str:
    return f'{rpm.epoch}:{rpm.version}-{rpm.release}'


def package_diff(old: dict, new: dict) -> dict:
    def index(data):
        packages = defaultdict(set)
        for rpm in data['packages']:
            packages[rpm.name, rpm.rpm_arch].add(evr(rpm))
        return packages

    changes = []
    missing = []
    for role in ROLES:
        before, after = (images[role]['platforms'] for images in (old, new))
        for arch in sorted(before.keys() | after.keys()):
            if any('packages' not in side.get(arch, {}) for side in (before, after)):
                missing.append(f'{arch} {role}')
                continue
            left, right = index(before[arch]), index(after[arch])
            for key in sorted(left.keys() | right.keys()):
                if left[key] != right[key]:
                    changes.append(
                        {
                            'role': role,
                            'arch': arch,
                            'name': key[0],
                            'rpm_arch': key[1],
                            'change': 'added' if not left[key] else 'removed' if not right[key] else 'changed',
                            'before': sorted(left[key]),
                            'after': sorted(right[key]),
                        }
                    )
    return {'changes': changes, 'unavailable': missing}


def _gap(node, extensions):
    try:
        delta = datetime.fromisoformat(extensions['created']) - datetime.fromisoformat(node['created'])
        return round(delta.total_seconds())
    except (TypeError, KeyError, ValueError):
        return None


def _requirements(packages, dtk):
    required = set()
    for p in packages:
        if p.image_arch not in dtk['arches']:
            continue
        flavor = 'kernel-rt' if p.name.startswith('kernel-rt-') else 'kernel'
        if p.name.removeprefix(flavor) not in ('-core', '-modules', '-modules-core', '-modules-extra'):
            continue
        if flavor == 'kernel-rt':
            if p.image_arch != 'x86_64' or ('.rt' in p.release and flavor not in dtk['packages']):
                continue
        elif flavor not in dtk['packages'] or (p.name == 'kernel-core' and p.image == 'extensions'):
            continue
        required.add(f'{flavor}-devel-{p.version}-{p.release}')
    return sorted(required)


def compare_dtks(packages, candidates):
    dtks = []
    for dtk in candidates:
        required = _requirements(packages, dtk)
        unmatched = [
            nvr
            for nvr in required
            if {rpm for rpm in dtk['kernels'] if rpm.rsplit('-', 2)[0] == nvr.rsplit('-', 2)[0]} != {nvr}
        ]
        dtks.append({**dtk, 'required': required, 'unmatched': unmatched})
    return dtks


def base_evr(value: str) -> str:
    """Compare RT builds using the base release while preserving epoch, version and dist tag."""
    version, separator, release = value.rpartition('-')
    parts = release.rsplit('.', 3)
    if separator and len(parts) == 4:
        base, rt, revision, dist = parts
        if (
            rt.startswith('rt')
            and rt[2:].isdigit()
            and revision.isdigit()
            and re.fullmatch(r'el[0-9]+(?:_[0-9]+)?', dist)
        ):
            return f'{version}-{base}.{dist}'
    return value


def analyze(images: dict, arches: list[str], evidence: dict) -> dict:
    issues, missing, packages = [], [], []
    gaps = {}
    versions = defaultdict(dict)

    def flag(kind, detail, code=None):
        issues.append(
            {'kind': kind, 'detail': detail, 'code': code, 'permittable': code != _CONFLICT if code else None}
        )

    for arch in arches:
        node, ext = (images[role]['platforms'].get(arch, {}) for role in ROLES)
        gap = gaps[arch] = _gap(node, ext)
        if gap is not None and abs(gap) >= 1800:
            flag('Build gap', f'{arch} · extensions built {abs(gap) / 60:.1f} min {"later" if gap > 0 else "earlier"}')
        if node.get('commit') and ext.get('commit') and node['commit'] != ext['commit']:
            flag('Source split', f'{arch} · node and extensions have different source commits')
        by_role = {}
        for role, platform in zip(ROLES, (node, ext)):
            if 'packages' not in platform:
                missing.append(f'{arch} {role}')
            if platform.get('tag') and platform['tag'] != images[role]['tag']:
                flag('Image tag mismatch', f'{arch} · {role} reports {platform["tag"]}')
            by_role[role] = defaultdict(set)
            for rpm in kernels(platform.get('packages', [])):
                packages.append(rpm)
                by_role[role][rpm.name].add(evr(rpm))
                if rpm.name in _BASE:
                    versions[role, rpm.name][arch] = sorted(by_role[role][rpm.name])
        base, extra = by_role.values()
        if 'packages' in node and not (base.get('kernel-core') or base.get('kernel')):
            missing.append(f'{arch} base kernel')
        for name in sorted(base.keys() & extra.keys()):
            if base[name] != extra[name]:
                flag(
                    'Node / extensions split',
                    f'{arch} · {name} · node {", ".join(sorted(base[name]))} · extensions {", ".join(sorted(extra[name]))}',
                )
        for flavor in ('64k', 'rt'):
            if flavor == '64k' and arch != 'aarch64':
                continue
            mismatches = defaultdict(list)
            for name in _BASE:
                alt = name.replace('kernel', f'kernel-{flavor}', 1)
                alternate = base.get(alt, set()) | extra.get(alt, set())
                standard = base.get(name) or base.get('kernel-core') or base.get('kernel')
                if not standard or not alternate:
                    continue
                normalized = {base_evr(v) for v in alternate} if flavor == 'rt' else alternate
                if standard != normalized:
                    mismatches[tuple(sorted(alternate)), tuple(sorted(standard))].append(alt)
            if mismatches:
                code = (
                    'FAILED_CROSS_RPM_VERSIONS_REQUIREMENT'
                    if flavor == 'rt'
                    and any('kernel-rt-core' in names for names in mismatches.values())
                    and base.get('kernel-core')
                    else None
                )
                details = [
                    f'{", ".join(names)} · {", ".join(variants)} vs base {", ".join(standard)}'
                    for (variants, standard), names in mismatches.items()
                ]
                flag(f'{flavor.upper()} / base split', f'{arch} · ' + ' · '.join(details), code)
    for (role, name), values in versions.items():
        if len({tuple(v) for v in values.values()}) > 1:
            detail = ' · '.join(f'{arch} {", ".join(v)}' for arch, v in values.items())
            groups = defaultdict(list)
            for arch, versions_for_arch in values.items():
                groups[tuple(versions_for_arch)].append(arch)
            majority = next((group for group in groups.values() if len(group) > len(values) / 2), [])
            flag('Cross-arch split', f'{role} {name} · {detail}', 'INCONSISTENT_RHCOS_RPMS')
            issues[-1].update(package=name, role=role, arches=[arch for arch in values if arch not in majority])
    for assembly in evidence['assemblies']:
        if not assembly['complete']:
            continue
        for pin in assembly['kernels']:
            name = pin.rsplit('-', 2)[0]
            installed = {
                p.nvr.replace(f'{name}-core-', f'{name}-', 1)
                for p in packages
                if p.name == f'{name}-core' and (p.image == 'node' or name == 'kernel-rt')
            }
            if installed - {pin}:
                flag(
                    'Assembly kernel conflict',
                    f'{assembly["name"]} requires {pin} · found {", ".join(sorted(installed))}',
                    _CONFLICT,
                )
    dtks = compare_dtks(packages, evidence['dtks'])
    for dtk in dtks:
        if dtk['unmatched'] and dtk['kernels']:
            flag(
                'DTK mismatch' if dtk['pinned'] else 'DTK candidate mismatch',
                f'{dtk["target"]} requires {", ".join(dtk["unmatched"])}',
                'FAILED_CONSISTENCY_REQUIREMENT' if dtk['pinned'] else None,
            )
    if any(i['permittable'] is False for i in issues):
        payload = 'Blocking · non-permittable'
    elif any(i['permittable'] for i in issues):
        payload = 'Would block without a permit'
    elif missing or not any(d['pinned'] and d['kernels'] and d['required'] for d in dtks):
        payload = 'Payload impact unknown'
    else:
        payload = 'No checked kernel blocker'
    return {'issues': issues, 'payload': payload, 'unavailable': missing, 'gap_seconds': gaps, 'dtks': dtks}
