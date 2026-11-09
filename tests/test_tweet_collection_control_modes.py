"""
Tests for user-controlled tweet collection modes and preview behavior.
"""
import copy
import json

import pytest


DOMAIN_BOUNDS = {
    "west": -98.0,
    "east": -97.0,
    "south": 35.0,
    "north": 36.0,
}


def _tweet(tweet_id: str, text: str, likes: int = 0, coords=None):
    payload = {
        "id": tweet_id,
        "text": text,
        "created_at": "2026-03-01T00:00:00Z",
        "author": {"username": "tester", "verified": False},
        "public_metrics": {"like_count": likes, "retweet_count": 0},
        "geo": {},
    }
    if coords is not None:
        payload["geo"] = {
            "coordinates": {"type": "Point", "coordinates": [coords[0], coords[1]]}
        }
    return payload


class TestCollectionConfigValidation:
    @pytest.mark.api
    def test_collect_rejects_blank_raw_query(self, client, temp_project_dir):
        response = client.post(
            "/api/tweets/collect",
            data=json.dumps({
                "config": {
                    "project_key": "test-project-123",
                    "query_mode": "raw",
                    "raw_query": "   ",
                    "domain_bounds": DOMAIN_BOUNDS,
                }
            }),
            content_type="application/json"
        )

        assert response.status_code == 400
        body = response.get_json()
        assert body["success"] is False
        assert "raw_query" in body["error"]

    @pytest.mark.api
    def test_collect_async_rejects_invalid_query_mode(self, client, temp_project_dir):
        response = client.post(
            "/api/tweets/collect/async",
            data=json.dumps({
                "config": {
                    "project_key": "test-project-123",
                    "query_mode": "invalid-mode",
                    "max_results": 10,
                    "domain_bounds": DOMAIN_BOUNDS,
                }
            }),
            content_type="application/json"
        )

        assert response.status_code == 400
        body = response.get_json()
        assert body["success"] is False
        assert "query_mode" in body["error"]

    @pytest.mark.api
    def test_collect_rejects_when_project_has_no_executed_domain(self, client, temp_project_dir):
        response = client.post(
            "/api/tweets/collect",
            data=json.dumps({
                "config": {
                    "project_key": "test-project-123",
                    "query_mode": "guided",
                    "max_results": 5,
                }
            }),
            content_type="application/json"
        )

        assert response.status_code == 400
        body = response.get_json()
        assert body["success"] is False
        assert "executed domain" in body["error"].lower()

    @pytest.mark.api
    def test_collect_accepts_realtime_as_polling_job(self, client, temp_project_dir, monkeypatch):
        """Realtime is always accepted and routed to the polling worker — the
        automatic fallback when the WebSocket is unavailable (no rejection)."""
        from backend_api.services.job_service import JobService
        from backend_api.services.domain_service import DomainService

        # Don't actually spawn the polling worker thread during the test.
        monkeypatch.setattr(JobService, "run_in_background", lambda **kwargs: None)

        DomainService.set_domain("test-project-123", {
            "geojson": {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {},
                        "geometry": {"type": "Point", "coordinates": [-97.5, 35.5]},
                    },
                ],
            },
            "selected_layer_keys": [],
            "executed_at": "2026-03-01T00:00:00Z",
        })

        response = client.post(
            "/api/tweets/collect/async",
            data=json.dumps({
                "config": {
                    "project_key": "test-project-123",
                    "query_mode": "guided",
                    "mode": "realtime",
                    "max_results": 5,
                    "domain_bounds": DOMAIN_BOUNDS,
                }
            }),
            content_type="application/json"
        )

        assert response.status_code == 200
        body = response.get_json()
        assert body["success"] is True
        assert body.get("job_id")

    def test_sync_collect_rejects_realtime_with_async_pointer(self, client, temp_project_dir):
        """The synchronous /collect route rejects realtime (it can't hold a poll
        loop) and points the caller at the async route."""
        from backend_api.services.domain_service import DomainService

        DomainService.set_domain("test-project-123", {
            "geojson": {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {},
                        "geometry": {"type": "Point", "coordinates": [-97.5, 35.5]},
                    },
                ],
            },
            "selected_layer_keys": [],
            "executed_at": "2026-03-01T00:00:00Z",
        })

        response = client.post(
            "/api/tweets/collect",
            data=json.dumps({
                "config": {
                    "project_key": "test-project-123",
                    "query_mode": "guided",
                    "mode": "realtime",
                    "max_results": 5,
                    "domain_bounds": DOMAIN_BOUNDS,
                }
            }),
            content_type="application/json"
        )

        assert response.status_code == 400
        body = response.get_json()
        assert body["success"] is False
        assert "async" in body["error"].lower()

    @pytest.mark.api
    def test_collect_uses_project_domain_bounds_as_source_of_truth(self, client, temp_project_dir, monkeypatch):
        from backend_api.routes import tweets as tweets_routes
        from backend_api.services.domain_service import DomainService

        DomainService.set_domain("test-project-123", {
            "geojson": {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {},
                        "geometry": {"type": "Point", "coordinates": [-97.9, 35.1]},
                    },
                    {
                        "type": "Feature",
                        "properties": {},
                        "geometry": {"type": "Point", "coordinates": [-97.6, 35.4]},
                    },
                ],
            },
            "selected_layer_keys": [],
            "executed_at": "2026-03-01T00:00:00Z",
        })

        captured = {}

        def _fake_collect(cfg, job_id=None):
            captured["config"] = cfg
            return {
                "success": True,
                "tweets": [],
                "raw_tweets": [],
                "counts": {"raw": 0, "filtered": 0},
                "summary": {},
            }

        monkeypatch.setattr(
            tweets_routes.tweet_service.TweetService,
            "collect_tweets",
            staticmethod(_fake_collect),
        )

        response = client.post(
            "/api/tweets/collect",
            data=json.dumps({
                "config": {
                    "project_key": "test-project-123",
                    "query_mode": "guided",
                    "max_results": 5,
                    # Intentionally wrong bounds to verify server-side override.
                    "domain_bounds": {
                        "west": -120.0,
                        "east": -119.0,
                        "south": 20.0,
                        "north": 21.0,
                    },
                }
            }),
            content_type="application/json"
        )

        assert response.status_code == 200
        assert captured["config"]["domain_bounds"] == {
            "west": -97.9,
            "east": -97.6,
            "south": 35.1,
            "north": 35.4,
        }


