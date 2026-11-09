"""Collection orchestration, retry, quota and durable delivery contracts."""
import threading
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from backend_api.services.domain_service import DomainService
from backend_api.services.job_service import JobService, JobType
from backend_api.services.tweet_storage import TweetStorage

PROJECT = 'test-project-123'
BOUNDS = {'west': -98, 'south': 35, 'east': -97, 'north': 36}


def tweet(tid):
    return {'id': tid, 'text': 'hail storm', 'author': {'username': 'audit', 'verified': True},
            'public_metrics': {'like_count': 10}, 'location_class': 'exact',
            'geo': {'coordinates': {'type': 'Point', 'coordinates': [-97.5, 35.5]}}}


def execute():
    fc = {'type': 'FeatureCollection', 'features': [{'type': 'Feature', 'properties': {},
          'geometry': {'type': 'Polygon', 'coordinates': [[[-98, 35], [-97, 35], [-97, 36], [-98, 36], [-98, 35]]]}}]}
    DomainService.export_domain(fc, project_key=PROJECT)


@pytest.mark.parametrize('config,part', [
    ({'mode': 'unknown'}, 'mode'), ({'max_results': 'garbage'}, 'integer'),
    ({'max_results': float('inf')}, 'integer'), ({'max_results': True}, 'integer'),
    ({'verified_only': 'false'}, 'boolean'), ({'hashtags': 'hail'}, 'array'),
    ({'start_time': 'bad'}, 'timestamp'), ({'start_time': '2024-01-02', 'end_time': '2024-01-01'}, 'after'),
    ({'start_time': '2024-01-01', 'end_time': '2024-03-01'}, 'exceed'),
    ({'end_time': '2024-01-01'}, 'start_time'),
    ({'start_time': '2099-01-01'}, 'future'),
    ({'mode': 'realtime', 'end_time': '2024-01-01'}, 'future'),
    ({'mode': 'realtime', 'start_time': '2099-01-01'}, 'future'),
])
def test_invalid_collection_controls_fail_before_network(client, temp_project_dir, config, part):
    execute()
    response = client.post('/api/tweets/collect/async', json={'config': {'project_key': PROJECT, **config}})
    assert response.status_code == 400
    assert part in response.get_json()['error']


def test_point_domain_cannot_receive_client_supplied_geometry(temp_project_dir):
    from backend_api.routes.tweets import _validate_collection_config
    DomainService.export_domain({'type': 'FeatureCollection', 'features': [{'type': 'Feature',
                               'properties': {}, 'geometry': {'type': 'Point', 'coordinates': [-97.5, 35.5]}}]}, project_key=PROJECT)
    error, config = _validate_collection_config({'project_key': PROJECT, 'domain_geometry': 'untrusted'})
    assert error is None
    assert 'domain_geometry' not in config


def test_sync_collection_shares_async_concurrency_and_cancellation_guards(client, temp_project_dir, monkeypatch):
    import backend_api.services.tweet_service as service
    execute()
    entered, release = threading.Event(), threading.Event()
    results = []

    def collect(config, job_id=None):
        entered.set()
        assert release.wait(5)
        return {'success': True, 'tweets': [tweet('one')], 'raw_tweets': [tweet('one')]}

    monkeypatch.setattr(service.TweetService, 'collect_tweets', collect)
    worker = threading.Thread(target=lambda: results.append(client.post('/api/tweets/collect', json={'config': {'project_key': PROJECT}})))
    worker.start()
    try:
        assert entered.wait(5)
        other = client.application.test_client()
        other.set_cookie("session",client.get_cookie("session").value)
        state=other.get(f"/api/team/projects/{PROJECT}/state").get_json()
        headers={"If-Match":str(state["revision"]),"X-Project-Lease":state["lease"]["token"]}
        assert other.post('/api/tweets/collect/async', json={'config': {'project_key': PROJECT}}).status_code == 409
        job = JobService.get_active_jobs(PROJECT)[0]
        assert job['worker_active'] is True
        assert other.post(f'/api/jobs/{PROJECT}/{job["job_id"]}/cancel').status_code == 200
        assert JobService.get_job(PROJECT, job['job_id'])['worker_active'] is True
        assert other.delete(f'/api/projects/{PROJECT}',headers=headers).status_code == 409
    finally:
        release.set()
        worker.join(5)
    assert results[0].status_code == 200
    assert JobService.get_job(PROJECT, job['job_id'])['worker_active'] is False


