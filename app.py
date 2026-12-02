#!/usr/bin/env python3

"""
ART Build Failures Dashboard.

A Flask web application that displays Konflux build failures and PLR cancellations from Redis.
Supports filtering by group, event type, and component name, with both
tabular and bubble chart visualizations.

Run in dev mode (mock data, no Redis required):
    ART_DASH_DEV=1 python app.py

Run with production Redis (requires VPN and REDIS_SERVER_PASSWORD):
    REDIS_SERVER_PASSWORD=xxx python app.py
"""

import asyncio
import logging
import os
import re
from typing import Optional

from artcommonlib import redis
from artcommonlib.jira_config import DEFAULT_JIRA_EMAIL
from flask import Flask, jsonify, render_template
from pyartcd.jira_client import JIRAClient

from mock_data import generate_mock_failures, get_mock_build_variants, get_mock_failure_types, get_mock_groups

DEV_MODE = os.environ.get('ART_DASH_DEV', '').lower() in ('1', 'true', 'yes')
REDIS_AVAILABLE = bool(os.environ.get('REDIS_SERVER_PASSWORD'))
JIRA_AVAILABLE = bool(os.environ.get('JIRA_TOKEN'))

# Counter types stored in Redis (ec-failure refers to ITS - Image Test Suite).
# PLR cancellations retain the existing :failure suffix used by counter writers.
CANCELLATION_TYPE = 'plr-cancellation'
COUNTER_TYPES = [
    'build-failure',
    'post-build-failure',
    'ec-failure',
    'release-failure',
    'rebase-failure',
    CANCELLATION_TYPE,
]
COUNTER_KEY_PATTERN = 'count:*:*:*:*:failure'

logger = logging.getLogger(__name__)

# Global Jira client (initialized lazily)
_jira_client: Optional[JIRAClient] = None


def _create_app() -> Flask:
    """
    Create and configure the Flask application with all routes.

    Return Value(s):
        Flask: Configured Flask application instance.
    """
    app = Flask(__name__)
    _init_logger()
    _add_routes(app)
    return app


def _init_logger():
    """
    Configure the module logger with a timestamped formatter.
    """
    formatter = logging.Formatter('%(asctime)s %(name)s:%(levelname)s %(message)s')
    handler = logging.StreamHandler()
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    logger.propagate = False
    logger.level = logging.INFO

    if DEV_MODE:
        logger.warning('Dev mode enabled (ART_DASH_DEV=1)')
    if not REDIS_AVAILABLE:
        logger.warning('REDIS_SERVER_PASSWORD not set — using mock data')
    if not JIRA_AVAILABLE:
        logger.warning('JIRA_TOKEN not set — Jira links will not be available')


def _get_jira_client() -> Optional[JIRAClient]:
    """
    Get or create the global Jira client instance.

    Return Value(s):
        Optional[JIRAClient]: Jira client if credentials are available, None otherwise.
    """
    global _jira_client
    if not JIRA_AVAILABLE:
        return None
    if _jira_client is None:
        jira_url = os.environ.get('JIRA_BASE_URL', 'https://redhat.atlassian.net')
        jira_email = os.environ.get('JIRA_EMAIL', DEFAULT_JIRA_EMAIL)
        jira_token = os.environ['JIRA_TOKEN']
        try:
            _jira_client = JIRAClient.from_url(jira_url, basic_auth=(jira_email, jira_token))
            logger.info('Jira client initialized successfully')
        except Exception as e:
            logger.warning('Failed to initialize Jira client: %s', e)
            return None
    return _jira_client


async def _fetch_jira_tickets_for_failures(failures: list[dict]) -> dict[tuple[str, str], str]:
    """
    Fetch Jira tickets for build failures from Jira API.
    Queries for open tickets with labels art:image-build-failure, art:image-post-build-failure,
    art:image-ec-failure (ITS), art:image-release-failure to match them with failures.

    Arg(s):
        failures (list[dict]): List of failure records from Redis.
    Return Value(s):
        dict: {(image_name, group): jira_ticket_key}
    """
    jira_client = _get_jira_client()
    if not jira_client:
        return {}

    # Map failure types to Jira labels
    # Note: ec-failure refers to ITS (Image Test Suite) failures, kept as ec-failure in DB for compatibility
    label_map = {
        'build-failure': 'art:image-build-failure',
        'post-build-failure': 'art:image-post-build-failure',
        'ec-failure': 'art:image-ec-failure',  # ITS failures
        'release-failure': 'art:image-release-failure',
        'rebase-failure': 'art:image-rebase-failure',
    }

    jira_tickets = {}

    try:
        # Query all open tickets for all failure types in parallel
        labels = list(label_map.values())
        labels_str = ','.join([f'"{label}"' for label in labels])
        jql = f'project = ART AND labels in ({labels_str}) AND statusCategory != Done'
        logger.info('Querying Jira with JQL: %s', jql)

        open_tickets = jira_client.search_issues(jql, maxResults=False)
        logger.info('Found %d open Jira tickets', len(open_tickets))

        # Index tickets by (image_name, group)
        for ticket in open_tickets:
            image_name = None
            group = None
            for label in ticket.fields.labels:
                if label.startswith('art:package:'):
                    image_name = label[len('art:package:') :]
                elif label.startswith('art:group:'):
                    group = label[len('art:group:') :]
            if image_name and group:
                jira_tickets[(image_name, group)] = ticket.key

        logger.info('Indexed %d Jira tickets by (image_name, group)', len(jira_tickets))

    except Exception as e:
        logger.warning('Failed to fetch Jira tickets: %s', e)

    return jira_tickets


