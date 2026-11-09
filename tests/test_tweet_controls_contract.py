"""
Backend contract tests for TweetControls-driven workflows.
"""
import json

import pytest


def _tweet(tweet_id: str, lon: float = -97.5, lat: float = 35.5, media=None):
    payload = {
        'id': tweet_id,
        'text': f'tweet {tweet_id}',
        'created_at': '2026-03-02T18:00:00Z',
        'author': {'username': 'tester'},
        'public_metrics': {'like_count': 1, 'retweet_count': 0},
        'geo': {'coordinates': {'type': 'Point', 'coordinates': [lon, lat]}},
        'location_class': 'exact',
    }
    if media is not None:
        payload['media'] = media
    return payload


DOMAIN_BOUNDS = {
    'west': -98.0,
    'east': -97.0,
    'south': 35.0,
    'north': 36.0,
}


def _seed_executed_domain(project_key: str = 'test-project-123'):
    from backend_api.services.domain_service import DomainService

    DomainService.set_domain(project_key, {
        'geojson': {
            'type': 'FeatureCollection',
            'features': [
                {
                    'type': 'Feature',
                    'properties': {},
                    'geometry': {'type': 'Point', 'coordinates': [-97.5, 35.5]},
                }
            ],
        },
        'selected_layer_keys': [],
        'executed_at': '2026-03-01T00:00:00Z',
    })


class TestSyncCollectPersistence:
    @pytest.mark.api
    def test_collect_route_skips_resave_when_service_returns_collection_id(self, client, temp_project_dir, monkeypatch):
        """If TweetService already persisted, route must not save another collection."""
        from backend_api.routes import tweets as tweets_routes
        _seed_executed_domain()

        result = {
            'success': True,
            'tweets': [_tweet('a1')],
            'raw_tweets': [_tweet('a1')],
            'counts': {'raw': 1, 'filtered': 1},
            'summary': {'total': 1},
            'collection_id': 'col_service_saved',
            'partial': False,
        }

        monkeypatch.setattr(
            tweets_routes.tweet_service.TweetService,
            'collect_tweets',
            staticmethod(lambda _cfg, job_id=None: result),
        )

        def _unexpected_save(*_args, **_kwargs):
            raise AssertionError('Route should not call TweetStorage.save_collection when collection_id already exists')

        monkeypatch.setattr(tweets_routes.TweetStorage, 'save_collection', staticmethod(_unexpected_save))

        response = client.post(
            '/api/tweets/collect',
            data=json.dumps({
                'config': {
                    'project_key': 'test-project-123',
                    'mode': 'archive',
                    'domain_bounds': DOMAIN_BOUNDS,
                }
            }),
            content_type='application/json'
        )

        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert data['collection_id'] == 'col_service_saved'
        assert data['counts'] == {'raw': 1, 'filtered': 1}

    @pytest.mark.api
    def test_collect_route_saves_once_when_service_returns_no_collection_id(self, client, temp_project_dir, monkeypatch):
        """When service does not persist, route should save exactly once."""
        from backend_api.routes import tweets as tweets_routes
        _seed_executed_domain()

        result = {
            'success': True,
            'tweets': [_tweet('b1')],
            'raw_tweets': [_tweet('b1')],
            'counts': {'raw': 1, 'filtered': 1},
            'summary': {'total': 1},
            'partial': False,
        }

        monkeypatch.setattr(
            tweets_routes.tweet_service.TweetService,
            'collect_tweets',
            staticmethod(lambda _cfg, job_id=None: result),
        )

        calls = {'count': 0}

        def _save_once(*_args, **_kwargs):
            calls['count'] += 1
            return 'col_route_saved'

        monkeypatch.setattr(tweets_routes.TweetStorage, 'save_collection', staticmethod(_save_once))

        response = client.post(
            '/api/tweets/collect',
            data=json.dumps({
                'config': {
                    'project_key': 'test-project-123',
                    'mode': 'archive',
                    'domain_bounds': DOMAIN_BOUNDS,
                }
            }),
            content_type='application/json'
        )

        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert data['collection_id'] == 'col_route_saved'
        assert calls['count'] == 1

    @pytest.mark.api
    def test_collect_route_does_not_duplicate_manifest_collection_entries(self, client, temp_project_dir, monkeypatch):
        """End-to-end sync collect should create one manifest collection entry."""
        from backend_api.services import tweet_service
        _seed_executed_domain()

        monkeypatch.setattr(
            tweet_service,
            'collect',
            lambda _cfg, _on_batch=None, _cancel_check=None: {
                'success': True,
                'tweets': [_tweet('c1')],
                'raw_tweets': [_tweet('c1')],
                'counts': {'raw': 1, 'filtered': 1},
                'summary': {'total': 1},
            },
        )

        response = client.post(
            '/api/tweets/collect',
            data=json.dumps({
                'config': {
                    'project_key': 'test-project-123',
                    'mode': 'archive',
                    'max_results': 5,
                    'domain_bounds': DOMAIN_BOUNDS,
                }
            }),
            content_type='application/json'
        )

        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert data.get('collection_id')

        manifest_path = temp_project_dir / 'manifest.json'
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        assert len(manifest.get('tweet_collections', [])) == 1
        assert manifest.get('active_collection_id') == data['collection_id']