def polling_clock(monkeypatch, service):
    clock = {'elapsed': 0.0}
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)

    class VirtualDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return base + timedelta(seconds=clock['elapsed'])

    monkeypatch.setattr(service, 'datetime', VirtualDateTime)
    monkeypatch.setattr(service.time, 'monotonic', lambda: clock['elapsed'])
    monkeypatch.setattr(service.time, 'sleep', lambda seconds: clock.update(elapsed=clock['elapsed'] + seconds))
    return clock


def test_polling_retries_failed_window_and_keeps_partial_rows(temp_project_dir, monkeypatch):
    import backend_api.services.tweet_service as service
    polling_clock(monkeypatch, service)
    calls = []

    def collect(config, cancel_check=None):
        calls.append(config)
        if len(calls) == 1:
            exc = RuntimeError('provider page failed')
            exc.partial_tweets = [tweet('one')]
            raise exc
        return {'raw_tweets': [tweet('one'), tweet('two')]}

    monkeypatch.setattr(service, 'collect', collect)
    monkeypatch.setattr(JobService, 'is_cancelled', lambda *args, **kwargs: len(calls) >= 2)
    result = service.TweetService.collect_tweets_polling(
        {'project_key': PROJECT, 'domain_bounds': BOUNDS, 'poll_interval_seconds': 60,
         'poll_window_seconds': 30, 'poll_max_lifetime_seconds': 180}, 'poll_retry')
    assert calls[1]['start_time'] == calls[0]['start_time']
    assert result['counts']['raw'] == 2
    assert result['counts']['poll_errors'] == 1
    assert result['partial'] is False
    assert {row['id'] for row in TweetStorage.get_collection_tweets(PROJECT, result['collection_id'], 'raw')} == {'one', 'two'}


def test_polling_enforces_session_result_limit_and_keeps_normalized_counts(temp_project_dir, monkeypatch):
    import backend_api.services.tweet_service as service
    from backend_api.routes.tweets import _background_collect
    polling_clock(monkeypatch, service)
    calls = []

    def collect(config, cancel_check=None):
        calls.append(config)
        return {'raw_tweets': [tweet(str(len(calls)))]}

    monkeypatch.setattr(service, 'collect', collect)
    job = JobService.create_job(PROJECT, JobType.TWEET_COLLECTION, {})
    result = _background_collect(PROJECT, job['job_id'], {
        'project_key': PROJECT, 'mode': 'realtime', 'domain_bounds': BOUNDS,
        'max_results': 2, 'max_results_per_poll': 100, 'poll_interval_seconds': 10,
    })
    assert len(calls) == 2
    assert [cfg['max_results'] for cfg in calls] == [2, 1]
    assert result['counts']['raw'] == result['counts']['filtered'] == 2
    assert result['summary']['stop_reason'] == 'result_limit'
    assert result['tweets'] == []


def test_polling_all_errors_does_not_create_empty_successful_collection(temp_project_dir, monkeypatch):
    import backend_api.services.tweet_service as service
    polling_clock(monkeypatch, service)
    calls = []

    def collect(config, cancel_check=None):
        calls.append(config)
        raise RuntimeError('provider unavailable')

    monkeypatch.setattr(service, 'collect', collect)
    monkeypatch.setattr(JobService, 'is_cancelled', lambda *args, **kwargs: len(calls) >= 2)
    result = service.TweetService.collect_tweets_polling({'project_key': PROJECT, 'domain_bounds': BOUNDS}, 'poll_errors')
    assert result['success'] is False
    assert result['partial'] is True
    assert result['collection_id'] is None
    assert TweetStorage.list_collections(PROJECT) == []


def session(temp_project_dir, monkeypatch, limit=10, **config):
    import backend_api.routes.streaming as streaming

    class Client:
        def __init__(self, **kwargs):
            self.is_running = self.is_connected = True
        def start(self):
            pass
        def stop(self):
            self.is_running = self.is_connected = False

    monkeypatch.setattr(streaming, 'StreamingClient', Client)
    return streaming._StreamingSession(PROJECT, 'hail', {'domain_bounds': BOUNDS}, {'max_results': limit, **config}, 'dummy')