class TestQueryModes:
    @pytest.mark.api
    def test_raw_query_mode_uses_raw_query_verbatim(self, monkeypatch):
        from backend_services.twitter_api_io_v2 import domain_collector_v2 as collector

        seen_queries = []

        class FakeClient:
            def search_tweets(self, **kwargs):
                seen_queries.append(kwargs.get("query"))
                return []

        monkeypatch.setattr(collector, "TwitterApiIOClient", FakeClient)

        result = collector.collect({
            "mode": "archive",
            "query_mode": "raw",
            "raw_query": 'from:storm_chaser ("damage" OR "hail")',
            "start_time": "2026-03-01T00:00:00Z",
            "end_time": "2026-03-01T01:00:00Z",
            "max_results": 25,
        })

        assert result["success"] is True
        assert result["query_mode"] == "raw"
        assert result["query_used"] == 'from:storm_chaser ("damage" OR "hail")'
        assert seen_queries == ['from:storm_chaser ("damage" OR "hail")']

    @pytest.mark.api
    def test_guided_mode_keeps_query_builder_behavior(self, monkeypatch):
        from backend_services.twitter_api_io_v2 import domain_collector_v2 as collector

        seen_queries = []

        class FakeClient:
            def search_tweets(self, **kwargs):
                seen_queries.append(kwargs.get("query"))
                return []

        monkeypatch.setattr(collector, "TwitterApiIOClient", FakeClient)

        result = collector.collect({
            "mode": "archive",
            "query_mode": "guided",
            "hashtags": ["tornado"],
            "location_keywords": ["Oklahoma"],
            "start_time": "2026-03-01T00:00:00Z",
            "end_time": "2026-03-01T01:00:00Z",
            "max_results": 25,
        })

        assert result["success"] is True
        assert result["query_mode"] == "guided"
        assert "#tornado" in result["query_used"]
        assert "Oklahoma" in result["query_used"]
        assert seen_queries and seen_queries[0] == result["query_used"]


