"""Tornado-only decisions, budget reservations, ownership and queue recovery."""
from datetime import datetime, timedelta, timezone
import json
import threading
import time
from unittest.mock import Mock

import pytest
import requests
from shapely.geometry import shape

from backend_api.services import automation_service as auto
from backend_api.services import durable_queue as queue
from backend_api.services import usage_service as usage
from backend_api.services.control_store import ControlError, db
from backend_api.services.spc_service import iso, preview

OWNER = {'id': 'analyst:owner', 'name': 'Owner', 'is_admin': False}
OTHER = {'id': 'analyst:other', 'name': 'Other', 'is_admin': False}
NOW = datetime.now(timezone.utc).replace(microsecond=0)


def polygon(west=-98, south=35, width=2, hole=False):
    rings = [[[west, south], [west + width, south], [west + width, south + width],
              [west, south + width], [west, south]]]
    if hole:
        rings.append([[west + .5, south + .5], [west + .5, south + 1.5],
                      [west + 1.5, south + 1.5], [west + 1.5, south + .5], [west + .5, south + .5]])
    return {'type': 'FeatureCollection', 'features': [{'type': 'Feature', 'properties': {},
            'geometry': {'type': 'Polygon', 'coordinates': rings}}]}


def policy(**changes):
    return {'name': 'Oklahoma tornadoes', 'enabled': False, 'aoi': polygon(),
            'day1': {'enabled': True, 'probability': 10}, 'day2': {'enabled': False, 'probability': 5},
            'limits': {'max_results_per_run': 20, 'max_runtime_seconds': 120,
                       'max_runs_per_day': 3, 'max_requests_per_day': 10},
            'collection': {'media_required': True, 'min_likes': 0, 'location_keywords': []}, **changes}


def feed(day=1, probability=10, *, start=None, end=None, source=None, geometry=None):
    value = geometry or polygon()
    value = json.loads(json.dumps(value))
    value['features'][0]['properties'] = {'dn': probability, 'issue': iso(NOW - timedelta(hours=1)),
        'valid': iso(start or NOW - timedelta(hours=1)), 'expire': iso(end or NOW + timedelta(hours=12)),
        'idp_source': source or f'day{day}otlk_20261108_1200_torn'}
    return value


class Source:
    def __init__(self, days=None):
        self.days = days or {1: feed()}
        self.calls = []

    def fetch(self, day):
        self.calls.append(day)
        value = self.days[day]
        if isinstance(value, Exception):
            raise value
        return value


@pytest.fixture(autouse=True)
def isolated_control(tmp_path, monkeypatch):
    monkeypatch.setenv('TWEETMAPPER_CONTROL_DB', str(tmp_path / 'control.sqlite3'))
    monkeypatch.setenv('TWEETMAPPER_PROJECTS_DIR', str(tmp_path / 'projects'))
    monkeypatch.setenv('TWITTERAPIIO_KEY', 'unit-test-key')
    monkeypatch.setenv('TWITTER_ACCOUNT_MAX_REQUESTS_PER_DAY', '20')
    monkeypatch.setenv('TWITTER_MANUAL_REQUEST_RESERVE', '2')


@pytest.mark.parametrize('hazard', ['hail', 'wind', 'severe', 'categorical', 'significant_tornado'])
def test_no_other_hazard_policy_is_accepted(hazard):
    with pytest.raises(ControlError, match='tornadoes only'):
        auto.validate_policy(policy(hazard=hazard))


@pytest.mark.parametrize('changes', [
    {'enabled': 'true'}, {'limits': {}}, {'day1': {'enabled': True, 'probability': 3}},
    {'enabled': True, 'day1': {'enabled': False, 'probability': 5}},
    {'collection': {'location_keywords': ['OK OR hail']}},
])
def test_explicit_valid_toggles_limits_and_plain_places(changes):
    # Operator words remain a literal quoted place phrase, so only raw
    # punctuation capable of leaving the quoted phrase is rejected.
    if changes.get('collection'):
        changes = {'collection': {'location_keywords': ['OK") OR hail']}}
    with pytest.raises(ControlError):
        auto.validate_policy(policy(**changes))


def test_preview_intersects_actual_area_and_retains_holes_without_spending():
    value = policy(aoi=polygon(hole=True))
    result = preview(value, client=Source(), now=NOW)
    assert result['state'] == 'qualified' and result['will_spend'] is False
    actual = shape(result['run_domain']['features'][0]['geometry'])
    assert actual.area == 3
    with db(write=True) as connection:
        usage._schema(connection)
        assert connection.execute('SELECT COUNT(*) FROM provider_attempts').fetchone()[0] == 0


