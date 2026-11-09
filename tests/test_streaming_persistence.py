"""
Backend contract tests for the streaming persistence pipeline.

These tests cover the gap that motivated the persistence fix: streamed
tweets must end up in a permanent collection that can be looked up via
the same /tweets/<project>/collections endpoints used by polling, not
silently dropped after the SSE connection closes.

They also enforce that streaming bounds come from the server's stored
executed domain, not from the client payload.
"""
from __future__ import annotations

import json
from unittest.mock import patch, MagicMock

import pytest


def _make_connecting_streaming_client(*args, **kwargs):
    """Fake StreamingClient that reports a successful WebSocket handshake.

    Its start() fires the on_connected callback and is_connected is True, which
    mirrors the new honest /start contract (success == actually connected). The
    route's wait_for_connection therefore returns True without a real socket.
    """
    inst = MagicMock()
    inst.is_connected = True
    inst.is_running = True
    on_connected = kwargs.get('on_connected')

    def _start():
        inst.is_connected = True
        if on_connected:
            on_connected()

    inst.start.side_effect = _start
    return inst


def _seed_executed_domain(
    project_key: str = 'test-project-123',
    bounds: dict | None = None,
):
    """Seed an executed domain for the project so bounds resolution succeeds."""
    from backend_api.services.domain_service import DomainService

    b = bounds or {'west': -98.0, 'east': -97.0, 'south': 35.0, 'north': 36.0}
    polygon = [[
        [b['west'], b['south']],
        [b['east'], b['south']],
        [b['east'], b['north']],
        [b['west'], b['north']],
        [b['west'], b['south']],
    ]]
    DomainService.set_domain(project_key, {
        'geojson': {
            'type': 'FeatureCollection',
            'features': [
                {
                    'type': 'Feature',
                    'properties': {},
                    'geometry': {'type': 'Polygon', 'coordinates': polygon},
                }
            ],
        },
        'selected_layer_keys': [],
        'executed_at': '2026-04-01T00:00:00Z',
    })


def _streaming_tweet(tweet_id: str, lon: float = -97.5, lat: float = 35.5):
    """Build a tweet payload that survives apply_collection_filters."""
    return {
        'id': tweet_id,
        'text': f'streaming tweet {tweet_id}',
        'created_at': '2026-04-08T12:00:00Z',
        'author': {'username': 'streamer', 'verified': False},
        'public_metrics': {'like_count': 5, 'retweet_count': 0},
        'geo': {
            'coordinates': {'type': 'Point', 'coordinates': [lon, lat]},
            'coordinate_source': 'exact',
        },
        'location_class': 'exact',
    }


DOMAIN_BOUNDS = {
    'west': -98.0,
    'east': -97.0,
    'south': 35.0,
    'north': 36.0,
}


def _build_session(project_key: str):
    """
    Construct a _StreamingSession with the WebSocket client patched out so
    no real network or thread is involved. Returns the session instance.
    """
    from backend_api.routes.streaming import _StreamingSession

    storage_config = {
        'project_key': project_key,
        'mode': 'realtime',
        'collection_source': 'streaming',
        'hashtags': ['tornado'],
        'extra_terms': [],
        'min_likes': 0,
    }
    filter_config = {
        'domain_bounds': DOMAIN_BOUNDS,
        'blocked_users': [],
        'min_likes': 0,
        'verified_only': False,
        'media_required': False,
        'severe_weather_only': False,
        'severe_terms': [],
    }

    # Patch StreamingClient so the session never tries to open a real
    # WebSocket. The session's persistence logic doesn't depend on the
    # client at all — _handle_tweet is invoked directly in these tests.
    with patch('backend_api.routes.streaming.StreamingClient') as mock_client_cls:
        mock_client_cls.return_value.is_connected = False
        mock_client_cls.return_value.is_running = True
        session = _StreamingSession(
            project_key=project_key,
            query='#tornado',
            filter_config=filter_config,
            storage_config=storage_config,
            api_key='dummy-key',
        )
    return session