class TestSharedCollectionFilters:
    @pytest.mark.api
    def test_severe_weather_toggle_controls_relevance_filter(self):
        from backend_services.twitter_api_io_v2.domain_collector_v2 import apply_collection_filters

        bounds = {"west": -98.0, "east": -97.0, "south": 35.0, "north": 36.0}
        source = [
            _tweet("n1", "concert tonight downtown", likes=25, coords=(-97.5, 35.5)),
            _tweet("w1", "tornado warning issued now", likes=25, coords=(-97.5, 35.5)),
        ]

        filtered_off, counts_off = apply_collection_filters(
            copy.deepcopy(source),
            {"severe_weather_only": False, "min_likes": 0, "domain_bounds": bounds},
            dedupe=True
        )
        filtered_on, counts_on = apply_collection_filters(
            copy.deepcopy(source),
            {"severe_weather_only": True, "min_likes": 0, "domain_bounds": bounds},
            dedupe=True
        )

        assert len(filtered_off) == 2
        assert counts_off["dropped_non_relevant"] == 0
        assert [t["id"] for t in filtered_on] == ["w1"]
        assert counts_on["dropped_non_relevant"] == 1

    @pytest.mark.api
    def test_domain_bounds_are_enforced_for_coordinate_tweets(self):
        from backend_services.twitter_api_io_v2.domain_collector_v2 import apply_collection_filters

        inside = _tweet("inside", "storm report", likes=20, coords=(-97.5, 35.5))
        outside = _tweet("outside", "storm report", likes=20, coords=(-100.0, 35.5))
        unknown = _tweet("unknown", "storm report no coords", likes=20)

        filtered, counts = apply_collection_filters(
            [inside, outside, unknown],
            {
                "min_likes": 0,
                "severe_weather_only": False,
                "domain_bounds": {
                    "west": -98.0,
                    "east": -97.0,
                    "south": 35.0,
                    "north": 36.0,
                },
            },
            dedupe=True
        )

        kept_ids = {t["id"] for t in filtered}
        assert kept_ids == {"inside"}
        assert counts["dropped_out_of_bounds"] == 1
        assert counts["dropped_no_coordinates"] == 1

    @pytest.mark.api
    def test_polygon_boundary_coordinate_is_in_domain(self):
        pytest.importorskip("shapely")
        from shapely.geometry import Polygon
        from shapely.prepared import prep
        from backend_services.twitter_api_io_v2.domain_collector_v2 import _within_domain

        bounds = {"west": -98.0, "east": -97.0, "south": 35.0, "north": 36.0}
        geometry = prep(Polygon([
            (-98.0, 35.0), (-97.0, 35.0), (-97.0, 36.0),
            (-98.0, 36.0), (-98.0, 35.0),
        ]))

        assert _within_domain(35.5, -98.0, bounds, geometry) is True

    @pytest.mark.api
    def test_missing_bounds_fail_closed_for_coordinate_tweets(self):
        from backend_services.twitter_api_io_v2.domain_collector_v2 import apply_collection_filters

        filtered, counts = apply_collection_filters(
            [_tweet("coord", "storm report", likes=20, coords=(-97.5, 35.5))],
            {"min_likes": 0, "severe_weather_only": False},
            dedupe=True
        )

        assert filtered == []
        assert counts["dropped_out_of_bounds"] == 1


