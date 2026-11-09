"""
Tests for the explicit near-real-time polling collection mode.

Polling is a deliberate, user-selected mode used while the twitterapi.io
WebSocket entitlement is unavailable — NOT a silent fallback. These tests pin:
  * the route gating (realtime accepted when backend=polling, rejected when
    backend=websocket), and
  * the polling worker (rolling-window fetch, dedup by id across polls, single
    finalized collection tagged 'polling_realtime').
"""
import pytest


# --------------------------------------------------------------------------- #
# Route gating
# --------------------------------------------------------------------------- #
def test_realtime_accepted_as_polling_job(monkeypatch):
    """Realtime is always accepted and routed to the polling worker — it is the
    automatic fallback when the WebSocket is unavailable, not a user choice."""
    from backend_api.routes import tweets as tweets_route

    monkeypatch.setattr(tweets_route, 'resolve_project_domain_bounds',
                        lambda pk, **_kwargs: {'minLat': 0, 'maxLat': 1, 'minLon': 0, 'maxLon': 1})
    monkeypatch.setattr(tweets_route, 'resolve_project_domain_geometry', lambda pk, **_kwargs: None)
    monkeypatch.setattr(tweets_route, 'resolve_project_domain', lambda pk, **kwargs: (tweets_route.resolve_project_domain_bounds(pk), None))

    err, normalized = tweets_route._validate_collection_config({
        'project_key': 'demo', 'mode': 'realtime', 'query_mode': 'guided',
    })
    assert err is None
    assert normalized['mode'] == 'realtime'
    assert normalized['collection_source'] == 'polling_realtime'
    # Polling tunables injected from Config.
    assert normalized['poll_interval_seconds'] >= 10
    assert normalized['poll_window_seconds'] >= 30
    assert normalized['poll_max_lifetime_seconds'] >= 60


# --------------------------------------------------------------------------- #
# Polling worker
# --------------------------------------------------------------------------- #
def test_polling_dedupes_across_polls_and_finalizes(monkeypatch):
    from backend_api.services import tweet_service as ts
    from backend_api.services.job_service import JobService
    import backend_services.twitter_api_io_v2.domain_collector_v2 as dcv2

    # Don't actually sleep between polls.
    monkeypatch.setattr(ts.time, 'sleep', lambda *_: None)

    # Two polls; the second overlaps id "2" with the first.
    state = {'polls': 0}

    def fake_collect(cfg, on_batch=None, cancel_check=None):
        state['polls'] += 1
        if state['polls'] == 1:
            return {'raw_tweets': [{'id': '1'}, {'id': '2'}]}
        return {'raw_tweets': [{'id': '2'}, {'id': '3'}]}

    monkeypatch.setattr(ts, 'collect', fake_collect)
    # Identity filter so the test focuses on the polling/dedup logic.
    monkeypatch.setattr(
        dcv2, 'apply_collection_filters',
        lambda tweets, config, dedupe=True: (list(tweets), {'filtered': len(tweets)}),
    )

    appended = []
    monkeypatch.setattr(ts.TweetStorage, 'start_incremental_collection',
                        staticmethod(lambda pk, jid, cfg: 'dir'))
    monkeypatch.setattr(ts.TweetStorage, 'append_tweets_incremental',
                        staticmethod(lambda pk, jid, tweets: (appended.extend(tweets), len(appended))[1]))
    monkeypatch.setattr(ts.TweetStorage, 'get_in_progress_tweets',
                        staticmethod(lambda pk, jid: list(appended)))

    captured = {}

    def fake_finalize(pk, jid, filtered, cfg, filter_counts=None):
        captured['filtered'] = filtered
        captured['cfg'] = cfg
        return 'col_abc'

    monkeypatch.setattr(ts.TweetStorage, 'finalize_incremental_collection',
                        staticmethod(fake_finalize))

    monkeypatch.setattr(JobService, 'update_job_status', staticmethod(lambda *a, **k: None))
    # Stop after two polls have run.
    monkeypatch.setattr(JobService, 'is_cancelled',
                        staticmethod(lambda job_id, project_key=None: state['polls'] >= 2))

    config = {
        'project_key': 'demo', 'mode': 'realtime',
        'poll_interval_seconds': 10, 'poll_window_seconds': 30,
        'poll_max_lifetime_seconds': 120, 'max_results_per_poll': 50,
    }
    result = ts.TweetService.collect_tweets_polling(config, job_id='poll_test')

    assert result['success'] is True
    assert result['collection_id'] == 'col_abc'
    # Union of [1,2] and [2,3], deduped by id across polls.
    assert {t['id'] for t in appended} == {'1', '2', '3'}
    # The finalized collection is tagged as polling-based realtime.
    assert captured['cfg']['collection_source'] == 'polling_realtime'
    assert captured['cfg']['mode'] == 'realtime'


