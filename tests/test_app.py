#!/usr/bin/env python3

"""
Unit tests for the ART Build History Flask application.
"""

import json
import os
import sys
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Add parent directory to path to import app
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))


# Helper function to create async generator mocks
async def async_generator_empty():
    """
    Empty async generator for mocking database searches.
    """
    return
    yield  # Make this a generator


@pytest.fixture
def app():
    """
    Create a test Flask application instance.
    """
    with patch('artcommonlib.bigquery.BigQueryClient'):
        with patch('artcommonlib.redis.get_value', return_value=None):
            with patch('artcommonlib.redis.set_value'):
                from app import KonfluxBuildHistory

                test_app = KonfluxBuildHistory()
                test_app.config['TESTING'] = True
                yield test_app


@pytest.fixture
def client(app):
    """
    Create a test client for the Flask application.

    Arg(s):
        app: Flask application fixture
    Return Value(s):
        Flask test client
    """
    return app.test_client()


def test_index_route(client):
    """
    Test that the index route returns successfully.
    """
    response = client.get('/')
    assert response.status_code == 200
    assert b'Build History' in response.data or b'html' in response.data


@pytest.mark.parametrize(
    'route',
    [
        '/build',
        '/diff',
        '/logs',
    ],
)
def test_routes_exist(client, route):
    """
    Test that main routes are accessible.

    Arg(s):
        client: Flask test client
        route: Route path to test
    """
    response = client.get(route)
    # Should either return 200 or redirect, but not 404
    assert response.status_code != 404


def test_static_files(client):
    """
    Test that static files are served correctly.
    """
    response = client.get('/static/js/index.js')
    assert response.status_code == 200


@pytest.fixture(params=['KonfluxBuildRecord', 'KonfluxBundleBuildRecord', 'KonfluxFbcBuildRecord'])
def cancelled_build(request):
    """
    Return a canceled record only when the query includes its type and outcome.
    """
    from artcommonlib.konflux import konflux_build_record

    record_class = getattr(konflux_build_record, request.param)
    build = record_class(
        name='stream-coreos',
        nvr='stream-coreos-1-1',
        record_id='canceled-record',
        group='okd-5.1',
        assembly='stream',
        outcome='cancelled',
        image_pullspec=None,
        start_time=datetime(2026, 12, 1, 10, tzinfo=timezone.utc),
        end_time=datetime(2026, 12, 1, 11, tzinfo=timezone.utc),
        build_pipeline_url='https://konflux.example/pipelineruns/canceled',
    )

    def database():
        db = MagicMock()

        async def search(**kwargs):
            if db.bind.call_args.args[0] is record_class and str(build.outcome) in kwargs['where']['outcome']:
                yield build

        db.search_builds_by_fields.side_effect = search
        return db

    with patch('app.KonfluxDb', side_effect=database):
        yield build


@pytest.mark.parametrize('outcome', ['cancelled', 'Cancelled'])
def test_search_includes_cancelled_builds(client, cancelled_build, outcome):
    """
    Fetch canceled records when the cancellation outcome is selected.
    """
    cancelled_build.outcome = outcome
    response = client.get(
        '/search?dateRange=2026-12-01&outcome=Cancelled',
        headers={'X-Requested-With': 'XMLHttpRequest'},
    )
    assert response.status_code == 200
    builds = response.get_json()['builds']
    assert len(builds) == 1
    assert builds[0]['record_id'] == cancelled_build.record_id
    assert builds[0]['outcome'] == outcome


def test_search_excludes_cancelled_builds_when_success_selected(client, cancelled_build):
    """Apply the selected outcome before the result limit in the database query."""
    response = client.get(
        '/search?dateRange=2026-12-01&outcome=Success',
        headers={'X-Requested-With': 'XMLHttpRequest'},
    )
    assert response.status_code == 200
    assert response.get_json()['builds'] == []