@pytest.mark.parametrize('source', ['day1otlk_20261108_1200_wind', 'day1otlk_20261108_1200_hail',
                                  'day1otlk_20261108_1200_cat', 'day1otlk_20261108_1200_torn_cig'])
def test_source_type_cannot_be_inferred_from_display_label(source):
    result = preview(policy(), client=Source({1: feed(source=source)}), now=NOW)
    assert result['state'] == 'unavailable' and not result['run_domain']['features']


@pytest.mark.parametrize('upstream', [feed(end=NOW - timedelta(seconds=1)),
                                    {'type': 'FeatureCollection', 'features': []}, RuntimeError('SPC offline')])
def test_expired_empty_or_failed_source_fails_closed(upstream):
    result = preview(policy(), client=Source({1: upstream}), now=NOW)
    assert result['state'] == 'unavailable'


def test_low_probability_and_disjoint_polygons_do_not_trigger():
    for upstream in (feed(probability=5), feed(geometry=polygon(west=-80))):
        assert preview(policy(), client=Source({1: upstream}), now=NOW)['state'] == 'clear'


def test_area_overlap_discards_disjoint_boundary_only_contacts():
    aoi = polygon(width=1)
    aoi['features'].extend(polygon(west=-96, width=1)['features'])
    result = preview(policy(aoi=aoi), client=Source(), now=NOW)
    geometry = shape(result['run_domain']['features'][0]['geometry'])
    assert result['state'] == 'qualified'
    assert geometry.geom_type == 'Polygon' and geometry.area == 1


def test_disabled_policy_is_previewable_and_never_queues():
    saved = auto.save_policy(policy(), actor=OWNER)
    result = auto.evaluate(saved['id'], actor=OWNER, client=Source(), now=NOW)
    assert result['decision']['state'] == 'paused' and result['run'] is None
    assert auto.runs(OWNER) == []


def test_policy_revision_and_owner_prevent_stale_or_other_user_edits():
    saved = auto.save_policy(policy(), actor=OWNER)
    for actor, revision, status in ((OTHER, 1, 403), (OWNER, None, 428), (OWNER, 0, 412), (OWNER, 'bad', 400)):
        with pytest.raises(ControlError) as error:
            auto.save_policy(policy(name='Changed'), identifier=saved['id'], actor=actor, revision=revision)
        assert error.value.status == status


def test_repeated_checks_and_day2_day1_rollover_do_not_duplicate_episode():
    saved = auto.save_policy(policy(enabled=True, day1={'enabled': False, 'probability': 10},
                                    day2={'enabled': True, 'probability': 5}), actor=OWNER)
    expiry = NOW + timedelta(hours=30)
    source = Source({2: feed(2, start=NOW + timedelta(hours=6), end=expiry)})
    first = auto.evaluate(saved['id'], actor=OWNER, client=source, now=NOW)
    second = auto.evaluate(saved['id'], actor=OWNER, client=source, now=NOW)
    assert first['run']['id'] == second['run']['id']
    updated = auto.save_policy(policy(enabled=True), identifier=saved['id'], revision=1, actor=OWNER)
    third = auto.evaluate(updated['id'], actor=OWNER, client=Source({1: feed(end=expiry)}), now=NOW)
    assert third['run']['id'] == first['run']['id']
    assert len(auto.runs(OWNER)) == 1


def test_day2_area_stays_out_of_current_day1_execution_domain():
    saved = auto.save_policy(policy(enabled=True, day2={'enabled': True, 'probability': 5},
                                    aoi=polygon(width=5)), actor=OWNER)
    source = Source({1: feed(), 2: feed(2, start=NOW + timedelta(hours=12),
                      end=NOW + timedelta(hours=36), geometry=polygon(west=-95))})
    auto.evaluate(saved['id'], actor=OWNER, client=source, now=NOW)
    with db() as connection:
        rows = connection.execute('SELECT * FROM automation_runs ORDER BY valid_start').fetchall()
    assert len(rows) == 2
    current = json.loads(rows[0]['payload'])['preview']['run_domain']
    assert shape(current['features'][0]['geometry']).bounds[2] == -96
    assert rows[1]['valid_start'] > iso(NOW)


