"""Behavioral regressions found during the maintainer handoff sweep."""
import base64
import io
import json
import threading
import zipfile

import pytest

from backend_api.services.domain_service import DomainService
from backend_api.services.job_service import JobService, JobStatus, JobType
from backend_api.services.map_service import MapService
from backend_api.services.tweet_storage import TweetStorage


PROJECT = 'test-project-123'


def _domain():
    DomainService.set_domain(PROJECT, {
        'geojson': {'type': 'FeatureCollection', 'features': [{
            'type': 'Feature', 'properties': {}, 'geometry': {
                'type': 'Polygon',
                'coordinates': [[[-98, 35], [-97, 35], [-97, 36], [-98, 36], [-98, 35]]],
            },
        }]},
        'executed_at': '2026-11-08T00:00:00Z',
    })


def _tweet(tweet_id='one', **overrides):
    return {
        'id': tweet_id, 'text': 'Storm damage', 'location_class': 'exact',
        'author': {'username': 'weather', 'verified': True},
        'public_metrics': {'like_count': 20},
        'media': [{'type': 'photo'}],
        'geo': {'coordinates': {'type': 'Point', 'coordinates': [-97.5, 35.5]}},
        **overrides,
    }


@pytest.mark.parametrize('buffered', [True, False])
def test_bundle_removes_temporary_archive_on_complete_or_aborted_download(
    client, temp_project_dir, monkeypatch, tmp_path, buffered,
):
    import backend_api.routes.export as export
    original = export.tempfile.NamedTemporaryFile

    def temporary_archive(*args, **kwargs):
        return original(*args, **{**kwargs, 'dir': tmp_path})

    monkeypatch.setattr(export.tempfile, 'NamedTemporaryFile', temporary_archive)
    response = client.get(f'/api/export/project/{PROJECT}/bundle', buffered=buffered)
    assert response.status_code == 200
    if buffered:
        assert zipfile.is_zipfile(io.BytesIO(response.data))
    # Closing a partially consumed WSGI response must release the archive too.
    response.close()
    assert list(tmp_path.glob('tm_bundle_*.zip')) == []


@pytest.mark.parametrize('service_saves', [True, False])
def test_sync_polygon_collection_returns_json_and_persists(
    client, temp_project_dir, monkeypatch, service_saves,
):
    import backend_api.routes.tweets as routes
    _domain()
    tweet = _tweet()

    def collect(config, job_id=None):
        assert config['domain_geometry'].covers(__import__('shapely').Point(-97.5, 35.5))
        result = {'success': True, 'raw_tweets': [tweet], 'tweets': [tweet]}
        if service_saves:
            result['collection_id'] = TweetStorage.save_collection(PROJECT, [tweet], [tweet], {})
        return result

    monkeypatch.setattr(routes.tweet_service.TweetService, 'collect_tweets', collect)
    response = client.post('/api/tweets/collect', json={'config': {'project_key': PROJECT}})
    assert response.status_code == 200
    payload = response.get_json()
    assert payload['success'] is True
    assert 'domain_geometry' not in payload['config']
    assert TweetStorage.get_collection_tweets(PROJECT, payload['collection_id']) == [tweet]


def test_cancelled_worker_blocks_deletion_and_replacement_until_it_exits(
    client, temp_project_dir, monkeypatch,
):
    import backend_api.services.tweet_service as service
    from backend_api.services.job_service import _running_jobs
    _domain()
    entered = threading.Event()
    release = threading.Event()

    def collect(config, on_batch, cancel_check):
        entered.set()
        assert release.wait(5)
        tweet = _tweet()
        on_batch([tweet], 1)
        return {'tweets': [tweet], 'raw_tweets': [tweet]}

    monkeypatch.setattr(service, 'collect', collect)
    response = client.post('/api/tweets/collect/async', json={'config': {'project_key': PROJECT}})
    assert response.status_code == 200
    job_id = response.get_json()['job_id']
    worker = _running_jobs[job_id]
    try:
        assert entered.wait(5)
        assert client.post(f'/api/jobs/{PROJECT}/{job_id}/cancel').status_code == 200
        assert worker.is_alive()
        assert client.delete(f'/api/projects/{PROJECT}').status_code == 409
        replacement = client.post('/api/tweets/collect/async', json={'config': {'project_key': PROJECT}})
        assert replacement.status_code == 409
    finally:
        release.set()
        worker.join(5)
    assert not worker.is_alive()
    assert client.delete(f'/api/projects/{PROJECT}').status_code == 200
    assert not temp_project_dir.exists()