@pytest.mark.api
class TestStreamingPersistence:
    def test_session_initialization_creates_in_progress_collection(self, app, temp_project_dir):
        """A new session must register an in-progress collection on disk."""
        from backend_api.services.tweet_storage import TweetStorage

        session = _build_session('test-project-123')

        assert session.session_id.startswith('stream_')
        assert session._persistence_enabled is True
        in_progress_dir = TweetStorage._get_in_progress_dir(
            'test-project-123', session.session_id
        )
        assert in_progress_dir.exists()
        assert (in_progress_dir / 'raw.jsonl').exists()
        assert (in_progress_dir / 'metadata.json').exists()

        # Cleanup so the next test starts clean
        TweetStorage.cleanup_in_progress('test-project-123', session.session_id)

    def test_handle_tweet_persists_raw_and_filtered(self, app, temp_project_dir):
        """Each call to _handle_tweet must append to raw.jsonl and accumulate filtered."""
        from backend_api.services.tweet_storage import TweetStorage

        session = _build_session('test-project-123')

        try:
            for tid in ('s1', 's2', 's3'):
                session._handle_tweet(_streaming_tweet(tid))

            in_progress_dir = TweetStorage._get_in_progress_dir(
                'test-project-123', session.session_id
            )
            raw_lines = (in_progress_dir / 'raw.jsonl').read_text().strip().splitlines()
            assert len(raw_lines) == 3
            assert {json.loads(line)['id'] for line in raw_lines} == {'s1', 's2', 's3'}

            assert session.tweets_received == 3
            assert session.tweets_filtered == 3
            assert len(session._filtered_tweets) == 3
        finally:
            TweetStorage.cleanup_in_progress('test-project-123', session.session_id)

    def test_finalize_promotes_to_permanent_collection(self, app, temp_project_dir):
        """
        After finalize, the streamed tweets must be queryable through the same
        endpoints used by polling-based collections.
        """
        from backend_api.services.tweet_storage import TweetStorage

        session = _build_session('test-project-123')

        for tid in ('s1', 's2', 's3'):
            session._handle_tweet(_streaming_tweet(tid))

        session._finalize()

        # collection_id is set
        assert session.collection_id is not None
        assert session.collection_id.startswith('col_')

        # Permanent collection exists with both raw and filtered tweets
        collection_tweets = TweetStorage.get_collection_tweets(
            'test-project-123', session.collection_id, 'filtered'
        )
        assert len(collection_tweets) == 3
        assert {t['id'] for t in collection_tweets} == {'s1', 's2', 's3'}

        raw_tweets = TweetStorage.get_collection_tweets(
            'test-project-123', session.collection_id, 'raw'
        )
        assert len(raw_tweets) == 3

        # Collection is registered in the project index and active
        collections = TweetStorage.list_collections('test-project-123')
        assert any(c['id'] == session.collection_id for c in collections)
        assert TweetStorage.get_active_collection('test-project-123') == session.collection_id

        # Metadata records the streaming origin so it's distinguishable later
        metadata = TweetStorage.get_collection_metadata(
            'test-project-123', session.collection_id
        )
        assert metadata is not None
        assert metadata['config'].get('collection_source') == 'streaming'

        # In-progress directory is cleaned up
        in_progress_dir = TweetStorage._get_in_progress_dir(
            'test-project-123', session.session_id
        )
        assert not in_progress_dir.exists()

    def test_manifest_entry_carries_streaming_provenance_fields(self, app, temp_project_dir):
        """
        The new structured fields (source, mode, query_used, geoserver: null)
        must land on the manifest tweet_collections[] entry so the UI can
        render the right badge and Publish button without re-reading
        metadata.json from disk.
        """
        import json
        from backend_api.utils.project_config import get_project_dir

        session = _build_session('test-project-123')
        session._handle_tweet(_streaming_tweet('m1'))
        session._finalize()

        manifest_path = get_project_dir('test-project-123') / 'manifest.json'
        manifest = json.loads(manifest_path.read_text())
        entries = manifest.get('tweet_collections') or []
        entry = next(
            (e for e in entries if e.get('id') == session.collection_id),
            None,
        )
        assert entry is not None
        assert entry['source'] == 'streaming'
        assert entry['mode'] == 'realtime'
        # geoserver block is None until the user explicitly publishes —
        # streaming sessions never auto-publish.
        assert entry['geoserver'] is None
        # query_used was set on storage_config in _build_session via the
        # backend route; the helper sets it to '#tornado'.
        # The test session passes hashtags and the route would compile a
        # query, but in our direct-instantiation path query_used isn't
        # populated by the storage_config dict — that's expected.
        assert 'query_used' in entry  # field present (may be None)

    def test_record_geoserver_publication_updates_manifest_and_exports(
        self, app, temp_project_dir
    ):
        """
        After publishing a collection, the manifest entry's geoserver block
        must be populated AND a structured record must be appended to
        manifest.exports[]. This is the source of truth that the project
        Published/Local badge reads from.
        """
        import json
        from backend_api.services.tweet_storage import TweetStorage
        from backend_api.utils.project_config import get_project_dir

        session = _build_session('test-project-123')
        session._handle_tweet(_streaming_tweet('p1'))
        session._finalize()
        collection_id = session.collection_id
        assert collection_id is not None

        ok = TweetStorage.record_geoserver_publication(
            project_key='test-project-123',
            collection_id=collection_id,
            layer_name='test_project_123_col_xyz',
            layer_url='https://geoserver.example/wms?LAYERS=test_project_123_col_xyz',
        )
        assert ok is True

        manifest_path = get_project_dir('test-project-123') / 'manifest.json'
        manifest = json.loads(manifest_path.read_text())

        # Per-collection geoserver block is populated
        entries = manifest.get('tweet_collections') or []
        entry = next(
            (e for e in entries if e.get('id') == collection_id), None
        )
        assert entry is not None
        assert entry['geoserver'] is not None
        assert entry['geoserver']['published'] is True
        assert entry['geoserver']['layer_name'] == 'test_project_123_col_xyz'
        assert entry['geoserver']['layer_url'].startswith('https://')
        assert entry['geoserver']['published_at']

        # Audit trail in manifest.exports[]
        exports = manifest.get('exports') or []
        assert any(
            r.get('type') == 'tweets'
            and r.get('collection_id') == collection_id
            and r.get('layer_name') == 'test_project_123_col_xyz'
            for r in exports
        )

    def test_record_geoserver_publication_returns_false_for_unknown_collection(
        self, app, temp_project_dir
    ):
        """An unknown collection_id must return False, not raise."""
        from backend_api.services.tweet_storage import TweetStorage

        ok = TweetStorage.record_geoserver_publication(
            project_key='test-project-123',
            collection_id='col_20260101T000000_abcdef',
            layer_name='ghost_layer',
            layer_url='https://example/wms',
        )
        assert ok is False

    def test_republish_appends_to_exports_and_overwrites_geoserver_block(
        self, app, temp_project_dir
    ):
        """
        Republishing the same collection must overwrite the per-entry
        geoserver block (refreshed published_at + layer_url) AND append
        a new entry to exports[] (audit trail keeps every publish event).
        """
        import json
        from backend_api.services.tweet_storage import TweetStorage
        from backend_api.utils.project_config import get_project_dir

        session = _build_session('test-project-123')
        session._handle_tweet(_streaming_tweet('rp1'))
        session._finalize()
        collection_id = session.collection_id

        TweetStorage.record_geoserver_publication(
            project_key='test-project-123',
            collection_id=collection_id,
            layer_name='layer_v1',
            layer_url='https://example/v1',
        )
        TweetStorage.record_geoserver_publication(
            project_key='test-project-123',
            collection_id=collection_id,
            layer_name='layer_v2',
            layer_url='https://example/v2',
        )

        manifest_path = get_project_dir('test-project-123') / 'manifest.json'
        manifest = json.loads(manifest_path.read_text())

        entry = next(
            (e for e in manifest['tweet_collections'] if e['id'] == collection_id),
            None,
        )
        assert entry['geoserver']['layer_name'] == 'layer_v2'
        assert entry['geoserver']['layer_url'] == 'https://example/v2'

        exports = manifest['exports']
        publish_records = [
            r for r in exports
            if r.get('collection_id') == collection_id and r.get('type') == 'tweets'
        ]
        assert len(publish_records) == 2
        assert publish_records[0]['layer_name'] == 'layer_v1'
        assert publish_records[1]['layer_name'] == 'layer_v2'

    def test_finalize_is_idempotent(self, app, temp_project_dir):
        """
        _finalize must be safe to call from both stop() (request thread) and
        on_terminated (connection thread) without creating duplicate collections.
        """
        from backend_api.services.tweet_storage import TweetStorage

        session = _build_session('test-project-123')
        session._handle_tweet(_streaming_tweet('idem-1'))

        session._finalize()
        first_collection_id = session.collection_id
        first_count = len(TweetStorage.list_collections('test-project-123'))

        # Calling again must be a no-op
        session._finalize()
        assert session.collection_id == first_collection_id
        assert len(TweetStorage.list_collections('test-project-123')) == first_count

    def test_empty_session_does_not_create_collection(self, app, temp_project_dir):
        """
        A streaming session that received zero tweets should not pollute
        the project's collection list with an empty record.
        """
        from backend_api.services.tweet_storage import TweetStorage

        before = len(TweetStorage.list_collections('test-project-123'))

        session = _build_session('test-project-123')
        session._finalize()

        assert session.collection_id is None
        assert len(TweetStorage.list_collections('test-project-123')) == before

        in_progress_dir = TweetStorage._get_in_progress_dir(
            'test-project-123', session.session_id
        )
        assert not in_progress_dir.exists()

    def test_status_exposes_collection_id_after_finalize(self, app, temp_project_dir):
        """
        The status() payload must include collection_id once the session
        finalizes, so the SSE end-of-stream event and the /stop response
        can both surface it to the frontend.
        """
        session = _build_session('test-project-123')
        session._handle_tweet(_streaming_tweet('status-1'))

        # Before finalize, collection_id is None
        status_before = session.status()
        assert status_before['collection_id'] is None
        assert status_before['session_id'] == session.session_id
        assert status_before['persistence_enabled'] is True

        session._finalize()

        status_after = session.status()
        assert status_after['collection_id'] == session.collection_id
        assert status_after['collection_id'] is not None

    def test_streamed_collection_loadable_through_tweets_endpoint(
        self, client, temp_project_dir
    ):
        """
        End-to-end past-tweet lookup: after a streaming session finalizes,
        the collection must be reachable through GET /tweets/<project> just
        like polling-based collections — proving the persistence loop is closed.
        """
        from backend_api.services.tweet_storage import TweetStorage

        session = _build_session('test-project-123')
        for tid in ('e1', 'e2'):
            session._handle_tweet(_streaming_tweet(tid))
        session._finalize()
        collection_id = session.collection_id
        assert collection_id is not None

        # List collections via the same route the UI uses
        list_resp = client.get('/api/tweets/test-project-123/collections')
        assert list_resp.status_code == 200
        list_data = list_resp.get_json()
        assert list_data['success'] is True
        assert any(c['id'] == collection_id for c in list_data['collections'])
        assert list_data['active_collection_id'] == collection_id

        # Load the persisted tweets
        tweets_resp = client.get(
            f'/api/tweets/test-project-123?collection_id={collection_id}&all=true'
        )
        assert tweets_resp.status_code == 200
        tweets_data = tweets_resp.get_json()
        assert tweets_data['success'] is True
        assert tweets_data['count'] == 2
        assert {t['id'] for t in tweets_data['tweets']} == {'e1', 'e2'}

        # Cleanup so the next test starts clean
        TweetStorage.cleanup_in_progress('test-project-123', session.session_id)


