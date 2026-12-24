"""Discover tags in Quay and warm the dashboard's default builds every 30 minutes."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from time import sleep

from app import _collect, _remember_summary, _scan_stream, app

from . import cache
from .comparison import analyze
from .config import load_catalog


def _refresh(stream):
    scans = _scan_stream(stream, full=True)
    if not all(s.complete for s in scans):
        raise RuntimeError('Incomplete index')
    versions = {p.rhel_version for p in stream.payloads}
    builds = sorted((b for s in scans for b in s.publications), key=lambda b: b.publication_time, reverse=True)
    selected = []
    for build in builds:
        if build.rhel_version in versions:
            selected.append(build.id)
            versions.remove(build.rhel_version)
    return scans, selected or [b.id for b in builds[:1]]


def _warm(stream, scans, identity):
    while True:
        data, status = _collect(stream, scans, identity)
        if status != 202:
            break
        sleep(1)
    if status != 200:
        raise RuntimeError('Build unavailable')
    checks = analyze(data['images'], data['arches'], {'assemblies': [], 'dtks': []})
    _remember_summary(identity, data['images'], checks, stream)
    print(identity, 'unavailable:', checks['unavailable'], flush=True)
    return not any(
        image.get('error') == 'Image unavailable' or any('error' in p for p in image['platforms'].values())
        for image in data['images'].values()
    )


def main():
    client = cache._client()
    if not client or not client.ping():
        raise SystemExit('Redis required')
    catalog = load_catalog(app.config['BUILD_DATA'])
    failed = bool(catalog.failures or not catalog.streams)
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {pool.submit(_refresh, s): s for s in catalog.streams.values()}
        for job in as_completed(jobs):
            stream = jobs[job]
            try:
                scans, selected = job.result()
                for identity in selected:
                    if not _warm(stream, scans, identity):
                        failed = True
            except Exception as error:
                print(stream.version, 'refresh failed', type(error).__name__, flush=True)
                failed = True
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