def _add_routes(app: Flask):
    """
    Register all route handlers on the Flask app.

    Arg(s):
        app (Flask): The Flask application instance.
    """

    @app.route('/')
    def index():
        return render_template('failures.html')

    @app.route('/api/failures', methods=['GET'])
    async def api_failures():
        if not REDIS_AVAILABLE:
            failures = generate_mock_failures()
        else:
            # Fetch failures and Jira tickets in parallel
            failures, jira_tickets = await asyncio.gather(_fetch_all_failures(), _fetch_jira_tickets_for_failures([]))

            # Add jira_ticket field to each failure
            for failure in failures:
                key = (failure['name'], failure['group'])
                failure['jira_ticket'] = (
                    '' if failure['failure_type'] == CANCELLATION_TYPE else jira_tickets.get(key, '')
                )

        failures.sort(key=lambda f: f['failure_count'], reverse=True)
        return jsonify(failures)

    @app.route('/api/groups', methods=['GET'])
    async def api_groups():
        if not REDIS_AVAILABLE:
            return jsonify(get_mock_groups())

        groups = await _discover_failure_groups()
        return jsonify(groups)

    @app.route('/api/failure-types', methods=['GET'])
    async def api_failure_types():
        if not REDIS_AVAILABLE:
            return jsonify(get_mock_failure_types())
        return jsonify(COUNTER_TYPES)

    @app.route('/api/build-variants', methods=['GET'])
    async def api_build_variants():
        if not REDIS_AVAILABLE:
            return jsonify(get_mock_build_variants())

        variants = await _discover_build_variants()
        return jsonify(variants)


async def _fetch_all_failures() -> list[dict]:
    """
    Fetch all failure and cancellation data from Redis.
    Scans counter keys once, then uses batched MGET for their values and metadata.

    Return Value(s):
        list[dict]: Flat list of failure records with keys:
            name, group, failure_type, failure_count, jenkins_url, pipeline_url
    """
    try:
        counter_keys = await _get_counter_keys()
    except Exception as e:
        logger.warning('Failed to fetch counter keys: %s', e)
        return []

    if not counter_keys:
        return []

    jenkins_url_keys = [k.rsplit(':', 1)[0] + ':jenkins_url' for k in counter_keys]
    pipeline_url_keys = [k.rsplit(':', 1)[0] + ':pipeline_url' for k in counter_keys]
    build_variant_keys = [k.rsplit(':', 1)[0] + ':build_variant' for k in counter_keys]

    try:
        counts, jenkins_urls, pipeline_urls, build_variants = await asyncio.gather(
            redis.get_multiple_values(counter_keys),
            redis.get_multiple_values(jenkins_url_keys),
            redis.get_multiple_values(pipeline_url_keys),
            redis.get_multiple_values(build_variant_keys),
        )
    except Exception as e:
        logger.warning('Failed to batch fetch counter values: %s', e)
        return []

    failures = []
    for i, counter_key in enumerate(counter_keys):
        parts = counter_key.split(':')
        entity_name = parts[-2]
        group = parts[-3]
        count_val = counts[i] if counts[i] else '0'

        failures.append(
            {
                'name': entity_name,
                'group': group,
                'build_variant': build_variants[i] or '',
                'failure_type': parts[1],
                'failure_count': int(count_val),
                'jenkins_url': jenkins_urls[i] or '',
                'pipeline_url': pipeline_urls[i] or '',
            }
        )

    return failures


async def _discover_failure_groups() -> list[str]:
    """
    Discover distinct groups by scanning Redis failure key patterns.

    Return Value(s):
        list[str]: Sorted list of group names (openshift versions descending, then alphabetical).
    """
    groups = set()
    try:
        keys = await _get_counter_keys()
        for key in keys:
            parts = key.split(':')
            if len(parts) >= 5:
                groups.add(parts[-3])
    except Exception as e:
        logger.warning('Failed to discover failure groups: %s', e)

    def _sort_key(group: str):
        match = re.match(r'openshift-(\d+)\.(\d+)$', group)
        if match:
            major, minor = map(int, match.groups())
            return (0, -major, -minor)
        return (1, group.lower())

    return sorted(groups, key=_sort_key)


async def _discover_build_variants() -> list[str]:
    """
    Discover distinct build variants by scanning Redis failure key patterns.

    Return Value(s):
        list[str]: Sorted list of unique build variant values.
    """
    variants = set()
    try:
        keys = await _get_counter_keys()
        if keys:
            build_variant_keys = [key.rsplit(':', 1)[0] + ':build_variant' for key in keys]
            build_variant_values = await redis.get_multiple_values(build_variant_keys)
            variants.update(variant for variant in build_variant_values if variant)
    except Exception as e:
        logger.warning('Failed to discover build variants: %s', e)

    return sorted(variants)


async def _get_counter_keys() -> list[str]:
    """Find supported failure and PLR cancellation counters in one lookup."""
    keys = await redis.get_keys(COUNTER_KEY_PATTERN)
    return [
        key for key in keys if len(parts := key.split(':')) == 6 and parts[0] == 'count' and parts[1] in COUNTER_TYPES
    ]


app = _create_app()


if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=8080)