def test_active_job_guard_scans_beyond_latest_fifty_jobs(temp_project_dir):
    active = JobService.create_job(PROJECT, JobType.TWEET_COLLECTION, {})
    for _ in range(51):
        job = JobService.create_job(PROJECT, JobType.DAMAGE_SYNC, {})
        JobService.update_job_status(PROJECT, job['job_id'], JobStatus.COMPLETED)
    assert [job['job_id'] for job in JobService.get_active_jobs(PROJECT)] == [active['job_id']]


@pytest.mark.parametrize('delete_first', [False, True])
def test_cancelled_pending_job_never_launches_or_recreates_deleted_project(
    client, temp_project_dir, delete_first,
):
    from unittest.mock import Mock
    from backend_api.services.job_service import _running_jobs
    job, _ = JobService.create_job_if_none_active(PROJECT, JobType.TWEET_COLLECTION, {})
    job_id = job['job_id']
    assert client.post(f'/api/jobs/{PROJECT}/{job_id}/cancel').status_code == 200
    target = Mock()
    if delete_first:
        assert client.delete(f'/api/projects/{PROJECT}').status_code == 200
        JobService.run_in_background(PROJECT, job_id, target)
        assert not temp_project_dir.exists()
    else:
        JobService.run_in_background(PROJECT, job_id, target)
        assert JobService.get_job(PROJECT, job_id)['status'] == 'cancelled'
    target.assert_not_called()
    assert job_id not in _running_jobs


def test_cancel_between_worker_registration_and_start_is_not_reset(temp_project_dir, monkeypatch):
    from unittest.mock import Mock
    from backend_api.services.job_service import _running_jobs
    job, _ = JobService.create_job_if_none_active(PROJECT, JobType.TWEET_COLLECTION, {})
    job_id = job['job_id']
    original_start = threading.Thread.start
    workers = []

    def cancel_then_start(thread):
        assert _running_jobs[job_id] is thread
        JobService.cancel_job(PROJECT, job_id)
        workers.append(thread)
        original_start(thread)

    monkeypatch.setattr(threading.Thread, 'start', cancel_then_start)
    target = Mock()
    JobService._run_immediate(PROJECT, job_id, target)
    workers[0].join(5)
    assert not workers[0].is_alive()
    target.assert_not_called()
    assert JobService.get_job(PROJECT, job_id)['status'] == 'cancelled'


def test_domain_promotes_every_multiline_outline_when_no_polygon_exists():
    from shapely.geometry import Point
    from backend_api.utils.domain_bounds import build_domain_geometry
    geometry = build_domain_geometry({'type': 'FeatureCollection', 'features': [{
        'type': 'Feature', 'geometry': {'type': 'MultiLineString', 'coordinates': [
            [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]],
            [[3, 0], [4, 0], [4, 1], [3, 1], [3, 0]],
        ]},
    }]})
    assert geometry.covers(Point(0.5, 0.5))
    assert geometry.covers(Point(3.5, 0.5))
    assert not geometry.covers(Point(2, 0.5))


def test_domain_polygon_hole_wins_over_kml_exterior_outline():
    from shapely.geometry import Point
    from backend_api.utils.domain_bounds import build_domain_geometry
    outer = [[0, 0], [4, 0], [4, 4], [0, 4], [0, 0]]
    hole = [[1, 1], [3, 1], [3, 3], [1, 3], [1, 1]]
    geometry = build_domain_geometry({'type': 'FeatureCollection', 'features': [{
        'type': 'Feature', 'geometry': {'type': 'GeometryCollection', 'geometries': [
            {'type': 'Polygon', 'coordinates': [outer, hole]},
            {'type': 'LineString', 'coordinates': outer},
        ]},
    }]})
    assert geometry.covers(Point(0.5, 0.5))
    assert not geometry.covers(Point(2, 2))


def test_background_collection_keeps_manifest_and_index_active_ids_consistent(temp_project_dir):
    first = TweetStorage.save_collection(PROJECT, [_tweet()], [_tweet()], {})
    second = TweetStorage.save_collection(PROJECT, [_tweet('two')], [_tweet('two')], {}, set_active=False)
    assert first != second
    assert TweetStorage.get_active_collection(PROJECT) == first
    manifest = json.loads((temp_project_dir / 'manifest.json').read_text())
    assert manifest['active_collection_id'] == first


