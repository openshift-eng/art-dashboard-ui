"""Refresh the shared Driver Toolkit snapshot with python -m rhcos_dashboard.sync_dtk."""

from datetime import UTC
from pathlib import Path

from . import cache


def publish(rows):
    """Publish one complete, nonempty BigQuery export in a single Redis write."""
    builds = []
    for row in rows:
        build = dict(row)
        for key in ('end_time', 'exported'):
            build[key] = build[key].astimezone(UTC).strftime('%Y-%m-%d %H:%M:%S')
        if not build['nvr'] or not build['stream']:
            raise ValueError('Invalid DTK record')
        builds.append(build)
    if not builds:
        raise ValueError('Refusing to replace the DTK snapshot with an empty result')
    cache.put('dtk-snapshot', {'builds': builds})
    if (cache.get('dtk-snapshot') or {}).get('builds') != builds:
        raise RuntimeError('DTK snapshot write could not be verified')
    print(f'Published {len(builds)} DTK records')


if __name__ == '__main__':
    from google.cloud import bigquery

    sql = (Path(__file__).resolve().parents[1] / 'scripts/dtk.sql').read_text()
    with bigquery.Client(project='openshift-art') as client:
        publish(client.query(sql).result(timeout=300))