@pytest.mark.parametrize(
    ('selected', 'expected'),
    [
        ('outcome=Cancelled', ['Cancelled', 'cancelled']),
        ('outcome=cancelled', ['Cancelled', 'cancelled']),
        ('outcome=Success', ['Success', 'success']),
        (
            'outcome=Failure',
            [
                'BuildError',
                'PostBuildError',
                'ItsError',
                'ReleaseError',
                'build_error',
                'post_build_error',
                'its_error',
                'release_error',
                'failure',
            ],
        ),
        ('outcome=Success&outcome=Cancelled', ['Success', 'success', 'Cancelled', 'cancelled']),
    ],
)
def test_search_queries_only_selected_outcomes(client, selected, expected):
    """Translate outcome choices to database values before searching."""
    with patch.object(client.application, 'query', new_callable=AsyncMock) as query:
        query.return_value = {'builds': [], 'warnings': []}
        response = client.get(f'/search?dateRange=2026-12-01&{selected}')
    assert response.status_code == 200
    assert query.await_args.kwargs['outcomes'] == expected


def test_pending_search_includes_terminal_outcomes_for_deduplication(client):
    """Include completed records so stale Pending rows can be hidden by the UI."""
    from app import BUILD_OUTCOMES

    with patch.object(client.application, 'query', new_callable=AsyncMock) as query:
        query.return_value = {'builds': [], 'warnings': []}
        response = client.get('/search?dateRange=2026-12-01&outcome=Pending')
    assert response.status_code == 200
    assert query.await_args.kwargs['outcomes'] == BUILD_OUTCOMES


def test_cancelled_build_details(client, cancelled_build):
    """
    Open a canceled build without needing an explicit outcome parameter.
    """
    response = client.get(f'/build?nvr={cancelled_build.nvr}&record_id={cancelled_build.record_id}')
    assert response.status_code == 200
    assert '🚫</span> Canceled' in response.get_data(as_text=True)
    assert cancelled_build.build_pipeline_url in response.get_data(as_text=True)


@pytest.mark.parametrize('pipeline', ['', 'https://jenkins.example/post-build/1'])
def test_post_build_pipeline_in_build_status(client, pipeline):
    """
    Show the recorded post-build link or N/A within Build Status.
    """
    with patch.object(client.application, 'safe_redis_get', new_callable=AsyncMock) as cached:
        cached.return_value = json.dumps(
            {'nvr': 'rhcos-node-image-5.1-1', 'outcome': 'success', 'post_build_pipeline': pipeline}
        )
        response = client.get('/build?nvr=rhcos-node-image-5.1-1&record_id=record')
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    status = html.split('<h3>Build Status</h3>', 1)[1].split('</section>', 1)[0]
    field = status.split('<label>Post-Build Pipeline</label>', 1)[1].split('</div>', 1)[0]
    if pipeline:
        assert f'href="{pipeline}"' in field
    else:
        assert '<span>N/A</span>' in field


@pytest.fixture
def post_build_record():
    """
    Deserialize a successful BigQuery row using the installed dependency.
    """
    from artcommonlib.konflux.konflux_build_record import KonfluxBuildRecord
    from artcommonlib.konflux.konflux_db import KonfluxDb

    with patch('artcommonlib.bigquery.BigQueryClient'):
        source = KonfluxDb()
        source.bind(KonfluxBuildRecord)
        record = source.from_result_row(
            {
                'name': 'rhcos-node-extensions',
                'nvr': 'rhcos-node-extensions-container-v5.1.0-202612132125.p2.g4386d4e.assembly.stream.el9',
                'record_id': 'post-build-record',
                'group': 'openshift-5.1',
                'assembly': 'stream',
                'outcome': 'success',
                'post_build_pipeline': 'https://jenkins.example/post-build/886',
                'start_time': datetime(2026, 12, 13, 21, 25, tzinfo=timezone.utc),
                'end_time': datetime(2026, 12, 13, 22, tzinfo=timezone.utc),
            }
        )

    def database():
        db = MagicMock()

        async def search(**kwargs):
            if db.bind.call_args.args[0] is KonfluxBuildRecord:
                yield record

        db.search_builds_by_fields.side_effect = search
        return db

    with patch('app.KonfluxDb', side_effect=database):
        yield record