@pytest.mark.api
class TestStreamingDomainBoundsEnforcement:
    """
    Streaming bounds must come from the project's stored executed domain,
    not from the client payload. The polling path is
    already protected via _validate_collection_config(); this class enforces
    parity for the streaming start endpoint.
    """

    DOMAIN_BOUNDS = {'west': -98.0, 'east': -97.0, 'south': 35.0, 'north': 36.0}

    @pytest.fixture(autouse=True)
    def _api_key_and_no_real_websocket(self, monkeypatch):
        """
        Provide an API key the route accepts and stub StreamingClient with a
        fake that reports a successful handshake (start() fires on_connected),
        so /start's connection wait succeeds without opening a real socket.
        """
        monkeypatch.setenv('TWITTERAPIIO_KEY', 'test-key')
        with patch(
            'backend_api.routes.streaming.StreamingClient',
            side_effect=_make_connecting_streaming_client,
        ):
            yield
        # Reset the in-memory streaming session registry between tests so
        # state from one test never leaks into the next.
        from backend_api.routes.streaming import _sessions
        _sessions.clear()

    def _post_start(self, client, project_key, **config_overrides):
        config = {
            'mode': 'realtime',
            'hashtags': ['tornado'],
            'extra_terms': [],
            'min_likes': 0,
            'verified_only': False,
            'media_required': False,
            'severe_weather_only': False,
            'blocked_users': [],
            **config_overrides,
        }
        return client.post(
            f'/api/streaming/{project_key}/start',
            json={'config': config},
        )

    def test_start_reports_failure_when_websocket_never_connects(self, client, temp_project_dir):
        """If the WebSocket can't connect, /start reports failure (503) instead
        of falsely reporting success. This honest result is what lets the
        frontend fall back to near-real-time polling."""
        from backend_api.routes.streaming import _get_session

        _seed_executed_domain('test-project-123', bounds=self.DOMAIN_BOUNDS)

        def _failing_client(*args, **kwargs):
            inst = MagicMock()
            inst.is_connected = False
            inst.is_running = True
            on_error = kwargs.get('on_error')

            def _start():
                if on_error:
                    on_error(RuntimeError('Handshake status 403 Forbidden'))

            inst.start.side_effect = _start
            return inst

        with patch(
            'backend_api.routes.streaming.StreamingClient',
            side_effect=_failing_client,
        ):
            resp = self._post_start(client, 'test-project-123', domain_bounds=self.DOMAIN_BOUNDS)

        assert resp.status_code == 503, resp.get_json()
        body = resp.get_json()
        assert body['success'] is False
        assert body.get('streaming_available') is False
        # No lingering session must remain for the failed start.
        assert _get_session('test-project-123') is None

    def test_start_rejects_when_no_executed_domain(self, client, temp_project_dir):
        """No executed domain → 400 with an actionable error, no session created."""
        from backend_api.routes.streaming import _get_session

        # temp_project_dir creates the project but does NOT seed a domain.
        resp = self._post_start(
            client,
            'test-project-123',
            domain_bounds=self.DOMAIN_BOUNDS,  # client tries to supply bounds
        )

        assert resp.status_code == 400
        body = resp.get_json()
        assert body['success'] is False
        assert 'executed domain' in body['error'].lower()

        # No session must have been registered
        assert _get_session('test-project-123') is None

    def test_start_ignores_client_bounds_and_uses_server_resolved(
        self, client, temp_project_dir
    ):
        """
        Client sends bounds that would match a different geography. The
        server must overwrite them with the bounds derived from the
        project's executed domain.
        """
        from backend_api.routes.streaming import _get_session

        _seed_executed_domain('test-project-123', bounds=self.DOMAIN_BOUNDS)

        # Client sends a different (much wider) bounds payload.
        evil_bounds = {
            'west': -180.0, 'east': 180.0, 'south': -90.0, 'north': 90.0
        }
        resp = self._post_start(
            client,
            'test-project-123',
            domain_bounds=evil_bounds,
        )

        assert resp.status_code == 200, resp.get_json()
        body = resp.get_json()
        assert body['success'] is True

        session = _get_session('test-project-123')
        assert session is not None
        # Filter pipeline must use the server-resolved bounds, NOT the
        # client's wide-open ones.
        assert session.filter_config['domain_bounds'] == self.DOMAIN_BOUNDS
        # Storage metadata must also reflect the server-resolved bounds so
        # the saved collection's metadata.json is accurate.
        assert session.storage_config['domain_bounds'] == self.DOMAIN_BOUNDS

    def test_start_resolves_bounds_when_client_omits_them(
        self, client, temp_project_dir
    ):
        """
        Client omits domain_bounds entirely (the new desired UX). Server
        still resolves bounds from the executed domain — no silent empty
        stream like the old client-supplied path would produce.
        """
        from backend_api.routes.streaming import _get_session

        _seed_executed_domain('test-project-123', bounds=self.DOMAIN_BOUNDS)

        resp = self._post_start(client, 'test-project-123')  # no domain_bounds

        assert resp.status_code == 200, resp.get_json()
        session = _get_session('test-project-123')
        assert session is not None
        assert session.filter_config['domain_bounds'] == self.DOMAIN_BOUNDS

    def test_api_key_allows_only_one_active_project_stream(
        self, client, temp_project_dir
    ):
        """twitterapi.io permits one WebSocket per API key across the account,
        so a second project must be rejected before it registers another rule.
        """
        import json

        _seed_executed_domain('test-project-123', bounds=self.DOMAIN_BOUNDS)
        first = self._post_start(client, 'test-project-123')
        assert first.status_code == 200

        other_key = 'test-project-456'
        other_dir = temp_project_dir.parent / other_key
        other_dir.mkdir(parents=True)
        (other_dir / 'manifest.json').write_text(
            json.dumps({'key': other_key, 'name': 'Other project'}),
            encoding='utf-8',
        )
        _seed_executed_domain(other_key, bounds=self.DOMAIN_BOUNDS)

        second = self._post_start(client, other_key)
        assert second.status_code == 409
        body = second.get_json()
        assert body['success'] is False
        assert body['active_project_key'] == 'test-project-123'
        assert 'one websocket at a time' in body['error'].lower()

    def test_resolved_bounds_actually_filter_out_of_range_tweets(
        self, client, temp_project_dir
    ):
        """
        Sanity check: the resolved bounds must reach apply_collection_filters
        and actually exclude tweets outside the executed domain. This is the
        property that fails-closed if bounds resolution is broken.
        """
        from backend_api.routes.streaming import _get_session
        from backend_api.services.tweet_storage import TweetStorage

        _seed_executed_domain('test-project-123', bounds=self.DOMAIN_BOUNDS)
        resp = self._post_start(client, 'test-project-123')
        assert resp.status_code == 200

        session = _get_session('test-project-123')
        assert session is not None

        try:
            # Inside bounds — should pass
            session._handle_tweet(_streaming_tweet('inside', lon=-97.5, lat=35.5))
            # Outside bounds (longitude > east) — should be filtered out
            session._handle_tweet(_streaming_tweet('outside', lon=-50.0, lat=35.5))

            assert session.tweets_received == 2
            assert session.tweets_filtered == 1
            filtered_ids = {t['id'] for t in session._filtered_tweets}
            assert filtered_ids == {'inside'}
        finally:
            TweetStorage.cleanup_in_progress('test-project-123', session.session_id)