class TestArchiveManifestSchema:
    """
    Manifest entries created by archive (non-streaming) collections must
    carry the same structured fields as streaming entries so the UI can
    distinguish them and render the right Publish buttons.
    """

    @pytest.mark.api
    def test_archive_save_writes_source_archive_to_manifest(
        self, app, temp_project_dir
    ):
        import json
        from backend_api.services.tweet_storage import TweetStorage
        from backend_api.utils.project_config import get_project_dir

        # Save a collection with config that mirrors what tweets.py
        # _validate_collection_config produces (collection_source='archive').
        config = {
            'project_key': 'test-project-123',
            'mode': 'archive',
            'collection_source': 'archive',
            'query_used': '#hail',
            'start_time': '2026-04-01T00:00:00Z',
            'end_time': '2026-04-08T00:00:00Z',
            'hashtags': ['hail'],
        }

        collection_id = TweetStorage.save_collection(
            project_key='test-project-123',
            raw_tweets=[_tweet('a1', 'hail damage', likes=20, coords=(-97.5, 35.5))],
            filtered_tweets=[_tweet('a1', 'hail damage', likes=20, coords=(-97.5, 35.5))],
            config=config,
        )

        manifest_path = get_project_dir('test-project-123') / 'manifest.json'
        manifest = json.loads(manifest_path.read_text())
        entries = manifest.get('tweet_collections') or []
        entry = next((e for e in entries if e['id'] == collection_id), None)
        assert entry is not None
        assert entry['source'] == 'archive'
        assert entry['mode'] == 'archive'
        assert entry['query_used'] == '#hail'
        assert entry['time_range'] == {
            'start': '2026-04-01T00:00:00Z',
            'end': '2026-04-08T00:00:00Z',
        }
        # Not yet published — geoserver block is None until the user clicks
        # the per-collection Publish button.
        assert entry['geoserver'] is None

    @pytest.mark.api
    def test_archive_save_infers_source_from_mode_when_collection_source_missing(
        self, app, temp_project_dir
    ):
        """
        Old saved configs that didn't tag collection_source must still
        produce 'archive' as the inferred source so the UI badge stays
        consistent. This is the back-compat path for collections written
        before the streaming/manifest refactor.
        """
        import json
        from backend_api.services.tweet_storage import TweetStorage
        from backend_api.utils.project_config import get_project_dir

        config = {
            'project_key': 'test-project-123',
            'mode': 'archive',
            # collection_source intentionally absent
            'hashtags': ['fire'],
        }
        collection_id = TweetStorage.save_collection(
            project_key='test-project-123',
            raw_tweets=[_tweet('b1', 'wildfire', likes=15, coords=(-97.5, 35.5))],
            filtered_tweets=[_tweet('b1', 'wildfire', likes=15, coords=(-97.5, 35.5))],
            config=config,
        )

        manifest_path = get_project_dir('test-project-123') / 'manifest.json'
        manifest = json.loads(manifest_path.read_text())
        entry = next(
            e for e in manifest['tweet_collections'] if e['id'] == collection_id
        )
        assert entry['source'] == 'archive'

    @pytest.mark.api
    def test_collect_route_normalizes_collection_source(
        self, client, temp_project_dir, monkeypatch
    ):
        """
        End-to-end check: hitting /tweets/collect with no explicit
        collection_source must produce a manifest entry tagged 'archive'
        because _validate_collection_config injects the tag.
        """
        import json
        from backend_api.routes import tweets as tweets_routes
        from backend_api.services.domain_service import DomainService
        from backend_api.utils.project_config import get_project_dir

        DomainService.set_domain('test-project-123', {
            'geojson': {
                'type': 'FeatureCollection',
                'features': [
                    {
                        'type': 'Feature',
                        'properties': {},
                        'geometry': {'type': 'Point', 'coordinates': [-97.5, 35.5]},
                    },
                ],
            },
            'selected_layer_keys': [],
            'executed_at': '2026-04-08T00:00:00Z',
        })

        captured_config = {}

        def _fake_collect(cfg, job_id=None):
            captured_config.update(cfg)
            return {
                'success': True,
                'tweets': [_tweet('inside', 'storm', likes=20, coords=(-97.5, 35.5))],
                'raw_tweets': [_tweet('inside', 'storm', likes=20, coords=(-97.5, 35.5))],
                'counts': {'raw': 1, 'filtered': 1},
                'summary': {},
            }

        monkeypatch.setattr(
            tweets_routes.tweet_service.TweetService,
            'collect_tweets',
            staticmethod(_fake_collect),
        )

        response = client.post(
            '/api/tweets/collect',
            data=json.dumps({
                'config': {
                    'project_key': 'test-project-123',
                    'query_mode': 'guided',
                    'hashtags': ['storm'],
                    'max_results': 5,
                }
            }),
            content_type='application/json',
        )

        assert response.status_code == 200
        assert captured_config.get('collection_source') == 'archive'

        # And the saved manifest entry reflects it.
        manifest_path = get_project_dir('test-project-123') / 'manifest.json'
        manifest = json.loads(manifest_path.read_text())
        entries = manifest.get('tweet_collections') or []
        assert any(e.get('source') == 'archive' for e in entries)