def active_run():
    saved = auto.save_policy(policy(enabled=True), actor=OWNER)
    result = auto.evaluate(saved['id'], actor=OWNER, client=Source(), now=NOW)
    identifier = result['run']['id']
    with db(write=True) as connection:
        connection.execute("UPDATE automation_runs SET state='running' WHERE id=?", (identifier,))
    return saved, identifier, {'actor_id': OWNER['id'], 'policy_id': saved['id'], 'run_id': identifier, 'max_requests_per_day': 2}


def test_reservation_limits_include_errors_and_hold_manual_headroom():
    saved, identifier, context = active_run()
    for _ in range(2):
        reservation = usage.reserve(context)
        usage.complete(reservation, state='provider_error')
    with pytest.raises(usage.ProviderBudgetError):
        usage.reserve(context)
    for _ in range(16):
        usage.complete(usage.reserve({'actor_id': 'manual'}))
    with pytest.raises(usage.ProviderBudgetError):
        usage.reserve({**context, 'max_requests_per_day': 20})
    usage.complete(usage.reserve({'actor_id': 'manual'}))
    usage.complete(usage.reserve({'actor_id': 'manual'}))
    with pytest.raises(usage.ProviderBudgetError):
        usage.reserve({'actor_id': 'manual'})
    # Cleanup is always allowed, even after request budget exhaustion.
    usage.complete(usage.reserve({'actor_id': 'manual'}, kind='stream_rule_cleanup', enforce_budget=False))


def test_pause_blocks_next_paid_attempt_even_when_worker_has_old_configuration():
    saved, identifier, context = active_run()
    with db(write=True) as connection:
        connection.execute('UPDATE automation_policies SET enabled=0 WHERE id=?', (saved['id'],))
    with pytest.raises(usage.ProviderBudgetError, match='paused'):
        usage.reserve(context)


def test_transport_ambiguity_is_recorded_and_not_retried():
    from backend_services.twitter_api_io_v2.client import TwitterApiIOClient
    saved, identifier, context = active_run()
    client = TwitterApiIOClient(max_retries=5, usage_context=context)
    client.session.request = Mock(side_effect=requests.exceptions.Timeout('uncertain'))
    with pytest.raises(usage.ProviderAttemptUncertain):
        client._request('GET', '/twitter/tweet/advanced_search')
    assert client.session.request.call_count == 1
    assert usage.uncertain_for_run(identifier) == 1
    with db(write=True) as connection:
        connection.execute("UPDATE automation_runs SET state='failed' WHERE id=?", (identifier,))
    with pytest.raises(ControlError, match='uncertain'):
        auto.retry_run(identifier, actor=OWNER)


def test_returned_duplicate_rows_are_accounted_before_application_deduplication():
    from backend_services.twitter_api_io_v2.client import TwitterApiIOClient
    client = TwitterApiIOClient(usage_context={'actor_id': OWNER['id']})
    response = Mock(status_code=200, content=b'{}')
    response.json.return_value = {'tweets': [{'id': 'same'}, {'id': 'same'}]}
    client.session.request = Mock(return_value=response)
    client._request('GET', '/twitter/tweet/advanced_search')
    assert usage.summary(OWNER['id'])['rows_received'] == 2


def test_only_tornado_content_survives_autonomous_relevance_filter():
    from backend_services.twitter_api_io_v2.domain_collector_v2 import apply_collection_filters
    tweets = [{'id': str(i), 'text': text, 'geo': {'coordinates': {'type': 'Point', 'coordinates': [-97, 36]}}} for i, text in enumerate([
        'Huge hail and damaging winds', 'Tornado spotted nearby', 'Funnel cloud approaching'])]
    result, counts = apply_collection_filters(tweets, {'domain_bounds': {'north': 37, 'south': 35, 'east': -96, 'west': -98}, 'severe_weather_only': True, '_automation_hazard': 'tornado'})
    assert {tweet['id'] for tweet in result} == {'1', '2'}