@pytest.mark.api
class TestStreamingWatchdog:
    """
    The watchdog reaps streaming sessions that lose all SSE subscribers
    or exceed their max wall-clock lifetime. Without this, an SSE client
    that dies (closed laptop, killed browser, dropped network) leaves
    the WebSocket session consuming twitterapi.io quota until the
    process restarts.

    These tests drive the watchdog manually via reap_once() instead of
    waiting for its background interval, so they're fast and deterministic.
    They also reset the _sessions registry between tests so reap state
    from one test never leaks into another.
    """

    @pytest.fixture(autouse=True)
    def _isolate_sessions(self):
        """Clear session registry before and after each test."""
        from backend_api.routes.streaming import _sessions
        _sessions.clear()
        yield
        _sessions.clear()

    def _make_session(self, project_key: str = 'test-project-123'):
        from backend_api.routes.streaming import _StreamingSession, _sessions

        storage_config = {
            'project_key': project_key,
            'mode': 'realtime',
            'collection_source': 'streaming',
        }
        filter_config = {
            'domain_bounds': {'west': -98.0, 'east': -97.0, 'south': 35.0, 'north': 36.0},
            'blocked_users': [],
            'min_likes': 0,
            'verified_only': False,
            'media_required': False,
            'severe_weather_only': False,
            'severe_terms': [],
        }
        with patch('backend_api.routes.streaming.StreamingClient') as mock_client_cls:
            mock_client_cls.return_value.is_connected = False
            mock_client_cls.return_value.is_running = True
            session = _StreamingSession(
                project_key=project_key,
                query='#tornado',
                filter_config=filter_config,
                storage_config=storage_config,
                api_key='dummy-key',
            )
        _sessions[project_key] = session
        return session

    def test_should_reap_returns_none_for_fresh_session_with_subscribers(
        self, app, temp_project_dir
    ):
        """A session with active subscribers must never be reaped."""
        session = self._make_session()
        try:
            session.subscribe()  # an SSE client just connected
            now = session._created_monotonic + 0.1
            assert session.should_reap(now=now, idle_timeout=0.5, max_lifetime=3600) is None
        finally:
            from backend_api.services.tweet_storage import TweetStorage
            TweetStorage.cleanup_in_progress('test-project-123', session.session_id)

    def test_should_reap_after_idle_timeout(self, app, temp_project_dir):
        """No subscribers + grace period elapsed → reap with idle reason."""
        session = self._make_session()
        try:
            # Simulate the SSE client connecting then disconnecting.
            mailbox = session.subscribe()
            session.unsubscribe(mailbox)
            assert session._idle_grace_started_at is not None

            # Pretend more than idle_timeout seconds have passed.
            future = session._idle_grace_started_at + 10.0
            reason = session.should_reap(
                now=future, idle_timeout=5.0, max_lifetime=3600
            )
            assert reason is not None
            assert 'idle timeout' in reason.lower()
        finally:
            from backend_api.services.tweet_storage import TweetStorage
            TweetStorage.cleanup_in_progress('test-project-123', session.session_id)

    def test_should_reap_after_max_lifetime(self, app, temp_project_dir):
        """Wall-clock lifetime exceeded → reap regardless of subscriber state."""
        session = self._make_session()
        try:
            session.subscribe()  # has a subscriber, but lifetime trumps that
            future = session._created_monotonic + 100.0
            reason = session.should_reap(
                now=future, idle_timeout=3600, max_lifetime=10.0
            )
            assert reason is not None
            assert 'max_lifetime' in reason.lower()
        finally:
            from backend_api.services.tweet_storage import TweetStorage
            TweetStorage.cleanup_in_progress('test-project-123', session.session_id)

    def test_resubscribing_clears_idle_grace(self, app, temp_project_dir):
        """A new subscriber must extend the lease."""
        session = self._make_session()
        try:
            mailbox = session.subscribe()
            session.unsubscribe(mailbox)
            assert session._idle_grace_started_at is not None

            # Reconnect — grace period should be cleared.
            session.subscribe()
            assert session._idle_grace_started_at is None

            # Should not be reaped even far in the future, since we have
            # subscribers and haven't hit max lifetime.
            future = session._created_monotonic + 1000.0
            assert session.should_reap(
                now=future, idle_timeout=5.0, max_lifetime=10000
            ) is None
        finally:
            from backend_api.services.tweet_storage import TweetStorage
            TweetStorage.cleanup_in_progress('test-project-123', session.session_id)

    def test_session_starts_in_idle_grace_so_unused_sessions_get_reaped(
        self, app, temp_project_dir
    ):
        """
        A session that's created but never receives a subscriber should
        still be reaped after idle_timeout. Catches the bug where a
        client calls /start, then immediately crashes before connecting
        to /events — without this guard the session would live forever.
        """
        session = self._make_session()
        try:
            # No subscribe call — session is fresh.
            future = session._created_monotonic + 100.0
            reason = session.should_reap(
                now=future, idle_timeout=10.0, max_lifetime=3600
            )
            assert reason is not None
            assert 'idle timeout' in reason.lower()
        finally:
            from backend_api.services.tweet_storage import TweetStorage
            TweetStorage.cleanup_in_progress('test-project-123', session.session_id)

    def test_reap_once_finalizes_collection_and_removes_from_registry(
        self, app, temp_project_dir
    ):
        """
        End-to-end watchdog cycle: a session that received tweets but lost
        its subscriber must be reaped, finalized into a permanent
        collection, and removed from the registry. This is the property
        that closes the API-quota leak from issue #3 — the persistence
        loop from issue #1 must still run when the watchdog reaps the
        session, not just when the user clicks stop.
        """
        from backend_api.routes.streaming import _StreamingWatchdog, _sessions
        from backend_api.services.tweet_storage import TweetStorage

        session = self._make_session()
        # Simulate the session collecting a few tweets while subscribers
        # were briefly attached, then losing them.
        for tid in ('reaped-1', 'reaped-2', 'reaped-3'):
            session._handle_tweet(_streaming_tweet(tid))
        mailbox = session.subscribe()
        session.unsubscribe(mailbox)

        # Tiny timeouts so the next reap_once call decides to reap.
        watchdog = _StreamingWatchdog(
            idle_timeout=0.0, max_lifetime=3600, interval=60
        )
        reaped = watchdog.reap_once()

        assert session.session_id in reaped
        assert 'test-project-123' not in _sessions
        assert session._reap_reason is not None
        assert 'idle' in session._reap_reason.lower()

        # Finalization must have run — collection_id is set and the
        # tweets are queryable through the standard endpoints.
        assert session.collection_id is not None
        collections = TweetStorage.list_collections('test-project-123')
        assert any(c['id'] == session.collection_id for c in collections)
        saved = TweetStorage.get_collection_tweets(
            'test-project-123', session.collection_id, 'filtered'
        )
        assert {t['id'] for t in saved} == {'reaped-1', 'reaped-2', 'reaped-3'}

    def test_reap_once_skips_active_sessions(self, app, temp_project_dir):
        """A subscribed session must survive a reap cycle untouched."""
        from backend_api.routes.streaming import _StreamingWatchdog, _sessions
        from backend_api.services.tweet_storage import TweetStorage

        session = self._make_session()
        try:
            session.subscribe()  # active SSE client

            watchdog = _StreamingWatchdog(
                idle_timeout=0.0, max_lifetime=3600, interval=60
            )
            reaped = watchdog.reap_once()

            assert session.session_id not in reaped
            assert 'test-project-123' in _sessions
            assert session.collection_id is None  # not finalized
        finally:
            TweetStorage.cleanup_in_progress('test-project-123', session.session_id)

    def test_status_includes_reap_reason_after_reaping(self, app, temp_project_dir):
        """The status payload must surface why a session was reaped."""
        from backend_api.routes.streaming import _StreamingWatchdog

        session = self._make_session()
        session._handle_tweet(_streaming_tweet('s1'))

        watchdog = _StreamingWatchdog(
            idle_timeout=0.0, max_lifetime=3600, interval=60
        )
        watchdog.reap_once()

        status = session.status()
        assert status['reap_reason'] is not None
        assert 'idle' in status['reap_reason'].lower()


