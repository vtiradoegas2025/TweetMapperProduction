"""
Behavior regression tests for recent reliability/performance changes.
"""
import io
import json
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest


class TestArchiveTimeoutBehavior:
    @pytest.mark.api
    def test_archive_timeout_returns_before_worker_finishes(self, monkeypatch):
        """Archive collection should return on timeout without blocking for worker completion."""
        from backend_api.services import tweet_service

        def slow_collect(_config, _on_batch=None, _cancel_check=None):
            time.sleep(0.4)
            return {'tweets': [{'id': 'late-result'}], 'counts': {'raw': 1, 'filtered': 1}}

        monkeypatch.setattr(tweet_service, 'collect', slow_collect)
        monkeypatch.setattr(tweet_service, 'COLLECTION_TIMEOUT_SECONDS', 0.05)

        start = time.perf_counter()
        result = tweet_service.TweetService.collect_tweets({'mode': 'archive'})
        elapsed = time.perf_counter() - start

        assert elapsed < 0.2
        assert result['partial'] is True
        assert result['success'] is False
        assert 'timed out' in result['error'].lower()


class TestRecoveryFiltersOutOfDomain:
    """Regression for the C1 bug: archive timeout/error recovery used to write
    the RAW incrementally-saved tweets straight into filtered.jsonl, so
    out-of-domain tweets were persisted and plotted on the map.

    Recovery must now run recovered tweets through apply_collection_filters
    (with the live domain_bounds + domain_geometry) before finalizing.

    Note: the pre-existing timeout test runs without a project_key, so the
    incremental-recovery branch (where this bug lived) is never exercised
    there. These tests drive it WITH a project so the branch is covered.
    """

    # Triangle domain: vertices (-100,40), (-99,40), (-100,41).
    # Its bounding box is exactly [-100, 40, -99, 41]; the hypotenuse runs
    # from (-99,40) to (-100,41), so the upper-right of the bbox is outside
    # the polygon.
    _BOUNDS = {'west': -100.0, 'south': 40.0, 'east': -99.0, 'north': 41.0}

    @staticmethod
    def _geo(lon, lat):
        return {'coordinates': {'type': 'Point', 'coordinates': [lon, lat]}}

    def _seed_tweets(self):
        # in-poly:          inside the triangle                -> KEPT
        # in-bbox-out-poly: inside the bbox, outside triangle  -> DROPPED (needs polygon, not just bbox)
        # out-of-bbox:      outside the bbox entirely          -> DROPPED (bbox alone catches it)
        return [
            {'id': 'in-poly', 'text': 'a', 'geo': self._geo(-99.8, 40.1)},
            {'id': 'in-bbox-out-poly', 'text': 'b', 'geo': self._geo(-99.1, 40.9)},
            {'id': 'out-of-bbox', 'text': 'c', 'geo': self._geo(-50.0, 10.0)},
        ]

    def _config(self):
        from shapely.geometry import Polygon
        geometry = Polygon([(-100.0, 40.0), (-99.0, 40.0), (-100.0, 41.0)])
        return {
            'mode': 'archive',
            'project_key': 'test-project-123',
            'domain_bounds': dict(self._BOUNDS),
            'domain_geometry': geometry,
        }

    @pytest.mark.api
    def test_timeout_recovery_filters_out_of_domain_tweets(self, temp_project_dir, monkeypatch):
        pytest.importorskip('shapely')
        from backend_api.services import tweet_service
        from backend_api.services.tweet_storage import TweetStorage

        seed = self._seed_tweets()

        def slow_collect_with_saves(_config, on_batch=None, _cancel_check=None):
            # Persist the raw pages (incl. out-of-domain) BEFORE the timeout
            # fires, then block long enough to force the timeout path.
            if on_batch:
                on_batch(seed, len(seed))
            time.sleep(1.0)
            return {'tweets': [], 'counts': {}}

        monkeypatch.setattr(tweet_service, 'collect', slow_collect_with_saves)
        monkeypatch.setattr(tweet_service, 'COLLECTION_TIMEOUT_SECONDS', 0.3)

        result = tweet_service.TweetService.collect_tweets(
            self._config(), job_id='job_timeout_recovery'
        )

        assert result['partial'] is True
        # Only the in-polygon tweet should survive as a plottable result.
        assert {t['id'] for t in result['tweets']} == {'in-poly'}
        assert result['success'] is True

        # The finalized collection's filtered.jsonl must contain ONLY the
        # in-domain tweet (the bug wrote all raw tweets here)...
        collection_id = result['collection_id']
        assert collection_id
        filtered = TweetStorage.get_collection_tweets('test-project-123', collection_id, 'filtered')
        assert {t['id'] for t in filtered} == {'in-poly'}
        # ...while raw.jsonl still preserves everything that was fetched.
        raw = TweetStorage.get_collection_tweets('test-project-123', collection_id, 'raw')
        assert {t['id'] for t in raw} == {'in-poly', 'in-bbox-out-poly', 'out-of-bbox'}

    @pytest.mark.api
    def test_error_recovery_filters_out_of_domain_tweets(self, temp_project_dir, monkeypatch):
        pytest.importorskip('shapely')
        from backend_api.services import tweet_service
        from backend_api.services.tweet_storage import TweetStorage

        seed = self._seed_tweets()

        def failing_collect(_config, on_batch=None, _cancel_check=None):
            if on_batch:
                on_batch(seed, len(seed))
            raise RuntimeError('simulated mid-collection API failure')

        monkeypatch.setattr(tweet_service, 'collect', failing_collect)

        result = tweet_service.TweetService.collect_tweets(
            self._config(), job_id='job_error_recovery'
        )

        assert {t['id'] for t in result['tweets']} == {'in-poly'}
        collection_id = result['collection_id']
        assert collection_id
        filtered = TweetStorage.get_collection_tweets('test-project-123', collection_id, 'filtered')
        assert {t['id'] for t in filtered} == {'in-poly'}

    @pytest.mark.api
    def test_job_preview_reresolves_geometry_and_excludes_out_of_polygon(
        self, client, temp_project_dir, monkeypatch
    ):
        """Fix #2: the live polling preview must re-resolve the authoritative
        domain geometry instead of trusting the job config, whose
        domain_geometry is a serialized WKT *string* on disk (default=str). If
        it trusted the string, _within_domain would fail (now closed) or — pre
        fix — degrade to bbox-only, leaking in-bbox/out-of-polygon tweets onto
        the live map."""
        pytest.importorskip('shapely')
        from shapely.geometry import Polygon
        from backend_api.services.job_service import JobService, JobStatus, JobType
        from backend_api.services.tweet_storage import TweetStorage
        import backend_api.utils.domain_bounds as domain_bounds

        seed = self._seed_tweets()
        triangle = Polygon([(-100.0, 40.0), (-99.0, 40.0), (-100.0, 41.0)])

        # Persisted job config carries a STRING geometry, exactly as default=str
        # serialization produces it.
        job = {
            'job_id': 'job_preview_geo',
            'project_key': 'test-project-123',
            'type': JobType.TWEET_COLLECTION.value,
            'status': JobStatus.RUNNING.value,
            'config': {
                'domain_bounds': dict(self._BOUNDS),
                'domain_geometry': triangle.wkt,  # a str, not a Shapely object
            },
        }
        monkeypatch.setattr(JobService, 'get_job', staticmethod(lambda pk, jid: job))
        monkeypatch.setattr(
            TweetStorage, 'get_in_progress_tweets', staticmethod(lambda pk, jid: list(seed))
        )
        # The authoritative geometry the preview must re-resolve and use.
        monkeypatch.setattr(domain_bounds, 'resolve_project_domain_geometry', lambda pk, **_kwargs: triangle)

        resp = client.get('/api/jobs/test-project-123/job_preview_geo/preview?limit=100')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['success'] is True
        # Only the in-polygon tweet survives; the in-bbox/out-of-polygon one is
        # excluded by the re-resolved geometry (bbox alone would have kept it).
        assert {t['id'] for t in data['tweets']} == {'in-poly'}

    @pytest.mark.api
    def test_within_domain_fails_closed_on_unevaluable_geometry(self):
        """Fix #3: a geometry we cannot evaluate (e.g. a serialized string)
        must drop the point, not silently fall back to bbox-only."""
        from backend_services.twitter_api_io_v2 import domain_collector_v2 as dc

        bounds = {'west': -100.0, 'south': 40.0, 'east': -99.0, 'north': 41.0}

        # In bbox, but geometry is a string (as after default=str): FAIL CLOSED.
        assert dc._within_domain(
            lat=40.5, lon=-99.5, bounds=bounds, domain_geometry='POLYGON ((...))'
        ) is False
        # No geometry at all -> bbox-only is legitimate (point/line domains).
        assert dc._within_domain(
            lat=40.5, lon=-99.5, bounds=bounds, domain_geometry=None
        ) is True
        # Out of bbox -> always False regardless of geometry.
        assert dc._within_domain(
            lat=10.0, lon=-50.0, bounds=bounds, domain_geometry=None
        ) is False