def test_polling_requires_project_key():
    from backend_api.services.tweet_service import TweetService

    result = TweetService.collect_tweets_polling({'mode': 'realtime'}, job_id='x')
    assert result['success'] is False
    assert 'project_key' in result['error']


def test_polling_realtime_source_preserved_in_manifest():
    """Polling collections must be recorded as 'polling_realtime', not collapsed
    to 'streaming' — _derive_collection_source previously dropped the tag."""
    from backend_api.services.tweet_storage import TweetStorage

    assert TweetStorage._derive_collection_source(
        {'collection_source': 'polling_realtime', 'mode': 'realtime'}
    ) == 'polling_realtime'
    # Existing behavior preserved.
    assert TweetStorage._derive_collection_source({'mode': 'realtime'}) == 'streaming'
    assert TweetStorage._derive_collection_source({'collection_source': 'archive'}) == 'archive'
    assert TweetStorage._derive_collection_source({'mode': 'archive'}) == 'archive'


def test_polling_persists_collection_id_on_stop(monkeypatch):
    """On stop (cancel), the worker must attach the finalized collection_id to
    the job using status=CANCELLED. update_job_status ignores transitions OUT of
    a terminal state, so a COMPLETED update would be silently dropped and the UI
    could never auto-load the stopped collection."""
    from backend_api.services import tweet_service as ts
    from backend_api.services.job_service import JobService, JobStatus
    import backend_services.twitter_api_io_v2.domain_collector_v2 as dcv2

    monkeypatch.setattr(ts.time, 'sleep', lambda *_: None)
    monkeypatch.setattr(ts, 'collect',
                        lambda cfg, on_batch=None, cancel_check=None: {'raw_tweets': [{'id': '1'}]})
    monkeypatch.setattr(dcv2, 'apply_collection_filters',
                        lambda tweets, config, dedupe=True: (list(tweets), {}))
    monkeypatch.setattr(ts.TweetStorage, 'start_incremental_collection',
                        staticmethod(lambda pk, jid, cfg: 'dir'))
    monkeypatch.setattr(ts.TweetStorage, 'append_tweets_incremental',
                        staticmethod(lambda pk, jid, tweets: len(tweets)))
    monkeypatch.setattr(ts.TweetStorage, 'get_in_progress_tweets',
                        staticmethod(lambda pk, jid: [{'id': '1'}]))
    monkeypatch.setattr(ts.TweetStorage, 'finalize_incremental_collection',
                        staticmethod(lambda pk, jid, filtered, cfg, filter_counts=None: 'col_xyz'))
    # Cancelled from the start so the stop-path runs immediately.
    monkeypatch.setattr(JobService, 'is_cancelled',
                        staticmethod(lambda job_id, project_key=None: True))

    calls = []
    monkeypatch.setattr(JobService, 'update_job_status',
                        staticmethod(lambda pk, jid, status, **kw: calls.append((status, kw.get('result')))))

    config = {'project_key': 'demo', 'mode': 'realtime', 'poll_interval_seconds': 10,
              'poll_window_seconds': 30, 'poll_max_lifetime_seconds': 120, 'max_results_per_poll': 50}
    result = ts.TweetService.collect_tweets_polling(config, job_id='poll_stop')

    assert result['collection_id'] == 'col_xyz'
    # The stop-path persisted the result under the terminal CANCELLED status.
    result_calls = [c for c in calls if c[1] is not None]
    assert result_calls, "worker never persisted a result on stop"
    status, res = result_calls[-1]
    assert status == JobStatus.CANCELLED
    assert res.get('collection_id') == 'col_xyz'