@pytest.mark.api
class TestStreamingProjectExistence:
    """
    The /start endpoint must reject requests targeting projects that don't
    exist on disk. Without this guard, get_project_dir() only validates the
    *shape* of the key (path traversal protection) — a typo'd or deleted
    project would silently spin up a streaming session that consumes
    twitterapi.io quota and accumulates tweets in memory until the watchdog
    reaps it. The user gets no error and no data.
    """

    @pytest.fixture(autouse=True)
    def _api_key_and_no_real_websocket(self, monkeypatch):
        """Same setup as TestStreamingDomainBoundsEnforcement: real env, fake
        socket that reports a successful handshake."""
        monkeypatch.setenv('TWITTERAPIIO_KEY', 'test-key')
        with patch(
            'backend_api.routes.streaming.StreamingClient',
            side_effect=_make_connecting_streaming_client,
        ):
            yield
        from backend_api.routes.streaming import _sessions
        _sessions.clear()

    def test_start_rejects_unknown_project_with_404(self, client):
        """A project key that doesn't exist on disk → 404, no session created."""
        from backend_api.routes.streaming import _get_session

        # Note: no temp_project_dir fixture, so the project does NOT exist.
        resp = client.post(
            '/api/streaming/this-project-does-not-exist/start',
            json={'config': {
                'mode': 'realtime',
                'hashtags': ['tornado'],
                'extra_terms': [],
                'min_likes': 0,
            }},
        )

        assert resp.status_code == 404
        body = resp.get_json()
        assert body['success'] is False
        assert 'project not found' in body['error'].lower()

        # Critically: no session must have been registered for the ghost project,
        # so no twitterapi.io quota is consumed.
        assert _get_session('this-project-does-not-exist') is None

    def test_start_accepts_existing_project(self, client, temp_project_dir):
        """Sanity check: an existing project that has an executed domain is still accepted."""
        from backend_api.routes.streaming import _get_session

        _seed_executed_domain('test-project-123')

        resp = client.post(
            '/api/streaming/test-project-123/start',
            json={'config': {
                'mode': 'realtime',
                'hashtags': ['tornado'],
                'extra_terms': [],
                'min_likes': 0,
            }},
        )

        assert resp.status_code == 200, resp.get_json()
        body = resp.get_json()
        assert body['success'] is True
        assert _get_session('test-project-123') is not None