class TestCollectionConcurrencyAndCancellation:
    """A timeout must signal the worker to stop so it stops
    burning API quota and stops writing to in_progress; the 'one collection
    per project' guard must be atomic (no check-then-create TOCTOU)."""

    @pytest.mark.api
    def test_timeout_signals_worker_to_stop_paginating(self, monkeypatch):
        from backend_api.services import tweet_service

        record = {}

        def paginating_collect(_config, on_batch=None, cancel_check=None):
            # Simulate a worker paging through results, checking cancellation
            # between pages exactly as the real client does. The safety cap means
            # a regression (cancellation never observed) trips the cap and fails
            # the assertions below instead of hanging the suite forever.
            pages = 0
            while pages < 500:
                if cancel_check and cancel_check():
                    record['stopped_by_cancel'] = True
                    break
                pages += 1
                if on_batch:
                    on_batch([{'id': f'p{pages}'}], pages)
                time.sleep(0.02)
            record['pages'] = pages
            return {'tweets': [], 'counts': {}}

        monkeypatch.setattr(tweet_service, 'collect', paginating_collect)
        monkeypatch.setattr(tweet_service, 'COLLECTION_TIMEOUT_SECONDS', 0.2)

        # No project_key -> no storage side effects; isolates cancellation.
        result = tweet_service.TweetService.collect_tweets({'mode': 'archive'}, job_id='job_cancel')
        assert result['partial'] is True

        # The worker should observe cancellation shortly after the timeout and
        # stop on its own, well before the safety cap.
        deadline = time.time() + 3.0
        while not record.get('stopped_by_cancel') and time.time() < deadline:
            time.sleep(0.02)
        assert record.get('stopped_by_cancel') is True
        assert record['pages'] < 500  # stopped via cancellation, not the safety cap

    @pytest.mark.api
    def test_create_job_if_none_active_rejects_second_job(self, temp_project_dir):
        from backend_api.services.job_service import JobService, JobType

        job1, active1 = JobService.create_job_if_none_active(
            'test-project-123', JobType.TWEET_COLLECTION, {'mode': 'archive'}
        )
        assert job1 is not None and active1 is None

        job2, active2 = JobService.create_job_if_none_active(
            'test-project-123', JobType.TWEET_COLLECTION, {'mode': 'archive'}
        )
        assert job2 is None
        assert active2 is not None and active2['job_id'] == job1['job_id']

    @pytest.mark.api
    def test_concurrent_create_only_one_job_wins(self, temp_project_dir):
        """Under maximal contention, exactly one of N concurrent starts creates
        a job; the rest observe it as already active."""
        import threading
        from backend_api.services.job_service import JobService, JobType

        n = 8
        barrier = threading.Barrier(n)
        created = []
        lock = threading.Lock()

        def worker():
            barrier.wait()  # release all threads into the critical section at once
            job, _active = JobService.create_job_if_none_active(
                'test-project-123', JobType.TWEET_COLLECTION, {'mode': 'archive'}
            )
            if job is not None:
                with lock:
                    created.append(job['job_id'])

        threads = [threading.Thread(target=worker) for _ in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(created) == 1, f"expected exactly one job to be created, got {created}"


class TestMapStreamingAndManifestConcurrency:
    """Map-layer domain enforcement, bounded SSE mailbox, streaming
    start race, active-collection clobber, and the unlocked domain-upload
    manifest write."""

    @staticmethod
    def _geo(lon, lat):
        return {'coordinates': {'type': 'Point', 'coordinates': [lon, lat]}}

    @pytest.mark.api
    def test_generate_map_drops_out_of_domain_tweets(self, temp_project_dir, monkeypatch):
        """The map must never plot a tweet outside the authoritative domain,
        even when tweets are supplied directly to the service/endpoint."""
        pytest.importorskip('shapely')
        from shapely.geometry import Polygon
        import backend_api.utils.domain_bounds as db
        from backend_api.services.map_service import MapService

        bounds = {'west': -100.0, 'south': 40.0, 'east': -99.0, 'north': 41.0}
        triangle = Polygon([(-100.0, 40.0), (-99.0, 40.0), (-100.0, 41.0)])
        # The map filter now resolves bounds + geometry in a single read via
        # resolve_project_domain(); inject through that combined resolver.
        monkeypatch.setattr(db, 'resolve_project_domain', lambda pk, **_kwargs: (dict(bounds), triangle))

        tweets = [
            {'id': 'in-poly', 'geo': self._geo(-99.8, 40.1)},
            {'id': 'in-bbox-out-poly', 'geo': self._geo(-99.1, 40.9)},
            {'id': 'out-of-bbox', 'geo': self._geo(-50.0, 10.0)},
        ]
        map_data = MapService.generate_map(project_key='test-project-123', tweets=tweets)
        plotted = {
            f['properties']['tweet_id']
            for f in map_data['geojson']['features']
            if f['properties'].get('layer_type') == 'tweet'
        }
        assert plotted == {'in-poly'}

    @pytest.mark.api
    def test_sse_mailbox_is_bounded_and_unsubscribe_by_identity(self, temp_project_dir, monkeypatch):
        """#2: SSE mailboxes are bounded deques (a slow client can't grow them
        without limit) and unsubscribe removes by identity, not equality."""
        from collections import deque
        import backend_api.routes.streaming as streaming

        class _DummyClient:
            def __init__(self, *a, **k):
                pass

            def start(self):
                pass

            def stop(self):
                pass

            @property
            def is_connected(self):
                return False

        monkeypatch.setattr(streaming, 'StreamingClient', _DummyClient)
        monkeypatch.setattr(streaming, 'SSE_MAILBOX_MAXLEN', 5)

        session = streaming._StreamingSession(
            project_key='test-project-123',
            query='q',
            filter_config={'domain_bounds': {}},
            storage_config={'mode': 'realtime'},
            api_key='k',
        )
        mb1 = session.subscribe()
        mb2 = session.subscribe()
        assert isinstance(mb1, deque)
        assert mb1.maxlen == 5

        # Overflow drops the oldest, keeps the most recent maxlen items.
        for i in range(8):
            mb1.append(i)
        assert list(mb1) == [3, 4, 5, 6, 7]

        # Unsubscribe removes exactly mb1 (mb1 and mb2 are equal-but-distinct).
        session.unsubscribe(mb1)
        assert any(s is mb2 for s in session._subscribers)
        assert not any(s is mb1 for s in session._subscribers)

    @pytest.mark.api
    def test_start_stream_rejects_concurrent_start(self, client, temp_project_dir):
        """#3: while a start is in flight (per-project lock held), a second
        /start returns 409 instead of racing and orphaning a session."""
        import backend_api.routes.streaming as streaming

        lock = streaming._get_start_lock('test-project-123')
        assert lock.acquire(blocking=False)
        try:
            resp = client.post('/api/streaming/test-project-123/start', json={'config': {}})
            assert resp.status_code == 409
            assert 'already starting' in resp.get_json()['error'].lower()
        finally:
            lock.release()

    @pytest.mark.api
    def test_background_finalize_does_not_steal_active_collection(self, temp_project_dir):
        """#4: a background finalize (set_active=False) activates when nothing is
        active yet, but must not override the collection the user is viewing."""
        from backend_api.services.tweet_storage import TweetStorage

        # set_active=False still activates the first collection (none active yet).
        c1 = TweetStorage.save_collection(
            'test-project-123', [{'id': '1'}], [{'id': '1'}], {'mode': 'realtime'}, set_active=False
        )
        assert TweetStorage.get_active_collection('test-project-123') == c1

        # The user explicitly runs a foreground collection -> it becomes active.
        c2 = TweetStorage.save_collection(
            'test-project-123', [{'id': '2'}], [{'id': '2'}], {'mode': 'archive'}
        )
        assert TweetStorage.get_active_collection('test-project-123') == c2

        # A later background finalize must NOT steal the active pointer from c2.
        c3 = TweetStorage.save_collection(
            'test-project-123', [{'id': '3'}], [{'id': '3'}], {'mode': 'realtime'}, set_active=False
        )
        assert c3 != c2
        assert TweetStorage.get_active_collection('test-project-123') == c2

    @pytest.mark.api
    def test_domain_upload_updates_manifest_under_lock(
        self, temp_project_dir, sample_geojson, monkeypatch, tmp_path
    ):
        """#5: the domain-upload manifest read-modify-write runs under the
        project file lock."""
        import json as _json
        import contextlib
        import backend_api.services.domain_service as ds
        from backend_api.services.tweet_storage import file_lock as real_file_lock

        entered = {'count': 0}

        @contextlib.contextmanager
        def spy_lock(path):
            entered['count'] += 1
            with real_file_lock(path):
                yield

        monkeypatch.setattr(ds, 'file_lock', spy_lock)

        gj = tmp_path / 'domain.geojson'
        gj.write_text(_json.dumps(sample_geojson))
        ds.DomainService.upload_file(str(gj), project_key='test-project-123')

        assert entered['count'] >= 1  # manifest update ran under file_lock
        manifest = _json.loads((temp_project_dir / 'manifest.json').read_text())
        assert any(f.get('filename') == 'domain.geojson' for f in manifest.get('domain_files', []))


class TestZeroResultCleanup:
    """A run that collects zero tweets must not leave an
    empty tweets/in_progress/<job_id> directory behind.
    start_incremental_collection creates the dir up front, and finalize is what
    normally removes it — but finalize is skipped when there's nothing to save,
    so each zero-result terminal path (success/error/timeout) must clean up."""

    _CONFIG = {
        'mode': 'archive',
        'project_key': 'test-project-123',
        'domain_bounds': {'west': -100.0, 'south': 40.0, 'east': -99.0, 'north': 41.0},
    }

    @staticmethod
    def _in_progress_exists(job_id):
        from backend_api.services.tweet_storage import TweetStorage
        return TweetStorage._get_in_progress_dir('test-project-123', job_id).exists()

    @pytest.mark.api
    def test_success_with_zero_tweets_cleans_up_in_progress(self, temp_project_dir, monkeypatch):
        from backend_api.services import tweet_service

        def empty_collect(_config, on_batch=None, _cancel_check=None):
            return {'tweets': [], 'raw_tweets': [], 'counts': {'raw': 0, 'filtered': 0}}

        monkeypatch.setattr(tweet_service, 'collect', empty_collect)
        result = tweet_service.TweetService.collect_tweets(dict(self._CONFIG), job_id='job_zero_ok')

        assert result['success'] is True
        assert result.get('collection_id') is not None
        assert not self._in_progress_exists('job_zero_ok')

    @pytest.mark.api
    def test_error_with_no_recovered_tweets_cleans_up_in_progress(self, temp_project_dir, monkeypatch):
        from backend_api.services import tweet_service

        def failing_collect(_config, on_batch=None, _cancel_check=None):
            raise RuntimeError('boom before any tweets were saved')

        monkeypatch.setattr(tweet_service, 'collect', failing_collect)
        result = tweet_service.TweetService.collect_tweets(dict(self._CONFIG), job_id='job_zero_err')

        assert result['success'] is False
        assert result.get('collection_id') is None
        assert not self._in_progress_exists('job_zero_err')

    @pytest.mark.api
    def test_timeout_with_no_saved_tweets_cleans_up_in_progress(self, temp_project_dir, monkeypatch):
        from backend_api.services import tweet_service

        def slow_empty_collect(_config, on_batch=None, _cancel_check=None):
            # Times out without ever saving a tweet.
            time.sleep(1.0)
            return {'tweets': [], 'counts': {}}

        monkeypatch.setattr(tweet_service, 'collect', slow_empty_collect)
        monkeypatch.setattr(tweet_service, 'COLLECTION_TIMEOUT_SECONDS', 0.3)
        result = tweet_service.TweetService.collect_tweets(dict(self._CONFIG), job_id='job_zero_timeout')

        assert result['partial'] is True
        assert result.get('collection_id') is None
        assert not self._in_progress_exists('job_zero_timeout')


class TestArchivePathTraversal:
    """A collect request must not be able to write JSONL
    outside data/archive via client-controlled archive_path / archive_root /
    domain_slug. The route strips those keys; collect() builds and confines the
    path itself."""

    @pytest.mark.api
    def test_build_archive_path_confines_to_archive_root(self):
        import os
        from datetime import datetime
        from backend_services.twitter_api_io_v2.domain_collector_v2 import _build_archive_path

        et = datetime(2026, 6, 29, 12, 0, 0)
        base = os.path.realpath(os.getenv('TWEETMAPPER_ARCHIVE_DIR') or 'data/archive')

        def under_base(p):
            rp = os.path.realpath(p)
            return rp == base or rp.startswith(base + os.sep)

        # Benign default path lives under the archive root.
        assert under_base(_build_archive_path({}, et))

        # Traversal in domain_slug is slugified away and stays under the root.
        p = _build_archive_path({'domain_slug': '../../../etc/passwd'}, et)
        assert under_base(p)
        assert '..' not in p

        # A client-supplied absolute archive_path is ignored entirely.
        p = _build_archive_path({'archive_path': '/tmp/evil.jsonl'}, et)
        assert under_base(p)
        assert p != '/tmp/evil.jsonl'

    @pytest.mark.api
    def test_validate_config_strips_client_archive_keys(self, monkeypatch):
        from backend_api.routes import tweets

        monkeypatch.setattr(
            tweets, 'resolve_project_domain_bounds',
            lambda pk, **_kwargs: {'west': -100.0, 'south': 40.0, 'east': -99.0, 'north': 41.0},
        )
        monkeypatch.setattr(tweets, 'resolve_project_domain_geometry', lambda pk, **_kwargs: None)
        monkeypatch.setattr(tweets, 'resolve_project_domain', lambda pk, **kwargs: (tweets.resolve_project_domain_bounds(pk), None))

        err, norm = tweets._validate_collection_config({
            'project_key': 'test-project-123',
            'archive_path': '/tmp/evil.jsonl',
            'archive_root': '/etc',
            'domain_slug': '../../../etc',
        })
        assert err is None
        for k in ('archive_path', 'archive_root', 'domain_slug'):
            assert k not in norm, f"{k} must be stripped from the normalized config"


class TestStorageHardeningHighs:
    """Storage regressions: FIFO collection prune (no dead-end),
    index rebuild-on-corruption, in-progress append cap, and the startup reaper."""

    @pytest.mark.api
    def test_fifo_prune_keeps_project_under_cap(self, temp_project_dir, monkeypatch):
        import backend_api.services.tweet_storage as ts
        from backend_api.services.tweet_storage import TweetStorage
        from backend_api.utils.project_config import get_project_dir
        import json as _json

        monkeypatch.setattr(ts, 'MAX_COLLECTIONS_PER_PROJECT', 3)

        ids = []
        for i in range(4):
            cid = TweetStorage.save_collection(
                'test-project-123', [{'id': f'r{i}'}], [{'id': f'r{i}'}], {'mode': 'archive'}
            )
            ids.append(cid)

        # Only the 3 newest remain; the oldest was FIFO-pruned.
        remaining = {c['id'] for c in TweetStorage.list_collections('test-project-123')}
        assert remaining == set(ids[1:]), f"expected newest 3, got {remaining}"
        assert TweetStorage.get_active_collection('test-project-123') == ids[-1]

        # The pruned collection's dir is gone...
        pruned_dir = TweetStorage._get_collections_dir('test-project-123') / ids[0]
        assert not pruned_dir.exists()
        # ...and it's removed from the manifest too (no index/manifest drift).
        manifest = _json.loads((get_project_dir('test-project-123') / 'manifest.json').read_text())
        manifest_ids = {c.get('id') for c in manifest.get('tweet_collections', [])}
        assert ids[0] not in manifest_ids
        assert manifest_ids == set(ids[1:])

    @pytest.mark.api
    def test_corrupt_index_rebuilds_from_disk(self, temp_project_dir):
        from backend_api.services.tweet_storage import TweetStorage

        c1 = TweetStorage.save_collection('test-project-123', [{'id': '1'}], [{'id': '1'}], {'mode': 'archive'})
        c2 = TweetStorage.save_collection('test-project-123', [{'id': '2'}], [{'id': '2'}], {'mode': 'archive'})

        # Corrupt the index — the collection dirs + metadata still exist on disk.
        TweetStorage._get_index_path('test-project-123').write_text('{garbage', encoding='utf-8')

        rebuilt = {c['id'] for c in TweetStorage.list_collections('test-project-123')}
        assert rebuilt == {c1, c2}, f"index should rebuild from disk, got {rebuilt}"
        # An active collection is re-derived (not left None).
        assert TweetStorage.get_active_collection('test-project-123') in {c1, c2}

    @pytest.mark.api
    def test_append_incremental_caps_in_progress_growth(self, temp_project_dir, monkeypatch):
        import backend_api.services.tweet_storage as ts
        from backend_api.services.tweet_storage import TweetStorage

        monkeypatch.setattr(ts, 'MAX_TWEETS_PER_COLLECTION', 5)
        job_id = 'job_cap'
        TweetStorage.start_incremental_collection('test-project-123', job_id, {'mode': 'realtime'})

        TweetStorage.append_tweets_incremental('test-project-123', job_id, [{'id': str(i)} for i in range(3)])
        total = TweetStorage.append_tweets_incremental('test-project-123', job_id, [{'id': str(i)} for i in range(3, 9)])
        assert total == 5  # capped (3 + 2), not 9
        # A further append past the cap is dropped.
        assert TweetStorage.append_tweets_incremental('test-project-123', job_id, [{'id': 'x'}]) == 5

        recovered = TweetStorage.get_in_progress_tweets('test-project-123', job_id)
        assert len(recovered) == 5

    @pytest.mark.api
    def test_reap_in_progress_preserves_interrupted_raw_evidence(self, temp_project_dir):
        from backend_api.services.tweet_storage import TweetStorage

        job_id = 'job_orphan'
        TweetStorage.start_incremental_collection('test-project-123', job_id, {'mode': 'realtime'})
        TweetStorage.append_tweets_incremental('test-project-123', job_id, [{'id': '1'}])
        assert TweetStorage._get_in_progress_dir('test-project-123', job_id).exists()

        reaped = TweetStorage.reap_in_progress('test-project-123')
        assert reaped >= 1
        directory=TweetStorage._get_in_progress_dir('test-project-123', job_id)
        assert directory.exists()
        assert json.loads((directory/'metadata.json').read_text())['status']=='interrupted'


class TestStorageHardeningMediums:
    """A corrupt map-state file must not cause the whole project to return 404,
    and map_service annotation/state writes are
    lock-guarded + atomic and tolerate a corrupt existing file."""

    @pytest.mark.api
    def test_get_project_survives_corrupt_map_state(self, temp_project_dir):
        from backend_api.services.project_service import ProjectService

        (temp_project_dir / 'deployment_map_state.json').write_text('{corrupt', encoding='utf-8')
        proj = ProjectService.get_project('test-project-123')
        assert proj is not None  # manifest + tweets are still valid
        assert proj.get('key') == 'test-project-123'

    @pytest.mark.api
    def test_save_state_recovers_from_corrupt_existing_state(self, temp_project_dir):
        import json as _json
        from backend_api.services.map_service import MapService

        (temp_project_dir / 'deployment_map_state.json').write_text('{corrupt', encoding='utf-8')
        MapService.save_state('test-project-123', zoom=11)  # must not raise
        saved = _json.loads((temp_project_dir / 'deployment_map_state.json').read_text())
        assert saved['zoom'] == 11

    @pytest.mark.api
    def test_add_annotation_survives_corrupt_file(self, temp_project_dir):
        import json as _json
        from backend_api.services.map_service import MapService

        (temp_project_dir / 'annotations.json').write_text('{corrupt', encoding='utf-8')
        MapService.add_annotation('test-project-123', {'text': 'hello', 'lat': 35.0, 'lon': -97.0})
        saved = _json.loads((temp_project_dir / 'annotations.json').read_text())
        assert isinstance(saved, list) and len(saved) == 1
        assert saved[0].get('text') == 'hello'


class TestLockingAndGhostDirs:
    """Bounded-timeout locks prevent a thread from hanging on a wedged holder,
    and read paths don't materialize storage dirs
    for typo'd/nonexistent project keys."""

    @pytest.mark.api
    def test_timed_flock_times_out_when_contended(self, temp_project_dir):
        from backend_api.services.tweet_storage import timed_flock

        lock_path = temp_project_dir / '.test_lock'
        with timed_flock(lock_path):
            # A second acquisition (separate fd, same process) must fail fast
            # with TimeoutError rather than hang the thread forever.
            with pytest.raises(TimeoutError):
                with timed_flock(lock_path, timeout=0.3):
                    pass

    @pytest.mark.api
    def test_project_and_map_locks_acquire_and_release(self, temp_project_dir):
        from backend_api.services.project_service import project_lock
        from backend_api.services.map_service import map_state_lock

        # Acquire + release cleanly, twice (re-acquire proves the release).
        for _ in range(2):
            with project_lock(temp_project_dir):
                pass
            with map_state_lock(temp_project_dir):
                pass

    @pytest.mark.api
    def test_read_does_not_create_dirs_for_unknown_project(self, temp_project_dir):
        from backend_api.services.tweet_storage import TweetStorage
        from backend_api.utils.project_config import get_project_dir

        key = 'ghost-key-zzz'
        assert TweetStorage.list_collections(key) == []
        assert TweetStorage.get_active_collection(key) is None
        # The read must not have materialized storage dirs for the typo'd key.
        assert not (get_project_dir(key) / 'tweets').exists()

    @pytest.mark.api
    def test_dat_and_radar_reads_do_not_create_dirs_for_unknown_project(self, temp_project_dir):
        from backend_api.services.damage_service import DamageService
        from backend_api.services.radar_service import RadarService
        from backend_api.utils.project_config import get_project_dir

        key = 'ghost-dat-radar-zzz'
        assert DamageService.list_snapshots(key) == []
        assert DamageService.get_active_snapshot_id(key) is None
        assert DamageService.read_snapshot(key) is None
        assert DamageService.status(key)['has_snapshot'] is False
        assert RadarService.list_loops(key) == []
        assert RadarService.get_active_loop_id(key) is None
        assert RadarService.read_loop(key) is None

        project_dir = get_project_dir(key)
        assert not (project_dir / 'damage').exists()
        assert not (project_dir / 'radar').exists()

    @pytest.mark.api
    def test_radar_expands_point_in_time_window_to_scan_search_span(self, monkeypatch):
        from backend_api.services import radar_service as rs

        monkeypatch.setattr(rs, 'MIN_RADAR_WINDOW_MINUTES', 30)

        start, end, source = rs.RadarService._resolve_window(
            'test-project-123',
            '2026-04-01T21:00:00Z',
            '2026-04-01T21:00:00Z',
        )

        assert source == 'client'
        assert start == datetime(2026, 4, 1, 20, 45, tzinfo=timezone.utc)
        assert end == datetime(2026, 4, 1, 21, 15, tzinfo=timezone.utc)

    @pytest.mark.api
    def test_radar_auto_site_uses_first_candidate_with_archive_data(self):
        from backend_api.services.radar_service import RadarService

        class FakeClient:
            def __init__(self):
                self.calls = []

            def list_volumes(self, site, start, end):
                self.calls.append(site)
                if site == 'KAAA':
                    return []
                return [('2026/04/01/KBBB/KBBB20260401_210500_V06', start + timedelta(minutes=5))]

        client = FakeClient()
        start = datetime(2026, 4, 1, 20, 45, tzinfo=timezone.utc)
        end = datetime(2026, 4, 1, 21, 15, tzinfo=timezone.utc)

        site, volumes = RadarService._select_site_volumes(
            site=None,
            candidates=['KAAA', 'KBBB'],
            client=client,
            start=start,
            end=end,
        )

        assert site == 'KBBB'
        assert volumes
        assert client.calls == ['KAAA', 'KBBB']

    @pytest.mark.api
    def test_radar_candidates_ignore_terminal_radars(self):
        from backend_services.nexrad.sites import candidate_icaos, is_known_site, nearest_sites

        bounds = {'west': -98.5, 'east': -96.8, 'south': 34.8, 'north': 35.8}

        assert is_known_site('TOKC') is False
        assert 'TOKC' not in candidate_icaos(bounds, limit=10)
        assert all(not c['icao'].startswith('T') for c in nearest_sites(bounds, limit=20))
        assert 'KTLX' in candidate_icaos(bounds, limit=5)

    @pytest.mark.api
    def test_radar_defaults_render_normal_event_window_without_subsampling(self):
        from backend_api.services import radar_service as rs

        assert rs.MAX_RADAR_FRAMES >= 72

    @pytest.mark.api
    def test_radar_field_specs_use_registered_nws_palettes(self):
        from backend_services.nexrad.fields import FIELD_SPECS

        assert FIELD_SPECS['reflectivity']['cmap'] == 'NWSRef'
        assert FIELD_SPECS['velocity']['cmap'] == 'NWSVel'
        assert FIELD_SPECS['cc']['cmap'] == 'NWS_CC'
        assert FIELD_SPECS['zdr']['cmap'] == 'RefDiff'
        assert all(not spec['cmap'].startswith('pyart_') for spec in FIELD_SPECS.values())


class TestStorageHardeningLows:
    """Storage regressions: job_id path validation, reject (not
    alias) malformed project keys, surface 10k truncation, paginate by parsed
    records, and sweep stale atomic-write temp files."""

    @pytest.mark.api
    def test_job_id_is_path_validated(self, temp_project_dir):
        from backend_api.services.tweet_storage import TweetStorage
        from backend_api.services.job_service import JobService
        from backend_api.utils.project_config import SecurityError

        for bad in ('../evil', 'a/b', 'a.b', '', 'a\x00b'):
            with pytest.raises(SecurityError):
                TweetStorage._get_in_progress_dir('test-project-123', bad)
            with pytest.raises(SecurityError):
                JobService._get_job_path('test-project-123', bad)
        # A real generated-style id is accepted.
        TweetStorage._get_in_progress_dir('test-project-123', 'collect_20260629_120000')

    @pytest.mark.api
    def test_sanitize_rejects_malformed_keys(self):
        from backend_api.utils.project_config import sanitize_project_key, SecurityError

        for bad in ('abc!', 'a b', 'a%41b', 'a$b'):
            with pytest.raises(SecurityError):
                sanitize_project_key(bad)
        # Clean keys pass through unchanged (no aliasing).
        assert sanitize_project_key('abc_1-2') == 'abc_1-2'

    @pytest.mark.api
    def test_collect_response_surfaces_truncation(self, temp_project_dir, monkeypatch):
        import backend_api.services.tweet_storage as ts
        from backend_api.services import tweet_service

        monkeypatch.setattr(ts, 'MAX_TWEETS_PER_COLLECTION', 2)
        monkeypatch.setattr(tweet_service, 'MAX_TWEETS_PER_COLLECTION', 2)

        def big_collect(_config, on_batch=None, _cancel_check=None):
            t = [{'id': str(i)} for i in range(3)]  # exceeds the (patched) cap of 2
            return {'tweets': t, 'raw_tweets': t, 'counts': {'raw': 3, 'filtered': 3}}

        monkeypatch.setattr(tweet_service, 'collect', big_collect)
        result = tweet_service.TweetService.collect_tweets(
            {'mode': 'archive', 'project_key': 'test-project-123',
             'domain_bounds': {'west': -100.0, 'south': 40.0, 'east': -99.0, 'north': 41.0}},
            job_id='job_trunc',
        )
        assert result.get('truncated') is True
        assert 'warning' in result

    @pytest.mark.api
    def test_paginated_reader_ignores_blank_and_garbage_lines(self, temp_project_dir):
        from backend_api.services.tweet_storage import TweetStorage

        p = temp_project_dir / 'sample.jsonl'
        p.write_text('{"id":"1"}\n\n{"id":"2"}\nNOT JSON\n{"id":"3"}\n\n', encoding='utf-8')

        tweets, total = TweetStorage._read_jsonl_paginated(p, skip=0, limit=100)
        assert total == 3  # only valid records counted (blanks/garbage ignored)
        assert [t['id'] for t in tweets] == ['1', '2', '3']

        # Pagination indexes by parsed record, not physical line.
        tweets, total = TweetStorage._read_jsonl_paginated(p, skip=1, limit=1)
        assert total == 3
        assert [t['id'] for t in tweets] == ['2']

    @pytest.mark.api
    def test_reap_stale_temp_files(self, temp_project_dir):
        from backend_api.services.tweet_storage import TweetStorage

        tmp = temp_project_dir / 'tweets' / '.index.abc123.tmp'
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text('partial', encoding='utf-8')

        removed = TweetStorage.reap_stale_temp_files('test-project-123')
        assert removed >= 1
        assert not tmp.exists()


class TestJobLifecycleEdgeCases:
    @pytest.mark.api
    def test_get_job_marks_stale_running_job_as_failed(self, temp_project_dir):
        """Stale active jobs without a worker should be marked failed as orphaned."""
        from backend_api.services import job_service

        job = job_service.JobService.create_job(
            'test-project-123',
            job_service.JobType.TWEET_COLLECTION,
            {}
        )
        job_service.JobService.update_job_status(
            'test-project-123',
            job['job_id'],
            job_service.JobStatus.RUNNING
        )

        stale_iso = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat().replace('+00:00', 'Z')
        persisted = job_service.JobService._load_job('test-project-123', job['job_id'])
        assert persisted is not None
        persisted['status'] = job_service.JobStatus.RUNNING.value
        persisted['updated_at'] = stale_iso
        persisted['started_at'] = stale_iso
        persisted['created_at'] = stale_iso
        job_service.JobService._save_job('test-project-123', persisted)
        job_service._running_jobs.pop(job['job_id'], None)

        refreshed = job_service.JobService.get_job('test-project-123', job['job_id'])
        assert refreshed is not None
        assert refreshed['status'] == job_service.JobStatus.FAILED.value
        assert 'interrupted' in (refreshed.get('error') or '').lower()

    @pytest.mark.api
    def test_is_orphaned_false_when_worker_thread_is_alive(self):
        """A live worker thread should prevent orphan detection."""
        from backend_api.services import job_service

        class _AliveThread:
            @staticmethod
            def is_alive():
                return True

        job_id = 'job_alive_thread'
        old_iso = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat().replace('+00:00', 'Z')
        job_data = {
            'job_id': job_id,
            'status': job_service.JobStatus.RUNNING.value,
            'updated_at': old_iso,
        }

        job_service._running_jobs[job_id] = _AliveThread()
        try:
            assert job_service.JobService._is_orphaned(job_data, grace_minutes=1) is False
        finally:
            job_service._running_jobs.pop(job_id, None)

    @pytest.mark.api
    def test_heartbeat_updates_running_job_timestamps(self, temp_project_dir):
        """Heartbeat should refresh liveness fields for running jobs."""
        from backend_api.services import job_service

        job = job_service.JobService.create_job(
            'test-project-123',
            job_service.JobType.TWEET_COLLECTION,
            {}
        )
        running = job_service.JobService.update_job_status(
            'test-project-123',
            job['job_id'],
            job_service.JobStatus.RUNNING
        )
        assert running is not None
        before_updated_at = running['updated_at']

        time.sleep(0.01)
        job_service.JobService._heartbeat_job('test-project-123', job['job_id'])
        after = job_service.JobService.get_job('test-project-123', job['job_id'])

        assert after is not None
        assert after['status'] == job_service.JobStatus.RUNNING.value
        assert after.get('heartbeat_at')
        assert after['updated_at'] >= before_updated_at


class TestTweetStorageIncrementalEdgeCases:
    @pytest.mark.api
    def test_get_in_progress_tweets_does_not_create_directory(self, temp_project_dir):
        """Read-only in-progress access should not create missing job directories."""
        from backend_api.services.tweet_storage import TweetStorage
        from backend_api.utils.project_config import get_project_dir

        project_dir = get_project_dir('test-project-123')
        target_dir = project_dir / 'tweets' / 'in_progress' / 'missing_job'
        assert not target_dir.exists()

        tweets = TweetStorage.get_in_progress_tweets('test-project-123', 'missing_job')
        assert tweets == []
        assert not target_dir.exists()

    @pytest.mark.api
    def test_append_incremental_uses_metadata_counter_without_recount(self, temp_project_dir, monkeypatch):
        """Incremental append should update counters from metadata without full file recount."""
        from backend_api.services.tweet_storage import TweetStorage

        job_id = 'job_no_recount'
        TweetStorage.start_incremental_collection('test-project-123', job_id, {'mode': 'realtime'})

        def fail_count(_path):
            raise AssertionError('append_tweets_incremental should not recount full jsonl when metadata is valid')

        monkeypatch.setattr(TweetStorage, '_count_jsonl_lines', staticmethod(fail_count))

        total_1 = TweetStorage.append_tweets_incremental(
            'test-project-123',
            job_id,
            [{'id': '1'}, {'id': '2'}]
        )
        total_2 = TweetStorage.append_tweets_incremental(
            'test-project-123',
            job_id,
            [{'id': '3'}]
        )

        assert total_1 == 2
        assert total_2 == 3

    @pytest.mark.api
    def test_append_incremental_recounts_on_corrupt_metadata(self, temp_project_dir, monkeypatch):
        """Corrupt metadata should trigger a safe recount fallback."""
        from backend_api.services.tweet_storage import TweetStorage
        from backend_api.utils.project_config import get_project_dir

        job_id = 'job_recount_fallback'
        TweetStorage.start_incremental_collection('test-project-123', job_id, {'mode': 'realtime'})
        TweetStorage.append_tweets_incremental('test-project-123', job_id, [{'id': '1'}])

        project_dir = get_project_dir('test-project-123')
        metadata_path = project_dir / 'tweets' / 'in_progress' / job_id / 'metadata.json'
        metadata_path.write_text('{not-valid-json', encoding='utf-8')

        original_count = TweetStorage._count_jsonl_lines
        called = {'value': False}

        def wrapped_count(path):
            called['value'] = True
            return original_count(path)

        monkeypatch.setattr(TweetStorage, '_count_jsonl_lines', staticmethod(wrapped_count))
        total = TweetStorage.append_tweets_incremental('test-project-123', job_id, [{'id': '2'}])

        assert called['value'] is True
        assert total == 2


class TestProjectBundleExportRegression:
    @pytest.mark.api
    def test_project_bundle_does_not_require_bytesio_getvalue(self, client, temp_project_dir, monkeypatch):
        """Bundle export should stream from BytesIO via send_file, not getvalue()."""
        from backend_api.routes import export as export_routes

        class GuardedBytesIO(io.BytesIO):
            def getvalue(self):
                raise AssertionError('getvalue() should not be called for bundle export')

        monkeypatch.setattr(export_routes.io, 'BytesIO', GuardedBytesIO)

        response = client.get('/api/export/project/test-project-123/bundle')
        assert response.status_code == 200
        assert 'application/zip' in response.content_type
        assert 'attachment' in response.headers.get('Content-Disposition', '')

        archive = zipfile.ZipFile(io.BytesIO(response.data), 'r')
        assert 'README.txt' in archive.namelist()

    @pytest.mark.api
    def test_project_bundle_serializes_manifest_and_domain_compactly(self, client, temp_project_dir):
        """Bundle JSON members should be compact (no pretty-print whitespace/newlines)."""
        project_dir = temp_project_dir
        domain_path = project_dir / 'domain_selection.json'
        domain_payload = {
            'geojson': {
                'type': 'FeatureCollection',
                'features': [],
                'properties': {'x': 1}
            }
        }
        domain_path.write_text(json.dumps(domain_payload, indent=2), encoding='utf-8')

        response = client.get('/api/export/project/test-project-123/bundle')
        assert response.status_code == 200

        with zipfile.ZipFile(io.BytesIO(response.data), 'r') as archive:
            manifest_raw = archive.read('manifest.json').decode('utf-8')
            domain_raw = archive.read('domain/domain_selection.geojson').decode('utf-8')

        assert '\n' not in manifest_raw
        assert '\n' not in domain_raw
        assert json.loads(manifest_raw)['key'] == 'test-project-123'
        assert json.loads(domain_raw)['type'] == 'FeatureCollection'

    @pytest.mark.api
    def test_project_bundle_includes_logs_summary_and_jsonl(self, client, temp_project_dir):
        """Bundle export should include project audit logs and summary artifacts."""
        from backend_api.services.audit_log_service import AuditLogService

        AuditLogService.record_event(
            project_key='test-project-123',
            event={
                'operation': 'tweets.collect_tweets_async',
                'http_method': 'POST',
                'path': '/api/tweets/collect/async',
                'status_code': 200,
                'event_type': 'action',
            },
        )

        response = client.get('/api/export/project/test-project-123/bundle')
        assert response.status_code == 200

        with zipfile.ZipFile(io.BytesIO(response.data), 'r') as archive:
            names = archive.namelist()
            assert 'logs/summary.json' in names
            assert any(name.startswith('logs/audit_') and name.endswith('.jsonl') for name in names)


class TestConfigurationDefaults:
    @pytest.mark.api
    def test_docker_compose_requires_api_key(self):
        """Local docker defaults should require TWITTERAPIIO_KEY."""
        repo_root = Path(__file__).resolve().parents[1]
        compose_text = (repo_root / 'docker' / 'docker-compose.yml').read_text(encoding='utf-8')
        assert 'TWITTERAPIIO_KEY' in compose_text

    @pytest.mark.api
    def test_frontend_nginx_api_proxy_wins_over_static_asset_regex(self):
        """Radar frame URLs end in .png under /api; nginx must proxy them
        instead of serving them from the React static asset root."""
        repo_root = Path(__file__).resolve().parents[1]
        dockerfile = (repo_root / 'docker' / 'Dockerfile.frontend').read_text(encoding='utf-8')
        assert 'location ^~ /api/streaming/' in dockerfile
        assert 'location ^~ /api/' in dockerfile

    @pytest.mark.api
    def test_frontend_csp_allows_external_tweet_video(self):
        """The popup can have a valid MP4 URL and still fail in production if
        nginx's CSP omits media-src (default-src 'self' would block it)."""
        repo_root = Path(__file__).resolve().parents[1]
        dockerfile = (repo_root / 'docker' / 'Dockerfile.frontend').read_text(encoding='utf-8')
        assert "media-src 'self' blob: https:" in dockerfile

    @pytest.mark.api
    def test_docker_archive_and_traefik_network_are_explicit(self):
        """Archive evidence must use /data and Traefik must select its shared
        network when services also join the private app network."""
        repo_root = Path(__file__).resolve().parents[1]
        local_compose = (repo_root / 'docker' / 'docker-compose.yml').read_text(encoding='utf-8')
        ec2_compose = (repo_root / 'docker' / 'docker-compose.ec2.yml').read_text(encoding='utf-8')
        assert 'TWEETMAPPER_ARCHIVE_DIR=/data/archive' in local_compose
        assert 'TWEETMAPPER_ARCHIVE_DIR=/data/archive' in ec2_compose
        assert ec2_compose.count('traefik.docker.network=') == 2

    @pytest.mark.security
    def test_backend_image_keeps_build_tools_out_of_runtime(self):
        """The production image must retain the slim/non-root hardening found
        during the live Docker audit."""
        repo_root = Path(__file__).resolve().parents[1]
        dockerfile = (repo_root / 'docker' / 'Dockerfile.backend').read_text(encoding='utf-8')
        entrypoint = (repo_root / 'docker' / 'docker-entrypoint.backend.sh').read_text(
            encoding='utf-8'
        )
        assert 'FROM python:3.11-slim AS python-builder' in dockerfile
        assert 'COPY --from=python-builder' in dockerfile
        assert 'HOME=/home/appuser' in dockerfile
        assert 'pip uninstall -y setuptools wheel' in dockerfile
        assert 'exec setpriv --reuid=appuser --regid=appuser --init-groups "$@"' in entrypoint
        assert 'chown -R appuser:appuser /data 2>/dev/null || true' not in entrypoint


class TestStorageAndArchiveHardening:
    """Storage and archive hardening regressions:
    direct .kmz zip-bomb guard, fallback-limiter slash syntax, single-read
    domain resolve, streaming reject-after-finalize, archive append durability,
    and the lock-guarded in-progress recovery read.
    """

    DOMAIN_BOUNDS = {'west': -98.0, 'east': -97.0, 'south': 35.0, 'north': 36.0}

    # -- .kmz zip-bomb guard (Medium) ------------------------------------

    def _write_kmz(self, kml_text: str) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
            z.writestr('doc.kml', kml_text)
        return buf.getvalue()

    @pytest.mark.security
    def test_kmz_extraction_rejects_zip_bomb_member(self, tmp_path):
        """A direct .kmz whose member decompresses far past the ratio cap must
        be rejected (returns None) instead of read fully into memory."""
        from backend_api.utils.kml_parser import extract_kmz_content

        # 2 MB of a single byte compresses ~1000x -> ratio well over the cap.
        path = tmp_path / 'bomb.kmz'
        path.write_bytes(self._write_kmz('A' * (2 * 1024 * 1024)))
        assert extract_kmz_content(str(path)) is None

    @pytest.mark.security
    def test_kmz_extraction_accepts_normal_archive(self, tmp_path):
        """A normal, low-ratio .kmz still extracts its KML content."""
        from backend_api.utils.kml_parser import extract_kmz_content

        kml = '<?xml version="1.0"?><kml><Document><name>ok</name></Document></kml>'
        path = tmp_path / 'normal.kmz'
        path.write_bytes(self._write_kmz(kml))
        assert extract_kmz_content(str(path)) == kml

    # -- fallback limiter slash syntax (Low) -----------------------------

    def test_fallback_limiter_parses_slash_and_per_syntax(self):
        from backend_api.extensions import _FallbackLimiter

        lim = _FallbackLimiter()
        # Both decorator styles used across the routes must parse.
        assert lim._parse_limit('60 per minute') is not None
        assert lim._parse_limit('5/minute') is not None
        assert lim._parse_limit('30/minute') is not None
        assert lim._parse_limit('200 per day') is not None
        # Garbage still rejected.
        assert lim._parse_limit('not-a-limit') is None
        # Slash form maps to the correct window.
        max_req, window, _label = lim._parse_limit('5/minute')
        assert (max_req, window) == (5, 60)

    # -- single-read domain resolve (Low) --------------------------------

    @pytest.mark.api
    def test_resolve_project_domain_matches_individual_resolvers(self, app, temp_project_dir):
        from shapely.geometry import Point
        from backend_api.services.domain_service import DomainService
        from backend_api.utils.domain_bounds import (
            resolve_project_domain,
            resolve_project_domain_bounds,
        )

        key = 'test-project-123'
        DomainService.set_domain(key, {
            'geojson': {
                'type': 'FeatureCollection',
                'features': [{
                    'type': 'Feature',
                    'properties': {},
                    'geometry': {
                        'type': 'Polygon',
                        'coordinates': [[
                            [-98.0, 35.0], [-97.0, 35.0], [-97.0, 36.0],
                            [-98.0, 36.0], [-98.0, 35.0],
                        ]],
                    },
                }],
            },
            'selected_layer_keys': [],
            'executed_at': '2026-04-01T00:00:00Z',
        })

        bounds, geometry = resolve_project_domain(key)
        assert bounds == resolve_project_domain_bounds(key)
        assert geometry is not None
        # The combined geometry is a working prepared geometry.
        assert geometry.contains(Point(-97.5, 35.5))
        assert not geometry.contains(Point(-90.0, 35.5))

    # -- streaming reject-after-finalize (Medium) ------------------------

    def _build_session(self, project_key='test-project-123'):
        from unittest.mock import patch
        from backend_api.routes.streaming import _StreamingSession

        storage_config = {
            'project_key': project_key, 'mode': 'realtime',
            'collection_source': 'streaming', 'hashtags': ['tornado'],
            'extra_terms': [], 'min_likes': 0,
        }
        filter_config = {
            'domain_bounds': self.DOMAIN_BOUNDS, 'blocked_users': [],
            'min_likes': 0, 'verified_only': False, 'media_required': False,
            'severe_weather_only': False, 'severe_terms': [],
        }
        with patch('backend_api.routes.streaming.StreamingClient') as mock_cls:
            mock_cls.return_value.is_connected = False
            mock_cls.return_value.is_running = True
            return _StreamingSession(
                project_key=project_key, query='#tornado',
                filter_config=filter_config, storage_config=storage_config,
                api_key='dummy-key',
            )

    def _tweet(self, tid, lon=-97.5, lat=35.5):
        return {
            'id': tid, 'text': f'streaming tweet {tid}',
            'created_at': '2026-04-08T12:00:00Z',
            'author': {'username': 'streamer', 'verified': False},
            'public_metrics': {'like_count': 5, 'retweet_count': 0},
            'geo': {
                'coordinates': {'type': 'Point', 'coordinates': [lon, lat]},
                'coordinate_source': 'exact',
            },
            'location_class': 'exact',
        }

    @pytest.mark.api
    def test_streaming_rejects_tweets_after_finalize_starts(self, app, temp_project_dir):
        session = self._build_session()
        assert session._persistence_enabled is True

        # Normal in-flight tweet is captured.
        session._handle_tweet(self._tweet('t1'))
        assert len(session._filtered_tweets) == 1

        # Once finalization has begun, late tweets must not mutate the snapshot.
        session._finalized = True
        session._handle_tweet(self._tweet('t2'))
        assert len(session._filtered_tweets) == 1

    # -- archive append durability + lock path (Low) ---------------------

    def test_archive_append_writes_all_lines(self, tmp_path):
        from backend_services.twitter_api_io_v2.domain_collector_v2 import _append_to_archive

        archive = tmp_path / 'tornado-alley' / '2026' / '04' / '2026-04-08.jsonl'
        first = [{'id': f't{i}'} for i in range(50)]
        assert _append_to_archive(str(archive), first) is None

        lines = archive.read_text(encoding='utf-8').strip().split('\n')
        assert len(lines) == 50
        assert json.loads(lines[0])['id'] == 't0'
        assert json.loads(lines[-1])['id'] == 't49'

        # A second append continues the same per-day file.
        assert _append_to_archive(str(archive), [{'id': 't50'}]) is None
        lines = archive.read_text(encoding='utf-8').strip().split('\n')
        assert len(lines) == 51

    # -- lock-guarded in-progress recovery read (Low) --------------------

    @pytest.mark.api
    def test_get_in_progress_tweets_reads_under_lock(self, app, temp_project_dir):
        from backend_api.services.tweet_storage import TweetStorage

        key = 'test-project-123'
        job = 'job_lockread1'
        TweetStorage.start_incremental_collection(
            project_key=key, job_id=job, config={'mode': 'archive'}
        )
        TweetStorage.append_tweets_incremental(key, job, [{'id': 'a'}, {'id': 'b'}])

        got = TweetStorage.get_in_progress_tweets(key, job)
        assert [t['id'] for t in got] == ['a', 'b']

    # -- archived warning overlay (Low) ----------------------------------

    @pytest.mark.api
    def test_warning_archive_uses_project_window_and_domain_filter(self, temp_project_dir, monkeypatch):
        from backend_api.services.warning_service import WarningService

        key = 'test-project-123'
        domain = {
            'geojson': {
                'type': 'FeatureCollection',
                'features': [{
                    'type': 'Feature',
                    'properties': {},
                    'geometry': {
                        'type': 'Polygon',
                        'coordinates': [[
                            [-98.9, 35.4], [-98.0, 35.4], [-98.0, 36.4],
                            [-98.9, 36.4], [-98.9, 35.4],
                        ]],
                    },
                }],
            },
            'selected_layer_keys': [],
            'collection_config': {
                'start_time': '2026-04-01T21:51:00Z',
                'end_time': '2026-04-01T21:51:00Z',
            },
        }
        # Legacy executed projects can carry point-in-time warning windows.
        domain['executed_at'] = '2026-04-01T00:00:00Z'
        (temp_project_dir / 'domain_selection.json').write_text(json.dumps(domain), encoding='utf-8')

        seen_params = {}

        def fake_fetch(params):
            seen_params.update(params)
            return """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
<Placemark>
  <name>OUN.SV.W.96 Severe Thunderstorm Warning</name>
  <Style><LineStyle><color>ff000000</color></LineStyle><PolyStyle><color>7d00A5FF</color></PolyStyle></Style>
  <description><![CDATA[
    <p><font color="red"><i>Issued:</i></font> 2026-04-01 21:51 UTC
    <br /><font color="red"><i>Expires:</i></font> 2026-04-01 22:30 UTC
    <br /><font color="red"><i>Status:</i></font> NEW
    <br /><font color="red"><i>Geometry Type:</i></font> P
    <br /><font color="red"><i>Area:</i></font> 1120.08 km^2</p>
  ]]></description>
  <Polygon><outerBoundaryIs><LinearRing><coordinates>-98.33,36.12 -98.23,35.92 -98.55,35.81 -98.65,35.81 -98.33,36.12</coordinates></LinearRing></outerBoundaryIs></Polygon>
</Placemark>
<Placemark>
  <name>OUN.SV.W.96 Severe Thunderstorm Warning</name>
  <Style><LineStyle><color>ff000000</color></LineStyle><PolyStyle><color>7d00A5FF</color></PolyStyle></Style>
  <description><![CDATA[
    <p><font color="red"><i>Issued:</i></font> 2026-04-01 21:51 UTC
    <br /><font color="red"><i>Expires:</i></font> 2026-04-01 22:30 UTC
    <br /><font color="red"><i>Status:</i></font> CON
    <br /><font color="red"><i>Geometry Type:</i></font> C
    <br /><font color="red"><i>Area:</i></font> 2431.30 km^2</p>
  ]]></description>
  <Polygon><outerBoundaryIs><LinearRing><coordinates>-98.4,36.1 -98.2,36.1 -98.2,35.9 -98.4,36.1</coordinates></LinearRing></outerBoundaryIs></Polygon>
</Placemark>
<Placemark>
  <name>LWX.TO.W.3 Tornado Warning</name>
  <Style><LineStyle><color>ff000000</color></LineStyle><PolyStyle><color>7d0000FF</color></PolyStyle></Style>
  <description><![CDATA[
    <p><font color="red"><i>Issued:</i></font> 2026-04-01 21:51 UTC
    <br /><font color="red"><i>Expires:</i></font> 2026-04-01 22:30 UTC
    <br /><font color="red"><i>Status:</i></font> NEW
    <br /><font color="red"><i>Geometry Type:</i></font> P
    <br /><font color="red"><i>Area:</i></font> 10 km^2</p>
  ]]></description>
  <Polygon><outerBoundaryIs><LinearRing><coordinates>-77.3,39.1 -77.1,39.1 -77.1,38.9 -77.3,39.1</coordinates></LinearRing></outerBoundaryIs></Polygon>
</Placemark>
</Document></kml>"""

        WarningService._cache.clear()
        monkeypatch.setattr(WarningService, '_fetch_kml', staticmethod(fake_fetch))

        result = WarningService.get_warnings(key)

        assert seen_params['accept'] == 'kml'
        assert seen_params['timeopt'] == '2'
        assert seen_params['at'] == '2026-04-01T21:51:00Z'
        assert seen_params['limit1'] == '1'
        assert seen_params['phenomena'] == 'TO,SV,FF'
        assert result['count'] == 1
        feature = result['warnings']['features'][0]
        assert feature['properties']['event'] == 'Severe Thunderstorm Warning'
        assert feature['properties']['color'] == '#ffa500'
        assert result['window']['source'] == 'collection_config'
        assert result['window']['mode'] == 'point'

    def test_warning_overlay_no_longer_uses_live_active_alerts(self):
        source = Path('frontend_ui/react-ui/src/components/maps/WeatherOverlay.tsx').read_text(encoding='utf-8')

        assert 'api.weather.gov/alerts/active' not in source
        assert 'warningsAPI.get' in source


class TestSecurityAndResourceBounds:
    """Security and resource-bound regressions: server-side collection-config
    caps, annotation XSS scrub,
    geospatial size limits + defused KML parsing, the project-delete guard,
    audit-actor attribution, SSE/cache/warning/image-annotation bounds, and the
    generic GeoServer layer-name sanitizer. Do not reintroduce these patterns."""

    # --- collection config is capped server-side ------------------------
    @pytest.mark.security
    def test_validate_collection_config_clamps_and_strips_endpoint_path(self, monkeypatch):
        from backend_api.routes import tweets
        from backend_api.config import Config

        monkeypatch.setattr(
            tweets, 'resolve_project_domain_bounds',
            lambda pk, **_kwargs: {'west': -100.0, 'south': 40.0, 'east': -99.0, 'north': 41.0},
        )
        monkeypatch.setattr(tweets, 'resolve_project_domain_geometry', lambda pk, **_kwargs: None)
        monkeypatch.setattr(tweets, 'resolve_project_domain', lambda pk, **kwargs: (tweets.resolve_project_domain_bounds(pk), None))

        err, norm = tweets._validate_collection_config({
            'project_key': 'test-project-123',
            'max_results': 10 ** 9,
            'searches_per_minute': 10 ** 6,
            'archive_window_days': 9999,
            'hours_back': 10 ** 6,
            'endpoint_path': '/twitter/../evil',
            'hashtags': ['x'] * Config.MAX_QUERY_TERMS,
        })
        assert err is None
        assert norm['max_results'] == Config.MAX_TWEET_RESULTS
        assert norm['searches_per_minute'] == Config.MAX_SEARCHES_PER_MINUTE
        assert norm['archive_window_days'] == Config.MAX_ARCHIVE_WINDOW_DAYS
        assert norm['hours_back'] == Config.MAX_HOURS_BACK
        assert 'endpoint_path' not in norm, "endpoint_path must be stripped"
        assert len(norm['hashtags']) == Config.MAX_QUERY_TERMS

    @pytest.mark.security
    def test_validate_collection_config_rejects_oversize_raw_query(self, monkeypatch):
        from backend_api.routes import tweets
        from backend_api.config import Config

        monkeypatch.setattr(
            tweets, 'resolve_project_domain_bounds',
            lambda pk, **_kwargs: {'west': -100.0, 'south': 40.0, 'east': -99.0, 'north': 41.0},
        )
        monkeypatch.setattr(tweets, 'resolve_project_domain_geometry', lambda pk, **_kwargs: None)
        monkeypatch.setattr(tweets, 'resolve_project_domain', lambda pk, **kwargs: (tweets.resolve_project_domain_bounds(pk), None))

        err, norm = tweets._validate_collection_config({
            'project_key': 'test-project-123',
            'query_mode': 'raw',
            'raw_query': 'a' * (Config.MAX_RAW_QUERY_CHARS + 500),
        })
        assert 'cannot exceed' in err
        assert norm is None

    # --- annotation property scrub (defense-in-depth XSS) ---------------
    @pytest.mark.security
    def test_annotation_property_scrub_strips_controls_and_bounds_length(self):
        from backend_api.services.map_service import (
            _scrub_annotation_value, MAX_ANNOTATION_PROPERTY_CHARS,
        )

        clean = _scrub_annotation_value({
            'text': 'hello\x00\x07world',
            'label': 'x' * (MAX_ANNOTATION_PROPERTY_CHARS + 100),
            'nested': {'deep': 'a\x01b'},
            'count': 5,
            'flag': True,
        })
        assert clean['text'] == 'helloworld'
        assert len(clean['label']) == MAX_ANNOTATION_PROPERTY_CHARS
        assert clean['nested']['deep'] == 'ab'
        assert clean['count'] == 5 and clean['flag'] is True

    def test_vector_annotations_persist_scrubbed_properties(self, temp_project_dir):
        from backend_api.services.map_service import MapService

        fc = {
            'type': 'FeatureCollection',
            'features': [{
                'type': 'Feature',
                'geometry': {'type': 'Point', 'coordinates': [-98.0, 35.0]},
                'properties': {'text': 'tornado\x00<img src=x>'},
            }],
        }
        saved = MapService.save_vector_annotations('test-project-123', fc)
        stored_text = saved['features'][0]['properties']['text']
        assert '\x00' not in stored_text  # control char stripped

    # --- geospatial size limits -----------------------------------------
    @pytest.mark.security
    def test_validate_geojson_limits_caps_features_and_depth(self):
        from backend_api.utils.geojson_limits import (
            validate_geojson_limits, GeoJsonLimitError, MAX_GEOJSON_FEATURES,
        )

        ok = {'type': 'FeatureCollection', 'features': [
            {'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [0, 0]}, 'properties': {}},
        ]}
        assert validate_geojson_limits(ok) is ok

        too_many = {
            'type': 'FeatureCollection',
            'features': [{'type': 'Feature', 'geometry': None, 'properties': {}}] * (MAX_GEOJSON_FEATURES + 1),
        }
        with pytest.raises(GeoJsonLimitError):
            validate_geojson_limits(too_many)

        deep = [0.0, 0.0]
        for _ in range(40):
            deep = [deep]
        nested = {'type': 'FeatureCollection', 'features': [
            {'type': 'Feature', 'geometry': {'type': 'Polygon', 'coordinates': deep}, 'properties': {}},
        ]}
        with pytest.raises(GeoJsonLimitError):
            validate_geojson_limits(nested)

    # --- KML parsing is defused against entity expansion ----------------
    @pytest.mark.security
    def test_kml_parser_rejects_entity_expansion(self):
        from backend_api.utils import kml_parser
        from defusedxml.common import EntitiesForbidden

        billion_laughs = (
            '<?xml version="1.0"?>'
            '<!DOCTYPE lolz [<!ENTITY lol "lol">'
            '<!ENTITY lol2 "&lol;&lol;&lol;&lol;">]>'
            '<kml><Placemark><name>&lol2;</name></Placemark></kml>'
        )
        with pytest.raises(EntitiesForbidden):
            kml_parser._safe_xml_fromstring(billion_laughs)

    # --- project delete refuses while work is active --------------------
    @pytest.mark.security
    def test_delete_project_blocked_by_active_job(self, temp_project_dir, monkeypatch):
        from backend_api.services.project_service import (
            ProjectService, ProjectDeletionBlockedError,
        )

        monkeypatch.setattr(
            'backend_api.services.job_service.JobService.get_active_jobs',
            lambda pk, job_type=None: [{'job_id': 'j1', 'status': 'running'}],
        )
        with pytest.raises(ProjectDeletionBlockedError):
            ProjectService.delete_project('test-project-123')
        assert temp_project_dir.exists(), "project must not be deleted while a job is active"

    # --- audit actor ignores the client-controlled XFF header -----------
    @pytest.mark.security
    def test_extract_actor_uses_remote_addr_not_forwarded_for(self, app):
        from backend_api.app import _extract_actor

        with app.test_request_context(
            '/',
            headers={'X-Forwarded-For': '1.2.3.4, 5.6.7.8'},
            environ_base={'REMOTE_ADDR': '10.0.0.9'},
        ):
            from backend_api.services.control_store import current_actor
            assert _extract_actor() == current_actor().id
            assert _extract_actor().startswith('analyst:')
            assert _extract_actor() not in ('1.2.3.4', '5.6.7.8', '10.0.0.9')

    # --- SSE subscriber cap ---------------------------------------------
    def test_streaming_subscriber_cap_refuses_beyond_limit(self, temp_project_dir, monkeypatch):
        import backend_api.routes.streaming as streaming

        class _DummyClient:
            def __init__(self, *a, **k):
                pass

            def start(self):
                pass

            def stop(self):
                pass

            @property
            def is_connected(self):
                return False

        monkeypatch.setattr(streaming, 'StreamingClient', _DummyClient)
        monkeypatch.setattr(streaming, 'MAX_SUBSCRIBERS_PER_SESSION', 2)

        session = streaming._StreamingSession(
            project_key='test-project-123',
            query='q',
            filter_config={'domain_bounds': {}},
            storage_config={'mode': 'realtime'},
            api_key='k',
        )
        session.subscribe()
        session.subscribe()
        with pytest.raises(streaming.StreamingSubscriberLimitError):
            session.subscribe()

    @pytest.mark.api
    def test_subscriber_limit_sse_response_keeps_error_text(
        self, client, monkeypatch
    ):
        """The lazy SSE generator must not close over a cleared exception name."""
        import backend_api.routes.streaming as streaming

        class _FullSession:
            is_running = True

            def subscribe(self):
                raise streaming.StreamingSubscriberLimitError('subscriber limit reached')

        monkeypatch.setitem(streaming._sessions, 'test-project-123', _FullSession())

        response = client.get('/api/streaming/test-project-123/events')

        assert response.status_code == 200
        assert b'subscriber limit reached' in response.data

    # --- in-process caches are bounded ----------------------------------
    @pytest.mark.api
    def test_bounded_cache_evicts_by_size_and_sweeps_by_ttl(self):
        from backend_api.utils.bounded_cache import bounded_cache_put

        c = {}
        for i in range(300):
            bounded_cache_put(c, f'k{i}', i, ttl_seconds=9999, max_entries=256, now=float(i))
        assert len(c) <= 256
        assert 'k299' in c and 'k0' not in c  # oldest evicted

        c2 = {}
        bounded_cache_put(c2, 'a', 1, ttl_seconds=10, max_entries=64, now=0.0)
        bounded_cache_put(c2, 'b', 2, ttl_seconds=10, max_entries=64, now=100.0)
        assert 'a' not in c2 and 'b' in c2  # expired entry swept on write

    # --- warning fetch aborts on an oversized stream --------------------
    @pytest.mark.security
    def test_warning_fetch_aborts_on_oversized_stream(self, monkeypatch):
        from backend_api.services import warning_service
        from backend_api.services.warning_service import WarningService, WarningArchiveError

        monkeypatch.setattr(warning_service, 'MAX_WARNING_RESPONSE_BYTES', 1000)

        class _FakeResp:
            encoding = 'utf-8'

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def raise_for_status(self):
                pass

            def iter_content(self, chunk_size=65536):
                for _ in range(10):
                    yield b'x' * 400  # 4000 bytes total >> 1000 cap

        monkeypatch.setattr(warning_service.requests, 'get', lambda *a, **k: _FakeResp())
        with pytest.raises(WarningArchiveError):
            WarningService._fetch_kml({'q': '1'})

    # --- image annotation returns relative path, not absolute -----------
    @pytest.mark.security
    def test_add_image_annotation_returns_relative_path_only(self, temp_project_dir):
        import base64
        from backend_api.services.map_service import MapService

        png = base64.b64encode(b'\x89PNG\r\n\x1a\n' + b'0' * 64).decode()
        result = MapService.add_annotation('test-project-123', {
            'image_data': png,
            'image_filename': 'shot.png',
            'lat': 35.0,
            'lng': -98.0,
        })
        ann = result['annotation']
        assert ann.get('relative_path') == f"map_images/{ann['id']}.png"
        assert 'image_path' not in ann, "absolute server path must not leak to the client"

    # --- generic /geoserver sanitizes the layer name --------------------
    @pytest.mark.api
    def test_generic_geoserver_route_rejects_unsanitizable_layer_name(self, client):
        resp = client.post('/api/export/geoserver', json={
            'geojson': {'type': 'FeatureCollection', 'features': []},
            'layer_name': '///',
        })
        assert resp.status_code == 400
        body = resp.get_json()
        assert body['success'] is False