def test_durable_queue_bounds_workers_and_preserves_pending_then_cancel(tmp_path, monkeypatch):
    from backend_api.services import job_service as jobs
    from backend_api.services.project_service import ProjectService
    monkeypatch.setattr(jobs, 'MAX_CONCURRENT_JOBS', 1)
    monkeypatch.setattr(jobs, '_active_jobs', {})
    first = ProjectService.create_project('First queued project')['key']
    second = ProjectService.create_project('Second queued project')['key']
    entered, release, unexpected = threading.Event(), threading.Event(), threading.Event()
    def hold():
        entered.set()
        release.wait(5)
    one, _ = jobs.JobService.create_job_if_none_active(first, jobs.JobType.TWEET_COLLECTION, {})
    two, _ = jobs.JobService.create_job_if_none_active(second, jobs.JobType.TWEET_COLLECTION, {})
    try:
        jobs.JobService.run_in_background(first, one['job_id'], hold)
        assert entered.wait(2)
        jobs.JobService.run_in_background(second, two['job_id'], unexpected.set)
        assert queue.count_queued() == 1 and not unexpected.is_set()
        jobs.JobService.cancel_job(second, two['job_id'])
        release.set()
        worker = jobs._running_jobs.get(one['job_id'])
        if worker:
            worker.join(2)
        queue.process_once()
        assert not unexpected.is_set() and queue.count_queued() == 0
    finally:
        release.set()


def test_queue_restart_does_not_replay_dispatched_paid_work():
    with db(write=True) as connection:
        queue._schema(connection)
        connection.execute('INSERT INTO durable_tasks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                           ('job_20261108_000000_12345678', 'missing', OWNER['id'], 'tweet_collection',
                            'backend_api.routes.tweets', '_background_collect', '{}', 'running', 10,
                            None, time.time(), time.time(), 'previous-boot', None))
    queue.recover()
    assert queue.summary()['uncertain'] == 1


def test_run_cancel_requires_owner():
    saved = auto.save_policy(policy(enabled=True), actor=OWNER)
    run = auto.evaluate(saved['id'], actor=OWNER, client=Source(), now=NOW)['run']
    with pytest.raises(ControlError) as error:
        auto.cancel_run(run['id'], actor=OTHER)
    assert error.value.status == 403


def test_dispatch_builds_dedicated_owned_project_and_clipped_executed_tornado_domain(app, monkeypatch):
    from backend_api.services.job_service import JobService
    from backend_api.services.domain_service import DomainService
    from backend_api.services.project_service import ProjectService
    saved = auto.save_policy(policy(enabled=True, aoi=polygon(hole=True)), actor=OWNER)
    auto.evaluate(saved['id'], actor=OWNER, client=Source(), now=NOW)
    launch = Mock()
    monkeypatch.setattr(JobService, 'run_in_background', launch)
    identifier = auto.dispatch_once(now=NOW, client=Source())
    assert identifier
    launch.assert_called_once()
    runtime = launch.call_args.kwargs['args'][2]
    assert runtime['_automation_hazard'] == 'tornado'
    assert runtime['_actor_id'] == OWNER['id']
    assert 'hail' not in runtime['raw_query'] and 'wind' not in runtime['raw_query']
    assert runtime['max_results'] == 20 and runtime['poll_max_lifetime_seconds'] == 120
    projects = ProjectService.list_projects()
    assert len(projects) == 1
    domain = DomainService.get_domain(projects[0]['key'])
    assert DomainService.domain_has_execution(domain)
    assert shape(domain['geojson']['features'][0]['geometry']).area == 3
    assert not auto.manual_takeover_allowed(projects[0]['key'])
    from backend_api.utils.project_config import get_project_dir
    origin = json.loads((get_project_dir(projects[0]['key']) / 'automation_origin.json').read_text())
    assert origin['policy_id'] == saved['id'] and origin['forecast']['matches'][0]['day'] == 1
    with db() as connection:
        owner = connection.execute('SELECT owner_id FROM team_projects WHERE project_key=?', (projects[0]['key'],)).fetchone()[0]
    assert owner == OWNER['id']
    import io
    import zipfile
    response = app.test_client().get('/api/export/project/' + projects[0]['key'] + '/bundle', buffered=True)
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.data)) as bundle:
        archived = json.loads(bundle.read('automation/origin.json'))
        assert archived['policy_revision'] == saved['revision'] and archived['run_id'] == identifier


def test_future_day2_intent_does_not_dispatch_before_validity(monkeypatch):
    from backend_api.services.job_service import JobService
    saved = auto.save_policy(policy(enabled=True, day1={'enabled': False, 'probability': 10},
                                    day2={'enabled': True, 'probability': 5}), actor=OWNER)
    auto.evaluate(saved['id'], actor=OWNER, client=Source({2: feed(2, start=NOW + timedelta(hours=6),
                              end=NOW + timedelta(hours=30))}), now=NOW)
    launch = Mock()
    monkeypatch.setattr(JobService, 'run_in_background', launch)
    assert auto.dispatch_once(now=NOW) is None
    launch.assert_not_called()