@pytest.mark.parametrize('stamp,expected', [
    ('2024-01-01T00:59:59+01:00', False),
    ('2024-01-01T00:00:00Z', True),
    ('2023-12-31T19:30:00-05:00', True),
    ('2024-01-01T02:00:00+01:00', False),
    ('Mon Jan 01 00:00:00 +0000 2024', True),
    ('Mon Jan 01 01:00:00 +0000 2024', False),
    (None, True), ('unparseable provider date', True),
])
def test_realtime_exact_boundaries_and_unknown_timestamp_compatibility(stamp, expected):
    from backend_api.utils.tweet_time_window import parse_tweet_time, tweet_in_time_window
    lower = parse_tweet_time('2024-01-01T01:00:00+01:00')
    upper = parse_tweet_time('2024-01-01T02:00:00+01:00')
    assert tweet_in_time_window({'created_at': stamp}, lower, upper) is expected


def test_stream_out_of_window_records_do_not_consume_session_cap(temp_project_dir, monkeypatch):
    stream = session(temp_project_dir, monkeypatch, limit=1,
                     start_time='2024-01-01T01:00:00+01:00', end_time='2024-01-01T02:00:00+01:00')
    stream._handle_tweet(dict(tweet('old'), created_at='Sun Dec 31 23:59:59 +0000 2023'))
    stream._handle_tweet(dict(tweet('at-end'), created_at='2024-01-01T01:00:00Z'))
    assert stream.tweets_received == 0
    assert stream._seen_ids == set()
    stream._handle_tweet(dict(tweet('at-start'), created_at='Mon Jan 01 00:00:00 +0000 2024'))
    assert stream._finalized_event.wait(5)
    rows = TweetStorage.get_collection_tweets(PROJECT, stream.collection_id, 'raw')
    assert [row['id'] for row in rows] == ['at-start']
    assert stream.status()['dropped_outside_time_window'] == 2


def test_polling_selected_start_clamps_overlap_and_outside_rows_do_not_consume_cap(temp_project_dir, monkeypatch):
    import backend_api.services.tweet_service as service
    polling_clock(monkeypatch, service)
    calls = []
    rows = [dict(tweet('old'), created_at='2025-12-31T23:59:54Z'),
            dict(tweet('at-end'), created_at='2026-01-01T00:01:00Z'),
            dict(tweet('at-start'), created_at='Wed Dec 31 23:59:55 +0000 2025')]

    def collect(config, cancel_check=None):
        calls.append(config)
        return {'raw_tweets': [rows[len(calls) - 1]]}

    monkeypatch.setattr(service, 'collect', collect)
    result = service.TweetService.collect_tweets_polling({
        'project_key': PROJECT, 'domain_bounds': BOUNDS, 'max_results': 1,
        'start_time': '2025-12-31T18:59:55-05:00', 'end_time': '2026-01-01T00:01:00Z',
        'poll_interval_seconds': 10, 'poll_window_seconds': 180,
    }, 'poll_selected_start')
    assert len(calls) == 3
    assert {call['start_time'] for call in calls} == {'2025-12-31T23:59:55Z'}
    assert result['counts']['raw'] == 1
    assert result['counts']['dropped_outside_time_window'] == 2
    stored = TweetStorage.get_collection_tweets(PROJECT, result['collection_id'], 'raw')
    assert [row['id'] for row in stored] == ['at-start']


def test_old_selected_start_does_not_trigger_historical_realtime_backfill(temp_project_dir, monkeypatch):
    import backend_api.services.tweet_service as service
    polling_clock(monkeypatch, service)
    collector = Mock(return_value={'raw_tweets': [dict(tweet('recent'), created_at='2026-01-01T00:00:00Z')]})
    monkeypatch.setattr(service, 'collect', collector)
    service.TweetService.collect_tweets_polling({
        'project_key': PROJECT, 'domain_bounds': BOUNDS, 'max_results': 1,
        'start_time': '2024-01-01T00:00:00Z', 'poll_window_seconds': 180,
    }, 'poll_recent_only')
    assert collector.call_args.args[0]['start_time'] == '2025-12-31T23:57:00Z'