def test_search_preserves_post_build_pipeline_from_bigquery(client, post_build_record):
    """
    Preserve a successful callback URL through model conversion and the search API.
    """
    response = client.get(
        '/search?name=rhcos-node-extensions&group=openshift-5.1&outcome=Success'
        '&hermetic=both&dateRange=2026-12-12+to+2026-12-14',
        headers={'X-Requested-With': 'XMLHttpRequest'},
    )
    assert response.status_code == 200
    record = response.get_json()['builds'][0]
    assert record['nvr'] == post_build_record.nvr
    assert record['post_build_pipeline_url'] == 'https://jenkins.example/post-build/886'


def test_details_refresh_legacy_cache_without_post_build_pipeline(client, post_build_record):
    """
    Fetch complete records instead of reusing old cached data that lost the URL.
    """
    old_key = f'appdata:art-build-history:build-record:{post_build_record.record_id}'
    old_record = {'nvr': post_build_record.nvr, 'outcome': 'success'}
    with patch.object(client.application, 'safe_redis_get', new_callable=AsyncMock) as cached:
        cached.side_effect = lambda key: json.dumps(old_record) if key == old_key else None
        response = client.get(f'/build?nvr={post_build_record.nvr}&record_id={post_build_record.record_id}')
    assert response.status_code == 200
    status = response.get_data(as_text=True).split('<h3>Build Status</h3>', 1)[1].split('</section>', 1)[0]
    assert 'href="https://jenkins.example/post-build/886"' in status
    assert cached.await_args.args[0] != old_key


def test_cancelled_build_logs(client, cancelled_build):
    """
    Keep the canceled build identity and pipeline link on the logs page.
    """
    response = client.get(f'/logs?nvr={cancelled_build.nvr}&record_id={cancelled_build.record_id}&format=json')
    assert response.status_code == 200
    data = response.get_json()
    assert data['build_identity']['nvr'] == cancelled_build.nvr
    assert data['build_pipeline_url'] == cancelled_build.build_pipeline_url


def test_cancelled_build_diff_lookup(client, cancelled_build):
    """
    Find the canceled build before looking for a successful comparison build.
    """
    response = client.get(f'/diff?nvr={cancelled_build.nvr}&record_id={cancelled_build.record_id}&compare=previous')
    assert response.status_code == 200
    assert b'Unable to find successful build for comparison NVR: previous' in response.data


# Search Logic Tests


def test_extract_nvr_start_time_valid():
    """
    Test extracting datetime from valid NVR format.
    """
    from app import KonfluxBuildHistory

    nvr = 'openshift-cli-4.15.0-202401151030.p0.g12a3b4c.assembly.stream.el9'
    result = KonfluxBuildHistory.extract_nvr_start_time(nvr)
    assert result == datetime(2024, 1, 15, 10, 30)


def test_extract_nvr_start_time_invalid():
    """
    Test extracting datetime from invalid NVR formats.
    """
    from app import KonfluxBuildHistory

    # NVR without datetime
    assert KonfluxBuildHistory.extract_nvr_start_time('simple-package-1.0-1.el9') is None

    # NVR with invalid datetime format
    assert KonfluxBuildHistory.extract_nvr_start_time('package-202413991030.el9') is None

    # Empty string
    assert KonfluxBuildHistory.extract_nvr_start_time('') is None

    # None
    assert KonfluxBuildHistory.extract_nvr_start_time(None) is None