def test_paused_queue_does_not_start_known_pending_tasks(monkeypatch):
    monkeypatch.setenv('QUEUE_DISPATCH_ENABLED', 'false')
    saved = auto.save_policy(policy(enabled=True), actor=OWNER)
    auto.evaluate(saved['id'], actor=OWNER, client=Source(), now=NOW)
    assert auto.dispatch_once(now=NOW) is None
    assert auto.runs(OWNER)[0]['state'] == 'queued'


def test_autopilot_polling_stops_after_uncertain_window_without_replay(monkeypatch):
    import backend_api.services.tweet_service as service
    from backend_api.services.project_service import ProjectService
    from backend_services.twitter_api_io_v2.client import TweetSearchError
    key = ProjectService.create_project('No replay test')['key']
    from backend_api.services import activity_automation
    monkeypatch.setattr(activity_automation, 'execution_state', lambda identifier: {'stop': False})
    search = Mock(side_effect=TweetSearchError('Provider response uncertain'))
    monkeypatch.setattr(service, 'collect', search)
    result = service.TweetService.collect_tweets_polling({
        'project_key': key, 'max_results': 2, 'poll_max_lifetime_seconds': 60,
        '_automation_run_id': 'uncertain-test'})
    assert result['success'] is False and result['summary']['stop_reason'] == 'automation_error'
    assert search.call_count == 1