class TestTweetControlsCollectionFlow:
    @pytest.mark.api
    def test_activate_collection_switches_active_and_get_all_uses_new_active(self, client, temp_project_dir):
        """Collection activation should drive default tweet reads used by controls/map."""
        from backend_api.services.tweet_storage import TweetStorage

        col1 = TweetStorage.save_collection(
            'test-project-123',
            raw_tweets=[_tweet('raw-1'), _tweet('filtered-1')],
            filtered_tweets=[_tweet('filtered-1')],
            config={'mode': 'archive'}
        )
        col2 = TweetStorage.save_collection(
            'test-project-123',
            raw_tweets=[_tweet('raw-2'), _tweet('filtered-2')],
            filtered_tweets=[_tweet('filtered-2')],
            config={'mode': 'archive'}
        )

        # Most recent collection is active by default.
        list_resp = client.get('/api/tweets/test-project-123/collections')
        assert list_resp.status_code == 200
        assert list_resp.get_json()['active_collection_id'] == col2

        activate_resp = client.post(f'/api/tweets/test-project-123/collections/{col1}/activate')
        assert activate_resp.status_code == 200
        assert activate_resp.get_json()['active_collection_id'] == col1

        # No collection_id => should load from active collection (col1).
        tweets_resp = client.get('/api/tweets/test-project-123?all=true')
        assert tweets_resp.status_code == 200
        body = tweets_resp.get_json()
        assert body['collection_id'] == col1
        assert len(body['tweets']) == 1
        assert body['tweets'][0]['id'] == 'filtered-1'

    @pytest.mark.api
    def test_get_all_tweets_preserves_media_for_popups(self, client, temp_project_dir):
        """Tweet payload returned to UI should include media metadata for photo/video popup rendering."""
        from backend_api.services.tweet_storage import TweetStorage

        media_tweet = _tweet(
            'media-1',
            media=[
                {'type': 'photo', 'url': 'https://example.com/p.jpg'},
                {'type': 'video', 'url': 'https://example.com/v.mp4'},
            ]
        )

        collection_id = TweetStorage.save_collection(
            'test-project-123',
            raw_tweets=[media_tweet],
            filtered_tweets=[media_tweet],
            config={'mode': 'archive'}
        )

        response = client.get(f'/api/tweets/test-project-123?all=true&collection_id={collection_id}')
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert data['count'] == 1
        assert data['tweets'][0]['media'][0]['type'] == 'photo'
        assert data['tweets'][0]['media'][1]['type'] == 'video'

    @pytest.mark.api
    def test_filtered_reads_reclip_to_current_domain_but_raw_evidence_is_unchanged(
        self, client, temp_project_dir
    ):
        """A re-executed domain must immediately constrain old collections."""
        from backend_api.services.domain_service import DomainService
        from backend_api.services.tweet_storage import TweetStorage

        DomainService.set_domain('test-project-123', {
            'geojson': {
                'type': 'FeatureCollection',
                'features': [{
                    'type': 'Feature',
                    'properties': {},
                    'geometry': {'type': 'Polygon', 'coordinates': [[
                        [-98.0, 35.0], [-97.0, 35.0], [-97.0, 36.0],
                        [-98.0, 36.0], [-98.0, 35.0],
                    ]]},
                }],
            },
            'selected_layer_keys': [],
            'executed_at': '2026-03-01T00:00:00Z',
        })
        tweets = [
            _tweet('outside', lon=-96.0),
            _tweet('inside-1', lon=-97.5),
            _tweet('boundary', lon=-98.0),
        ]
        collection_id = TweetStorage.save_collection(
            'test-project-123', raw_tweets=tweets, filtered_tweets=tweets, config={'mode': 'archive'}
        )

        filtered = client.get(
            f'/api/tweets/test-project-123?all=true&collection_id={collection_id}&type=filtered'
        ).get_json()
        assert [tweet['id'] for tweet in filtered['tweets']] == ['inside-1', 'boundary']

        page = client.get(
            f'/api/tweets/test-project-123?collection_id={collection_id}&type=filtered&per_page=1&page=2'
        ).get_json()
        assert [tweet['id'] for tweet in page['tweets']] == ['boundary']
        assert page['pagination']['total'] == 2
        assert page['pagination']['total_pages'] == 2

        raw = client.get(
            f'/api/tweets/test-project-123?all=true&collection_id={collection_id}&type=raw'
        ).get_json()
        assert [tweet['id'] for tweet in raw['tweets']] == ['outside', 'inside-1', 'boundary']

    @pytest.mark.api
    def test_collect_async_returns_conflict_when_collection_already_running(self, client, temp_project_dir):
        """TweetControls should receive a 409 with active_job_id if a collection is already running."""
        from backend_api.services.job_service import JobService, JobType, JobStatus
        _seed_executed_domain()

        running_job = JobService.create_job(
            'test-project-123',
            JobType.TWEET_COLLECTION,
            {'mode': 'archive', 'domain_bounds': DOMAIN_BOUNDS}
        )
        JobService.update_job_status('test-project-123', running_job['job_id'], JobStatus.RUNNING)

        response = client.post(
            '/api/tweets/collect/async',
            data=json.dumps({
                'config': {
                    'project_key': 'test-project-123',
                    'mode': 'archive',
                    'domain_bounds': DOMAIN_BOUNDS,
                }
            }),
            content_type='application/json'
        )

        assert response.status_code == 409
        payload = response.get_json()
        assert payload['success'] is False
        assert payload['active_job_id'] == running_job['job_id']