def test_websocket_date_fence_applies_to_entire_raw_or_rule(client, temp_project_dir, monkeypatch):
    import math
    import backend_api.routes.streaming as streaming
    execute()
    captured = {}

    class Client:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.is_running = self.is_connected = False
        def start(self):
            self.is_running = self.is_connected = True
            captured['on_connected']()
        def stop(self):
            self.is_running = self.is_connected = False

    monkeypatch.setattr(streaming, 'StreamingClient', Client)
    monkeypatch.setattr(streaming, '_sessions', {})
    monkeypatch.setattr(streaming._watchdog, 'start', lambda: None)
    upper = datetime.now(timezone.utc) + timedelta(hours=1)
    try:
        response = client.post(f'/api/streaming/{PROJECT}/start', json={'config': {
            'query_mode': 'raw', 'raw_query': 'hail OR tornado',
            'start_time': '2024-01-01T01:00:00+01:00', 'end_time': upper.isoformat(),
        }})
        assert response.status_code == 200
        assert captured['query'] == f'(hail OR tornado) since_time:1704067200 until_time:{math.ceil(upper.timestamp())}'
    finally:
        stream = streaming._get_session(PROJECT)
        if stream:
            stream.stop()


def test_stream_dedupes_replays_and_stops_at_raw_session_limit(temp_project_dir, monkeypatch):
    stream = session(temp_project_dir, monkeypatch, limit=2)
    stream._handle_tweet(tweet('one'))
    stream._handle_tweet(tweet('one'))
    replay = stream.subscribe()
    assert [row['id'] for row in replay] == ['one']
    stream._handle_tweet(tweet('two'))
    assert stream._finalized_event.wait(5)
    stream._handle_tweet(tweet('three'))
    assert stream.tweets_received == stream.tweets_filtered == 2
    assert len(TweetStorage.get_collection_tweets(PROJECT, stream.collection_id, 'raw')) == 2
    assert stream._reap_reason == 'max_results reached'


def test_archive_and_streaming_are_mutually_exclusive(client, temp_project_dir, monkeypatch):
    import backend_api.routes.streaming as streaming
    execute()
    stream = session(temp_project_dir, monkeypatch)
    monkeypatch.setitem(streaming._sessions, PROJECT, stream)
    try:
        response = client.post('/api/tweets/collect/async', json={'config': {'project_key': PROJECT}})
        assert response.status_code == 409
    finally:
        stream.stop()
        streaming._sessions.pop(PROJECT, None)
    JobService.create_job(PROJECT, JobType.TWEET_COLLECTION, {})
    assert client.post(f'/api/streaming/{PROJECT}/start', json={'config': {}}).status_code == 409


def test_unavailable_storage_prevents_paid_archive_or_stream_start(temp_project_dir, monkeypatch):
    import backend_api.services.tweet_service as service
    import backend_api.routes.streaming as streaming
    monkeypatch.setattr(TweetStorage, 'start_incremental_collection', Mock(side_effect=OSError('disk full')))
    collector = Mock()
    monkeypatch.setattr(service, 'collect', collector)
    result = service.TweetService.collect_tweets({'project_key': PROJECT})
    assert result['success'] is False
    collector.assert_not_called()
    with pytest.raises(RuntimeError, match='storage'):
        streaming._StreamingSession(PROJECT, 'hail', {'domain_bounds': BOUNDS}, {}, 'dummy')


def test_archive_recovers_provider_partial_rows_when_batch_write_was_missing(temp_project_dir, monkeypatch):
    import backend_api.services.tweet_service as service
    error = RuntimeError('page two failed')
    error.partial_tweets = [tweet('one')]
    monkeypatch.setattr(service, 'collect', Mock(side_effect=error))
    result = service.TweetService.collect_tweets({'project_key': PROJECT, 'domain_bounds': BOUNDS})
    assert result['partial'] is True
    assert result['counts']['raw'] == 1
    assert TweetStorage.get_collection_tweets(PROJECT, result['collection_id'], 'raw') == [tweet('one')]