@pytest.mark.asyncio
async def test_query_missing_date_range_and_nvr():
    """
    Test that query returns error when no date range or NVR datetime is provided.
    """
    from app import KonfluxBuildHistory

    with patch('artcommonlib.bigquery.BigQueryClient'):
        with patch('artcommonlib.redis.get_value', return_value=None):
            with patch('artcommonlib.redis.set_value'):
                app_instance = KonfluxBuildHistory()

                # Empty params should return error
                result = await app_instance.query({})
                assert 'error' in result
                assert 'date range' in result['error'].lower()
                assert result['builds'] == []


@pytest.mark.asyncio
async def test_query_container_suffix_removal():
    """
    Test that -container suffix is removed from name and warning is generated.
    """
    from app import KonfluxBuildHistory

    with patch('artcommonlib.bigquery.BigQueryClient'):
        with patch('artcommonlib.redis.get_value', return_value=None):
            with patch('artcommonlib.redis.set_value'):
                app_instance = KonfluxBuildHistory()

                # Mock the search_builds_by_fields to avoid actual DB calls
                with patch('app.KonfluxDb') as mock_db:
                    mock_instance = MagicMock()
                    mock_instance.bind = MagicMock()
                    mock_instance.search_builds_by_fields = MagicMock(return_value=async_generator_empty())
                    mock_db.return_value = mock_instance

                    params = {
                        'name': 'openshift-cli-container',
                        'dateRange': '2024-01-15',
                    }
                    result = await app_instance.query(params)

                    # Should have warning about container suffix removal
                    assert 'warnings' in result
                    assert any('-container' in w and 'removed' in w.lower() for w in result['warnings'])


@pytest.mark.asyncio
async def test_query_commitish_prefix_pattern():
    """
    Test that commitish uses starts-with pattern logic.
    """
    from app import KonfluxBuildHistory

    with patch('artcommonlib.bigquery.BigQueryClient'):
        with patch('artcommonlib.redis.get_value', return_value=None):
            with patch('artcommonlib.redis.set_value'):
                app_instance = KonfluxBuildHistory()

                captured_patterns = {}

                async def capture_patterns(**kwargs):
                    captured_patterns.update(kwargs.get('extra_patterns', {}))
                    return
                    yield  # Make this a generator

                with patch('app.KonfluxDb') as mock_db:
                    mock_instance = MagicMock()
                    mock_instance.bind = MagicMock()
                    mock_instance.search_builds_by_fields = MagicMock(side_effect=capture_patterns)
                    mock_db.return_value = mock_instance

                    params = {
                        'commitish': 'abc123',
                        'dateRange': '2024-01-15',
                    }
                    await app_instance.query(params)

                    # Commitish should have ^ prefix for starts-with matching
                    assert 'commitish' in captured_patterns
                    assert captured_patterns['commitish'] == '^abc123'