def test_image_annotations_keep_distinct_images_and_rollback_failed_metadata(temp_project_dir, monkeypatch):
    import backend_api.services.map_service as service

    def add(content):
        return MapService.add_annotation(PROJECT, {
            'image_data': base64.b64encode(content).decode(), 'image_filename': 'evidence.png',
        })['annotation']

    first = add(b'FIRST')
    second = add(b'SECOND')
    assert first['id'] != second['id']
    assert (temp_project_dir / first['relative_path']).read_bytes() == b'FIRST'
    assert (temp_project_dir / second['relative_path']).read_bytes() == b'SECOND'
    original_paths = set((temp_project_dir / 'map_images').iterdir())

    def fail_write(*args):
        raise OSError('metadata storage unavailable')

    monkeypatch.setattr(service, 'atomic_json_write', fail_write)
    with pytest.raises(Exception, match='metadata storage unavailable'):
        add(b'FAILED')
    assert set((temp_project_dir / 'map_images').iterdir()) == original_paths


@pytest.mark.parametrize('threads,requested,expected', [(8, 16, 4), (8, 2, 2), (4, 16, 0), (1, 16, 0)])
def test_sse_capacity_reserves_request_threads(monkeypatch, threads, requested, expected):
    from backend_api.routes.streaming import _subscriber_capacity
    monkeypatch.setenv('GUNICORN_THREADS', str(threads))
    monkeypatch.setenv('STREAMING_MAX_SUBSCRIBERS_PER_SESSION', str(requested))
    assert _subscriber_capacity() == expected


def test_saved_view_filters_apply_to_reloaded_map_and_bundle_without_changing_evidence(
    client, temp_project_dir,
):
    _domain()
    matching = _tweet('matching', author={'username': 'Target', 'verified': True}, text='Other text')
    tweets = [
        matching,
        _tweet('unverified', author={'username': 'target', 'verified': False}),
        _tweet('video', author={'username': 'target', 'verified': True}, media=[{'type': 'video'}]),
        _tweet('wrong-keyword'),
    ]
    collection_id = TweetStorage.save_collection(PROJECT, tweets, tweets, {})
    filters = {
        'min_likes': 10, 'location_class': ['exact'], 'show_media_only': True,
        'photos_only': True, 'videos_only': False, 'verified_only': True,
        'keyword': ' TARGET ', 'sort_by': 'likes_desc',
    }
    response = client.post('/api/maps/save-state', json={
        'project_key': PROJECT, 'collection_id': collection_id,
        'display_filters': filters, 'tweets_visible': True,
    })
    assert response.status_code == 200
    assert response.get_json()['state']['display_filters'] == filters
    loaded = client.get(f'/api/maps/map_saved?project_key={PROJECT}').get_json()['map']
    assert [feature['properties']['tweet_id'] for feature in loaded['geojson']['features']] == ['matching']
    response = client.get(f'/api/export/project/{PROJECT}/bundle', buffered=True)
    try:
        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            visible = json.loads(archive.read('map/visible_tweets.geojson'))
            assert [feature['properties']['id'] for feature in visible['features']] == ['matching']
            raw_path = f'tweets/collections/{collection_id}/raw.jsonl'
            assert len(archive.read(raw_path).splitlines()) == len(tweets)
    finally:
        response.close()


def test_saved_view_can_hide_all_locations_or_all_tweets(temp_project_dir):
    from backend_api.routes.export import _combined_tweets_dat_geojson
    from backend_api.services.map_service import _apply_display_filters
    assert _apply_display_filters([_tweet()], {'location_class': []}) == []
    TweetStorage.save_collection(PROJECT, [_tweet()], [_tweet()], {})
    MapService.save_state(PROJECT, tweets_visible=False)
    assert _combined_tweets_dat_geojson(PROJECT, {'layers': {}})['features'] == []


@pytest.mark.parametrize('filters', [
    {'min_likes': '100'}, {'verified_only': 'false'}, {'keyword': []},
    {'location_class': ['wrong']}, {'photos_only': 1}, {'sort_by': 'wrong'},
])
def test_save_map_rejects_invalid_filters(client, temp_project_dir, filters):
    response = client.post('/api/maps/save-state', json={'project_key': PROJECT, 'display_filters': filters})
    assert response.status_code == 400