@pytest.mark.parametrize('empty', [True, False])
@pytest.mark.parametrize('asynchronous', [True, False])
def test_empty_or_fully_filtered_search_is_a_successful_saved_run(
    client, temp_project_dir, monkeypatch, empty, asynchronous,
):
    import backend_api.services.tweet_service as service
    from backend_api.services.job_service import _running_jobs
    execute()
    raw = [] if empty else [{'id': str(i), 'text': 'No usable coordinates'} for i in range(20)]
    monkeypatch.setattr(service, 'collect', lambda *args, **kwargs: {
        'success': True, 'raw_tweets': raw, 'tweets': [],
        'counts': {'raw': len(raw), 'filtered': 0},
    })
    suffix = '/async' if asynchronous else ''
    response = client.post('/api/tweets/collect' + suffix, json={'config': {'project_key': PROJECT}})
    assert response.status_code == 200
    if asynchronous:
        job_id = response.get_json()['job_id']
        worker = _running_jobs.get(job_id)
        if worker:
            worker.join(5)
        job = JobService.get_job(PROJECT, job_id)
        assert job['status'] == 'completed'
        result = job['result']
    else:
        result = response.get_json()
    assert result['success'] is True
    assert result['counts']['raw'] == len(raw)
    assert result['counts']['filtered'] == 0
    assert result['collection_id']
    assert TweetStorage.get_collection_tweets(PROJECT, result['collection_id'], 'raw') == raw


@pytest.mark.parametrize('extra', [
    {'query_mode': 'raw', 'raw_query': 'x' * 3000},
    {'hashtags': ['x'] * 101},
    {'extra_terms': ['x' * 129]},
])
def test_oversize_query_is_rejected_without_changing_its_meaning(client, temp_project_dir, extra):
    execute()
    response = client.post('/api/tweets/collect/async', json={'config': {'project_key': PROJECT, **extra}})
    assert response.status_code == 400
    assert 'cannot exceed' in response.get_json()['error']


def test_stream_stop_retains_registry_until_finalization_has_saved_the_collection(client, temp_project_dir, monkeypatch):
    import backend_api.routes.streaming as streaming
    execute()
    stream = session(temp_project_dir, monkeypatch)
    stream._handle_tweet(tweet('one'))
    monkeypatch.setitem(streaming._sessions, PROJECT, stream)
    original = TweetStorage.finalize_incremental_collection
    entered, release = threading.Event(), threading.Event()

    def finalize(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(TweetStorage, 'finalize_incremental_collection', finalize)
    responses = []
    stopping = threading.Thread(target=lambda: responses.append(client.post(f'/api/streaming/{PROJECT}/stop')))
    stopping.start()
    try:
        assert entered.wait(5)
        assert streaming._get_session(PROJECT) is stream
        assert stream.status()['is_finalizing'] is True
        status = client.application.test_client().get(f'/api/streaming/{PROJECT}/status').get_json()
        assert status['active'] is True
        assert status['session']['is_finalizing'] is True
        new_job, active = JobService.create_job_if_none_active(PROJECT, JobType.TWEET_COLLECTION, {})
        assert new_job is None and active['job_id'] == stream.session_id
    finally:
        release.set()
        stopping.join(5)
    assert responses[0].get_json()['session']['collection_id']
    assert streaming._get_session(PROJECT) is None


def test_naturally_terminated_stream_does_not_block_project_deletion(client, temp_project_dir, monkeypatch):
    import backend_api.routes.streaming as streaming
    execute()
    stream = session(temp_project_dir, monkeypatch)
    monkeypatch.setitem(streaming._sessions, PROJECT, stream)
    stream._handle_tweet(tweet('one'))
    stream._handle_client_terminated()
    assert stream._finalized_event.is_set()
    assert stream.collection_id
    assert client.get(f'/api/streaming/{PROJECT}/status').get_json()['active'] is False
    assert client.delete(f'/api/projects/{PROJECT}').status_code == 200
    assert not temp_project_dir.exists()


def test_polling_end_time_interrupts_the_interval_sleep(temp_project_dir, monkeypatch):
    import backend_api.services.tweet_service as service
    clock = polling_clock(monkeypatch, service)
    collector = Mock(return_value={'raw_tweets': [tweet('one')]})
    monkeypatch.setattr(service, 'collect', collector)
    result = service.TweetService.collect_tweets_polling({
        'project_key': PROJECT, 'domain_bounds': BOUNDS, 'poll_interval_seconds': 300,
        'end_time': '2026-01-01T00:00:05Z',
    }, 'poll_deadline')
    assert clock['elapsed'] == 5
    assert collector.call_count == 1
    assert result['summary']['stop_reason'] == 'end_time'