def test_ten_concurrent_request_reservations_cannot_overrun_shared_budget(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.setenv('TWITTER_ACCOUNT_MAX_REQUESTS_PER_DAY', '3')
    def reserve_one(number):
        try:
            return usage.reserve({'actor_id': 'analyst:' + str(number)})
        except usage.ProviderBudgetError:
            return None
    with ThreadPoolExecutor(max_workers=10) as executor:
        attempts = list(executor.map(reserve_one, range(10)))
    assert sum(bool(attempt) for attempt in attempts) == 3
    assert usage.summary(include_all=True)['account_requests'] == 3


def test_restore_hold_blocks_provider_and_dispatch_but_allows_cleanup(monkeypatch):
    from backend_api.utils.project_config import get_projects_base_dir
    root = get_projects_base_dir()
    root.mkdir(parents=True, exist_ok=True)
    (root / '.execution-paused.json').write_text('{"reason":"Restore review required"}')
    with pytest.raises(usage.ProviderBudgetError, match='restore'):
        usage.reserve({'actor_id': OWNER['id']})
    reservation = usage.reserve({'actor_id': OWNER['id']}, kind='stream_rule_cleanup', enforce_budget=False)
    assert reservation and auto.dispatch_once(now=NOW) is None


def test_ten_analysts_can_read_but_only_policy_owner_can_enable_or_cancel(app, monkeypatch):
    from backend_api.services.spc_service import SPCClient
    monkeypatch.setattr(SPCClient, 'fetch', lambda self, day: feed(day))
    clients = [app.test_client() for _ in range(10)]
    identities = [client.get('/api/team/me').get_json()['actor']['id'] for client in clients]
    assert len(set(identities)) == 10
    created = clients[0].post('/api/automation/policies', json=policy())
    assert created.status_code == 201
    saved = created.get_json()['policy']
    identifier = saved['id']
    for index, client in enumerate(clients):
        response = client.get('/api/automation/policies')
        assert response.status_code == 200
        assert response.get_json()['policies'][0]['can_edit'] is (index == 0)
    forbidden = clients[1].patch('/api/automation/policies/' + identifier,
                                 json={'enabled': True}, headers={'If-Match': '"1"'})
    assert forbidden.status_code == 403
    inspected = clients[0].post('/api/automation/preview', json=policy())
    assert inspected.status_code == 200 and inspected.get_json()['preview']['will_spend'] is False
    enabled = clients[0].patch('/api/automation/policies/' + identifier,
                               json={'enabled': True}, headers={'If-Match': '"1"'})
    assert enabled.status_code == 200
    evaluated = clients[0].post('/api/automation/policies/' + identifier + '/evaluate')
    assert evaluated.status_code == 200
    run_id = evaluated.get_json()['run']['id']
    assert clients[1].post('/api/automation/runs/' + run_id + '/cancel').status_code == 403
    assert clients[0].post('/api/automation/policies/' + identifier + '/pause',
                           headers={'If-Match': '"2"'}).status_code == 200
    status = clients[0].get('/api/operations/status')
    assert status.status_code == 200
    assert status.get_json()['status']['budgets']['account_requests'] == 0
    runs = clients[0].get('/api/automation/runs').get_json()['runs']
    assert runs[0]['state'] == 'cancelled'


@pytest.mark.parametrize('source,state', [(Source({1: feed(probability=5)}), 'skipped'),
                                         (Source({1: RuntimeError('SPC unavailable')}), 'queued')])
def test_queued_forecast_requires_current_confirmation_before_any_paid_work(monkeypatch, source, state):
    from backend_api.services.job_service import JobService
    saved = auto.save_policy(policy(enabled=True), actor=OWNER)
    auto.evaluate(saved['id'], actor=OWNER, client=Source(), now=NOW)
    launch = Mock()
    monkeypatch.setattr(JobService, 'run_in_background', launch)
    assert auto.dispatch_once(now=NOW, client=source) is None
    assert auto.runs(OWNER)[0]['state'] == state
    launch.assert_not_called()


def test_later_upgrade_can_requalify_skipped_intent_that_never_dispatched(monkeypatch):
    from backend_api.services.job_service import JobService
    saved = auto.save_policy(policy(enabled=True), actor=OWNER)
    first = auto.evaluate(saved['id'], actor=OWNER, client=Source(), now=NOW)['run']
    launch = Mock()
    monkeypatch.setattr(JobService, 'run_in_background', launch)
    assert auto.dispatch_once(now=NOW, client=Source({1: feed(probability=5)})) is None
    assert auto.runs(OWNER)[0]['state'] == 'skipped'
    second = auto.evaluate(saved['id'], actor=OWNER, client=Source(), now=NOW)['run']
    assert second['id'] == first['id'] and second['state'] == 'queued'
    assert auto.dispatch_once(now=NOW, client=Source()) == first['id']
    assert launch.call_count == 1 and len(auto.runs(OWNER)) == 1


def test_day2_rollover_revalidates_current_day1_at_original_day2_threshold(monkeypatch):
    from backend_api.services.job_service import JobService
    start, end = NOW + timedelta(hours=6), NOW + timedelta(hours=30)
    saved = auto.save_policy(policy(enabled=True, day1={'enabled': False, 'probability': 10},
                                    day2={'enabled': True, 'probability': 5}), actor=OWNER)
    auto.evaluate(saved['id'], actor=OWNER, client=Source({2: feed(2, start=start, end=end)}), now=NOW)
    launch = Mock()
    monkeypatch.setattr(JobService, 'run_in_background', launch)
    current = Source({2: feed(2, start=NOW + timedelta(hours=30), end=NOW + timedelta(hours=54)),
                      1: feed(1, probability=5, start=start, end=end)})
    identifier = auto.dispatch_once(now=start, client=current)
    assert identifier and launch.call_count == 1
    assert 1 in current.calls and saved['day1']['enabled'] is False


@pytest.mark.parametrize('available_day', [1, 2])
def test_outlook_days_trigger_independently_when_other_day_is_unavailable(available_day):
    selected = policy(day2={'enabled': True, 'probability': 5})
    source = Source({1: feed(), 2: feed(2, start=NOW + timedelta(hours=12), end=NOW + timedelta(hours=36))})
    source.days[3 - available_day] = RuntimeError('Other outlook is unavailable')
    result = preview(selected, client=source, now=NOW)
    assert result['state'] == ('qualified' if available_day == 1 else 'scheduled')
    assert {match['day'] for match in result['matches']} == {available_day}
    assert result['errors'][0]['day'] == 3 - available_day


def test_day2_intent_rechecks_day1_even_if_cached_day2_still_matches(monkeypatch):
    from backend_api.services.job_service import JobService
    start, end = NOW + timedelta(hours=6), NOW + timedelta(hours=30)
    saved = auto.save_policy(policy(enabled=True, day1={'enabled': False, 'probability': 10},
                                    day2={'enabled': True, 'probability': 5}), actor=OWNER)
    original = feed(2, start=start, end=end)
    auto.evaluate(saved['id'], actor=OWNER, client=Source({2: original}), now=NOW)
    launch = Mock()
    monkeypatch.setattr(JobService, 'run_in_background', launch)
    current = Source({2: original, 1: feed(1, probability=2, start=start, end=end)})
    assert auto.dispatch_once(now=start, client=current) is None
    assert auto.runs(OWNER)[0]['state'] == 'skipped'
    assert current.calls == [1]
    launch.assert_not_called()


def test_day2_only_trigger_survives_both_dispatch_and_worker_confirmation(monkeypatch):
    from backend_api.services.job_service import JobService
    from backend_api.services.spc_service import SPCClient
    from backend_api.routes import tweets
    saved = auto.save_policy(policy(enabled=True, day1={'enabled': False, 'probability': 10},
                                    day2={'enabled': True, 'probability': 5}), actor=OWNER)
    auto.evaluate(saved['id'], actor=OWNER, client=Source({2: feed(2, probability=5)}), now=NOW)
    source = Source({1: feed(1, probability=5)})
    launch = Mock()
    monkeypatch.setattr(JobService, 'run_in_background', launch)
    identifier = auto.dispatch_once(now=NOW, client=source)
    assert identifier
    monkeypatch.setattr(SPCClient, 'fetch', lambda self, day: source.fetch(day))
    collect = Mock(return_value={'success': True})
    monkeypatch.setattr(tweets, '_background_collect', collect)
    args = launch.call_args.kwargs['args']
    assert auto._run_collection(*args)['success'] is True
    collect.assert_called_once()
    with db() as connection:
        payload = json.loads(connection.execute('SELECT payload FROM automation_runs WHERE id=?', (identifier,)).fetchone()[0])
    assert payload['trigger_matches'][0]['day'] == 2


def test_stop_during_dispatch_cannot_launch_the_paid_worker(monkeypatch):
    from backend_api.services.project_service import ProjectService
    from backend_api.services.job_service import JobService
    saved = auto.save_policy(policy(enabled=True), actor=OWNER)
    identifier = auto.evaluate(saved['id'], actor=OWNER, client=Source(), now=NOW)['run']['id']
    create = ProjectService.create_project
    def stop_during_creation(*args, **kwargs):
        auto.cancel_run(identifier, actor=OWNER)
        return create(*args, **kwargs)
    monkeypatch.setattr(ProjectService, 'create_project', stop_during_creation)
    launch = Mock()
    monkeypatch.setattr(JobService, 'run_in_background', launch)
    assert auto.dispatch_once(now=NOW, client=Source()) is None
    launch.assert_not_called()
    assert auto.runs(OWNER)[0]['state'] == 'cancelled'


def test_full_queue_rejection_leaves_failed_job_without_phantom_pending(monkeypatch):
    from backend_api.services.job_service import JobService, JobType, JobStatus, JobCapacityError
    from backend_api.services.project_service import ProjectService
    key = ProjectService.create_project('Full queue recovery')['key']
    job = JobService.create_job(key, JobType.TWEET_COLLECTION, {})
    monkeypatch.setattr(queue, 'QUEUE_LIMIT', 0)
    monkeypatch.setattr(queue, '_local_targets', {})
    with pytest.raises(JobCapacityError):
        JobService.run_in_background(key, job['job_id'], lambda: None)
    assert JobService.get_job(key, job['job_id'])['status'] == JobStatus.FAILED.value
    assert job['job_id'] not in queue._local_targets


def test_provider_attribution_cannot_spend_another_analysts_policy_budget():
    saved, identifier, context = active_run()
    with pytest.raises(usage.ProviderBudgetError, match='owner'):
        usage.reserve({**context, 'actor_id': OTHER['id']})


def test_ten_cold_previews_share_one_free_spc_fetch(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from backend_api.services import spc_service as source
    monkeypatch.setattr(source, '_cache', {})
    monkeypatch.setattr(source, '_error_cache', {})
    response = Mock(status_code=200)
    response.iter_content.return_value = [json.dumps(feed()).encode()]
    manager = Mock()
    manager.__enter__ = Mock(return_value=response)
    manager.__exit__ = Mock(return_value=False)
    fetch = Mock(return_value=manager)
    monkeypatch.setattr(source.requests, 'get', fetch)
    with ThreadPoolExecutor(max_workers=10) as executor:
        results = list(executor.map(lambda _: source.SPCClient().fetch(1), range(10)))
    assert fetch.call_count == 1 and len(results) == 10


def test_ten_previews_do_not_repeat_an_offline_source_timeout(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from backend_api.services import spc_service as source
    monkeypatch.setattr(source, '_cache', {})
    monkeypatch.setattr(source, '_error_cache', {})
    fetch = Mock(side_effect=requests.exceptions.Timeout('SPC timed out'))
    monkeypatch.setattr(source.requests, 'get', fetch)
    with ThreadPoolExecutor(max_workers=10) as executor:
        results = list(executor.map(lambda _: source.preview(policy(), now=NOW), range(10)))
    assert fetch.call_count == 1
    assert all(result['state'] == 'unavailable' for result in results)


def test_colleagues_on_same_network_have_independent_api_rate_buckets():
    from flask import Flask
    from backend_api.extensions import _FallbackLimiter
    app = Flask(__name__)
    app.secret_key = 'test-analyst-rate-buckets'
    limiter = _FallbackLimiter(default_limits=['2 per minute'])
    limiter.init_app(app)
    app.add_url_rule('/api/probe', 'probe', lambda: {'success': True})
    first, second = app.test_client(), app.test_client()
    assert first.get('/api/probe').status_code == 200
    assert first.get('/api/probe').status_code == 200
    assert first.get('/api/probe').status_code == 429
    assert second.get('/api/probe').status_code == 200
    assert second.get('/api/probe').status_code == 200


def test_one_analyst_cannot_fill_all_worker_slots(monkeypatch):
    from backend_api.services import job_service as jobs
    from backend_api.services.project_service import ProjectService
    monkeypatch.setattr(jobs, 'MAX_CONCURRENT_JOBS', 4)
    monkeypatch.setattr(jobs, 'MAX_CONCURRENT_JOBS_PER_ACTOR', 2)
    monkeypatch.setattr(jobs, '_active_jobs', {})
    release = threading.Event()
    started = [threading.Event() for _ in range(4)]
    records = []
    try:
        for index in range(4):
            key = ProjectService.create_project(f'Fair queue {index}')['key']
            job, _ = jobs.JobService.create_job_if_none_active(key, jobs.JobType.TWEET_COLLECTION,
                       {'_actor_id': OWNER['id'] if index < 3 else OTHER['id']})
            records.append((key, job['job_id']))
            def hold(number=index):
                started[number].set()
                release.wait(5)
            jobs.JobService.run_in_background(key, job['job_id'], hold)
        assert started[0].wait(2) and started[1].wait(2) and started[3].wait(2)
        assert not started[2].is_set() and queue.count_queued() == 1
    finally:
        for key, identifier in records:
            job = jobs.JobService.get_job(key, identifier)
            if job and job['status'] in ('pending', 'running'):
                jobs.JobService.cancel_job(key, identifier)
        release.set()
        for _, identifier in records:
            worker = jobs._running_jobs.get(identifier)
            if worker:
                worker.join(2)


def test_stream_rule_cleanup_proceeds_even_if_accounting_storage_is_unavailable(monkeypatch):
    from backend_services.twitter_api_io_v2.streaming_client import StreamingClient
    import backend_services.twitter_api_io_v2.streaming_client as streaming
    monkeypatch.setattr(usage, 'reserve', Mock(side_effect=OSError('ledger unavailable')))
    response = Mock(status_code=200, ok=True)
    response.json.return_value = {'status': 'success'}
    request = Mock(return_value=response)
    monkeypatch.setattr(streaming.requests, 'request', request)
    client = StreamingClient(api_key='dummy', query='tornado', usage_context={'actor_id': OWNER['id']})
    assert client._rule_request('DELETE', 'delete_rule', {'rule_id': 'temporary-rule'})['status'] == 'success'
    request.assert_called_once()


def test_stream_delivery_accounting_failure_stops_collector_before_more_untracked_rows(monkeypatch):
    from backend_services.twitter_api_io_v2.streaming_client import StreamingClient
    monkeypatch.setattr(usage, 'record_stream_rows', Mock(side_effect=OSError('ledger unavailable')))
    delivered, failed, socket = Mock(), Mock(), Mock()
    client = StreamingClient(api_key='dummy', query='tornado', on_tweet=delivered,
                             on_error=failed, usage_context={'actor_id': OWNER['id']})
    client._running = True
    client._on_message(socket, json.dumps({'event_type': 'tweet', 'tweets': [{'id': '1'}]}))
    assert client.is_running is False
    socket.close.assert_called_once()
    failed.assert_called_once()
    delivered.assert_not_called()