class TestActiveJobPreviewEndpoint:
    """Job preview endpoint exposes filtered in-progress tweets for any active
    archive collection job (used by the UI to peek at what's been collected
    so far without having to wait for the job to finalize)."""

    @pytest.mark.api
    def test_preview_returns_filtered_partial_tweets_and_counts(self, client, temp_project_dir):
        from backend_api.services.job_service import JobService, JobType, JobStatus
        from backend_api.services.tweet_storage import TweetStorage

        config = {
            "project_key": "test-project-123",
            "query_mode": "guided",
            "severe_weather_only": False,
            "min_likes": 10,
            "domain_bounds": {
                "west": -98.0,
                "east": -97.0,
                "south": 35.0,
                "north": 36.0,
            },
        }

        job = JobService.create_job("test-project-123", JobType.TWEET_COLLECTION, config)
        job_id = job["job_id"]
        JobService.update_job_status("test-project-123", job_id, JobStatus.RUNNING)

        TweetStorage.start_incremental_collection("test-project-123", job_id, config)
        TweetStorage.append_tweets_incremental("test-project-123", job_id, [
            _tweet("inside-pass", "hail damage reported", likes=20, coords=(-97.5, 35.5)),
            _tweet("outside-drop", "hail damage reported", likes=20, coords=(-100.0, 35.5)),
            _tweet("likes-drop", "hail damage reported", likes=1, coords=(-97.5, 35.5)),
        ])

        response = client.get(f"/api/jobs/test-project-123/{job_id}/preview?limit=5")
        assert response.status_code == 200

        body = response.get_json()
        assert body["success"] is True
        assert body["status"] == "running"
        assert [t["id"] for t in body["tweets"]] == ["inside-pass"]
        assert body["counts"]["raw"] == 3
        assert body["counts"]["filtered"] == 1
        assert body["counts"]["preview"] == 1
        assert body["counts"]["dropped_out_of_bounds"] == 1
        assert body["counts"]["dropped_likes"] == 1

    @pytest.mark.api
    def test_preview_rejects_non_active_jobs(self, client, temp_project_dir):
        from backend_api.services.job_service import JobService, JobType, JobStatus

        job = JobService.create_job("test-project-123", JobType.TWEET_COLLECTION, {"query_mode": "guided"})
        job_id = job["job_id"]
        JobService.update_job_status("test-project-123", job_id, JobStatus.COMPLETED, result={"success": True})

        response = client.get(f"/api/jobs/test-project-123/{job_id}/preview")
        assert response.status_code == 409
        body = response.get_json()
        assert body["success"] is False
        assert body["status"] == "completed"
