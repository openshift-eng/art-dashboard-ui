"""Run read-only collection probes. See python -m rhcos_dashboard --help."""

import argparse
import asyncio
import json
import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

from ruamel.yaml.error import YAMLError

from .config import ARCHES, load_stream
from .discovery import discover_repositories
from .registry import DiscoveryError


async def _run(args: argparse.Namespace) -> int:
    stream = load_stream(args.build_data, args.stream)
    if args.action == 'config':
        result = asdict(stream)
    elif args.action == 'discover':
        scans = await discover_repositories(stream, args.registry_config, after=args.after, max_pages=args.pages)
        result = {'configuration_commit': stream.configuration_commit, 'scans': [asdict(scan) for scan in scans]}
    else:
        from .service import inspect_pair

        if not args.registry_config.is_file():
            raise ValueError('Registry configuration is missing')
        result = await inspect_pair(stream, args.rhel, args.arch, str(args.registry_config.resolve()), args.publication)
    print(json.dumps(result, indent=2))
    return 0 if result.get('collection', {}).get('state', 'complete') == 'complete' else 1


def _main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build-data', type=Path, default=os.getenv('BUILD_DATA'))
    parser.add_argument('--stream', required=True, help='Layered OpenShift group version, e.g. 5.0')
    actions = parser.add_subparsers(dest='action', required=True)
    actions.add_parser('config')
    scan = actions.add_parser('discover')
    scan.add_argument('--registry-config', type=Path, default=Path.home() / '.docker/config.json')
    scan.add_argument('--after', help='Resume after the next_cursor tag from a previous scan')
    scan.add_argument('--pages', type=int, default=100)
    inspect = actions.add_parser('inspect')
    inspect.add_argument('--rhel', required=True)
    inspect.add_argument('--arch', choices=ARCHES, default='x86_64')
    inspect.add_argument('--registry-config', required=True, type=Path)
    inspect.add_argument('--publication', help='Timestamped publication ID. Omit to inspect floating tags.')
    args = parser.parse_args()
    try:
        return asyncio.run(_run(args))
    except DiscoveryError as error:
        print(error, file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, YAMLError):
        print('Collection failed. Check build-data, selection, registry config and deadlines.', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(_main())