@pytest.mark.asyncio
async def test_query_date_range_single_date():
    """
    Test that single date is converted to one-day range.
    """
    from app import KonfluxBuildHistory

    with patch('artcommonlib.bigquery.BigQueryClient'):
        with patch('artcommonlib.redis.get_value', return_value=None):
            with patch('artcommonlib.redis.set_value'):
                app_instance = KonfluxBuildHistory()

                captured_dates = {}

                async def capture_dates(**kwargs):
                    captured_dates['start'] = kwargs.get('start_search')
                    captured_dates['end'] = kwargs.get('end_search')
                    return
                    yield  # Make this a generator

                with patch('app.KonfluxDb') as mock_db:
                    mock_instance = MagicMock()
                    mock_instance.bind = MagicMock()
                    mock_instance.search_builds_by_fields = MagicMock(side_effect=capture_dates)
                    mock_db.return_value = mock_instance

                    params = {'dateRange': '2024-01-15'}
                    await app_instance.query(params)

                    # Should set start to beginning of day and end to end of day
                    assert captured_dates['start'] == datetime(2024, 1, 15, 0, 0, 0, tzinfo=timezone.utc)
                    assert captured_dates['end'] == datetime(2024, 1, 15, 23, 59, 59, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_query_date_range_full_range():
    """
    Test that date range with start and end is parsed correctly.
    """
    from app import KonfluxBuildHistory

    with patch('artcommonlib.bigquery.BigQueryClient'):
        with patch('artcommonlib.redis.get_value', return_value=None):
            with patch('artcommonlib.redis.set_value'):
                app_instance = KonfluxBuildHistory()

                captured_dates = {}

                async def capture_dates(**kwargs):
                    captured_dates['start'] = kwargs.get('start_search')
                    captured_dates['end'] = kwargs.get('end_search')
                    return
                    yield  # Make this a generator

                with patch('app.KonfluxDb') as mock_db:
                    mock_instance = MagicMock()
                    mock_instance.bind = MagicMock()
                    mock_instance.search_builds_by_fields = MagicMock(side_effect=capture_dates)
                    mock_db.return_value = mock_instance

                    params = {'dateRange': '2024-01-10 to 2024-01-20'}
                    await app_instance.query(params)

                    # Should set proper range
                    assert captured_dates['start'] == datetime(2024, 1, 10, 0, 0, 0, tzinfo=timezone.utc)
                    assert captured_dates['end'] == datetime(2024, 1, 20, 23, 59, 59, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_query_nvr_datetime_extraction():
    """
    Test that NVR with embedded datetime sets automatic date range.
    """
    from app import KonfluxBuildHistory

    with patch('artcommonlib.bigquery.BigQueryClient'):
        with patch('artcommonlib.redis.get_value', return_value=None):
            with patch('artcommonlib.redis.set_value'):
                app_instance = KonfluxBuildHistory()

                captured_dates = {}

                async def capture_dates(**kwargs):
                    captured_dates['start'] = kwargs.get('start_search')
                    captured_dates['end'] = kwargs.get('end_search')
                    return
                    yield  # Make this a generator

                with patch('app.KonfluxDb') as mock_db:
                    mock_instance = MagicMock()
                    mock_instance.bind = MagicMock()
                    mock_instance.search_builds_by_fields = MagicMock(side_effect=capture_dates)
                    mock_db.return_value = mock_instance

                    params = {'nvr': 'openshift-cli-4.15.0-202401151030.p0.g12a3b4c.assembly.stream.el9'}
                    await app_instance.query(params)

                    # Should set +/- 2 days from NVR datetime
                    datetime(2024, 1, 15, 10, 30, tzinfo=timezone.utc)
                    assert captured_dates['start'] == datetime(2024, 1, 13, 10, 30, tzinfo=timezone.utc)
                    assert captured_dates['end'] == datetime(2024, 1, 17, 10, 30, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_query_nvr_datetime_conflict_warning():
    """
    Test that conflicting NVR datetime and date range generates warning.
    """
    from app import KonfluxBuildHistory

    with patch('artcommonlib.bigquery.BigQueryClient'):
        with patch('artcommonlib.redis.get_value', return_value=None):
            with patch('artcommonlib.redis.set_value'):
                app_instance = KonfluxBuildHistory()

                with patch('app.KonfluxDb') as mock_db:
                    mock_instance = MagicMock()
                    mock_instance.bind = MagicMock()
                    mock_instance.search_builds_by_fields = MagicMock(return_value=async_generator_empty())
                    mock_db.return_value = mock_instance

                    # NVR has datetime from Jan 15, but date range is in Feb
                    params = {
                        'nvr': 'openshift-cli-4.15.0-202401151030.p0.g12a3b4c.assembly.stream.el9',
                        'dateRange': '2024-02-01 to 2024-02-28',
                    }
                    result = await app_instance.query(params)

                    # Should have warning about datetime mismatch
                    assert 'warnings' in result
                    assert any('outside' in w.lower() and 'date range' in w.lower() for w in result['warnings'])


@pytest.mark.asyncio
async def test_query_where_clauses():
    """
    Test that query parameters are properly converted to where clauses.
    """
    from app import KonfluxBuildHistory

    with patch('artcommonlib.bigquery.BigQueryClient'):
        with patch('artcommonlib.redis.get_value', return_value=None):
            with patch('artcommonlib.redis.set_value'):
                app_instance = KonfluxBuildHistory()

                captured_where = {}

                async def capture_where(**kwargs):
                    captured_where.update(kwargs.get('where', {}))
                    return
                    yield  # Make this a generator

                with patch('app.KonfluxDb') as mock_db:
                    mock_instance = MagicMock()
                    mock_instance.bind = MagicMock()
                    mock_instance.search_builds_by_fields = MagicMock(side_effect=capture_where)
                    mock_db.return_value = mock_instance

                    params = {
                        'group': 'openshift-4.15',
                        'assembly': 'stream',
                        'engine': 'konflux',
                        'hermetic': 'true',  # Note: hermetic is client-side filtered, not in WHERE clause
                        'record_id': 'abc123',
                        'dateRange': '2024-01-15',
                    }
                    outcomes = ['success', 'failure']
                    await app_instance.query(params, outcomes=outcomes)

                    # Verify where clauses (hermetic is NOT in where clauses - it's client-side filtered)
                    assert captured_where['group'] == 'openshift-4.15'
                    assert captured_where['assembly'] == 'stream'
                    assert captured_where['engine'] == 'konflux'
                    assert 'hermetic' not in captured_where  # hermetic is not a database column
                    assert captured_where['record_id'] == 'abc123'
                    assert captured_where['outcome'] == ['success', 'failure']


@pytest.mark.asyncio
async def test_query_extra_patterns():
    """
    Test that search patterns are properly configured for pattern matching fields.
    """
    from app import KonfluxBuildHistory

    with patch('artcommonlib.bigquery.BigQueryClient'):
        with patch('artcommonlib.redis.get_value', return_value=None):
            with patch('artcommonlib.redis.set_value'):
                app_instance = KonfluxBuildHistory()

                captured_patterns = {}

                async def capture_patterns(**kwargs):
                    captured_patterns.update(kwargs.get('extra_patterns', {}))
                    return
                    yield  # Make this a generator

                with patch('app.KonfluxDb') as mock_db:
                    mock_instance = MagicMock()
                    mock_instance.bind = MagicMock()
                    mock_instance.search_builds_by_fields = MagicMock(side_effect=capture_patterns)
                    mock_db.return_value = mock_instance

                    params = {
                        'name': 'openshift-cli',
                        'source_repo': 'openshift/oc',
                        'commitish': 'abc123',
                        'nvr': 'openshift-cli-4.15.0',
                        'dateRange': '2024-01-15',
                    }
                    await app_instance.query(params)

                    # Verify extra patterns
                    assert captured_patterns['name'] == 'openshift-cli'
                    assert captured_patterns['source_repo'] == 'openshift/oc'
                    assert captured_patterns['commitish'] == '^abc123'
                    assert captured_patterns['nvr'] == 'openshift-cli-4.15.0'


@pytest.mark.asyncio
async def test_query_group_exact_match():
    """
    Test that group without wildcards uses exact matching.
    """
    from app import KonfluxBuildHistory

    with patch('artcommonlib.bigquery.BigQueryClient'):
        with patch('artcommonlib.redis.get_value', return_value=None):
            with patch('artcommonlib.redis.set_value'):
                app_instance = KonfluxBuildHistory()

                captured_where = {}
                captured_patterns = {}

                async def capture_params(**kwargs):
                    captured_where.update(kwargs.get('where', {}))
                    captured_patterns.update(kwargs.get('extra_patterns', {}))
                    return
                    yield  # Make this a generator

                with patch('app.KonfluxDb') as mock_db:
                    mock_instance = MagicMock()
                    mock_instance.bind = MagicMock()
                    mock_instance.search_builds_by_fields = MagicMock(side_effect=capture_params)
                    mock_db.return_value = mock_instance

                    params = {
                        'group': 'openshift-4.15',
                        'dateRange': '2024-01-15',
                    }
                    await app_instance.query(params)

                    # Exact group should be in where clauses, not extra_patterns
                    assert captured_where['group'] == 'openshift-4.15'
                    assert 'group' not in captured_patterns


@pytest.mark.asyncio
async def test_query_group_wildcard_suffix():
    """
    Test that group with wildcard suffix (e.g., openshift-*) uses pattern matching.
    """
    from app import KonfluxBuildHistory

    with patch('artcommonlib.bigquery.BigQueryClient'):
        with patch('artcommonlib.redis.get_value', return_value=None):
            with patch('artcommonlib.redis.set_value'):
                app_instance = KonfluxBuildHistory()

                captured_where = {}
                captured_patterns = {}

                async def capture_params(**kwargs):
                    captured_where.update(kwargs.get('where', {}))
                    captured_patterns.update(kwargs.get('extra_patterns', {}))
                    return
                    yield  # Make this a generator

                with patch('app.KonfluxDb') as mock_db:
                    mock_instance = MagicMock()
                    mock_instance.bind = MagicMock()
                    mock_instance.search_builds_by_fields = MagicMock(side_effect=capture_params)
                    mock_db.return_value = mock_instance

                    params = {
                        'group': 'openshift-*',
                        'dateRange': '2024-01-15',
                    }
                    await app_instance.query(params)

                    # Wildcard group should be in extra_patterns as regex, not in where
                    assert 'group' not in captured_where
                    assert captured_patterns['group'] == r'^openshift\-.*$'


@pytest.mark.asyncio
async def test_query_group_wildcard_version():
    """
    Test that group with wildcard in version (e.g., openshift-4.*) uses pattern matching.
    """
    from app import KonfluxBuildHistory

    with patch('artcommonlib.bigquery.BigQueryClient'):
        with patch('artcommonlib.redis.get_value', return_value=None):
            with patch('artcommonlib.redis.set_value'):
                app_instance = KonfluxBuildHistory()

                captured_where = {}
                captured_patterns = {}

                async def capture_params(**kwargs):
                    captured_where.update(kwargs.get('where', {}))
                    captured_patterns.update(kwargs.get('extra_patterns', {}))
                    return
                    yield  # Make this a generator

                with patch('app.KonfluxDb') as mock_db:
                    mock_instance = MagicMock()
                    mock_instance.bind = MagicMock()
                    mock_instance.search_builds_by_fields = MagicMock(side_effect=capture_params)
                    mock_db.return_value = mock_instance

                    params = {
                        'group': 'openshift-4.*',
                        'dateRange': '2024-01-15',
                    }
                    await app_instance.query(params)

                    # Wildcard version should be regex pattern
                    assert 'group' not in captured_where
                    assert captured_patterns['group'] == r'^openshift\-4\..*$'


@pytest.mark.asyncio
async def test_query_group_wildcard_special_chars():
    """
    Test that group wildcards with special regex chars are properly escaped.
    """
    from app import KonfluxBuildHistory

    with patch('artcommonlib.bigquery.BigQueryClient'):
        with patch('artcommonlib.redis.get_value', return_value=None):
            with patch('artcommonlib.redis.set_value'):
                app_instance = KonfluxBuildHistory()

                captured_patterns = {}

                async def capture_params(**kwargs):
                    captured_patterns.update(kwargs.get('extra_patterns', {}))
                    return
                    yield  # Make this a generator

                with patch('app.KonfluxDb') as mock_db:
                    mock_instance = MagicMock()
                    mock_instance.bind = MagicMock()
                    mock_instance.search_builds_by_fields = MagicMock(side_effect=capture_params)
                    mock_db.return_value = mock_instance

                    # Test with group containing dots and dashes (common regex special chars)
                    params = {
                        'group': 'test-group-*',
                        'dateRange': '2024-01-15',
                    }
                    await app_instance.query(params)

                    # Special chars should be escaped, * should become .*
                    assert captured_patterns['group'] == r'^test\-group\-.*$'
