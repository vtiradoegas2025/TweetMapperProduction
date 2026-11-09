"""Tornado activity classification, incident deadlines and paid-request gates."""
from datetime import datetime, timedelta, timezone
import json
import threading
import time
from unittest.mock import Mock

import pytest
from shapely.geometry import shape

from backend_api.services import automation_service as auto
from backend_api.services import activity_automation as incidents
from backend_api.services import spc_activity_service as feeds
from backend_api.services import usage_service as usage
from backend_api.services.control_store import ControlError, db
from backend_api.services.spc_service import iso

NOW = datetime.now(timezone.utc).replace(microsecond=0)
OWNER = {'id': 'analyst:incident-owner', 'name': 'Incident owner', 'is_admin': False}


def area(west=-98, south=35, width=2):
    return {'type': 'FeatureCollection', 'features': [{'type': 'Feature', 'properties': {}, 'geometry': {
        'type': 'Polygon', 'coordinates': [[[west, south], [west + width, south], [west + width, south + width],
                                          [west, south + width], [west, south]]]}}]}


def policy(**changes):
    return {'name': 'Tornado incident area', 'enabled': True, 'aoi': area(),
            'day1': {'enabled': False, 'probability': 10}, 'day2': {'enabled': False, 'probability': 5},
            'limits': {'max_results_per_run': 100, 'max_runtime_seconds': 43200, 'max_runs_per_day': 3, 'max_requests_per_day': 100},
            'collection': {'media_required': False},
            'activity': {'enabled': True, 'include_outlook': False, 'quiet_period_seconds': 3600,
                         'sources': {kind: True for kind in feeds.SOURCES}, 'report_max_age_seconds': 3600,
                         'report_radius_km': 25, 'min_report_count': 1}, **changes}


def signal(kind='watches', identifier='one', *, valid=None, expire=None, geometry=None):
    return {'id': kind + ':' + identifier, 'kind': kind, 'title': kind,
            'issued': iso(valid or NOW - timedelta(minutes=5)), 'valid': iso(valid or NOW - timedelta(minutes=5)),
            'expire': iso(expire or NOW + timedelta(hours=23)), 'active': kind != 'reports',
            'geometry': geometry or (area()['features'][0]['geometry'] if kind != 'reports' else {'type': 'Point', 'coordinates': [-97, 36]})}


class Source:
    def __init__(self, values=None):
        self.values = values or {'watches': [signal()]}

    def fetch(self, kind, now=None):
        value = self.values.get(kind, [])
        if isinstance(value, Exception):
            raise value
        return value


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv('TWEETMAPPER_PROJECTS_DIR', str(tmp_path / 'projects'))
    monkeypatch.setenv('TWEETMAPPER_CONTROL_DB', str(tmp_path / 'control.sqlite3'))
    monkeypatch.setenv('TWEETMAPPER_ARCHIVE_DIR', str(tmp_path / 'archive'))
    monkeypatch.setenv('TWITTERAPIIO_KEY', 'dummy')
    monkeypatch.setattr(feeds, '_cache', {})
    monkeypatch.setattr(feeds, '_failures', {})
    monkeypatch.setattr(feeds, '_texts', {})


def raw_alert(kind='watches', **properties):
    props = {'phenom': 'TO', 'sig': 'A' if kind == 'watches' else 'W',
             'prod_type': 'Tornado Watch' if kind == 'watches' else 'Tornado Warning',
             'msg_type': 'NEW', 'issuance': iso(NOW - timedelta(minutes=20)),
             'onset': iso(NOW - timedelta(minutes=20)), 'expiration': iso(NOW + timedelta(hours=2)),
             'wfo': 'KOUN', 'event': '0123', **properties}
    value = area()
    value['features'][0]['properties'] = props
    return value


@pytest.mark.parametrize('kind', ['watches', 'warnings'])
def test_typed_tornado_alerts_have_stable_identity_and_valid_geometry(kind):
    result = feeds.watch_signals(raw_alert(kind), kind, NOW)
    assert len(result) == 1 and result[0]['active']
    assert result[0]['kind'] == kind and result[0]['id'].endswith(':KOUN:0123')


@pytest.mark.parametrize('changes', [
    {'phenom': 'SV'}, {'sig': 'W'}, {'prod_type': 'Severe Thunderstorm Watch'}, {'msg_type': 'CAN'},
    {'expiration': iso(NOW - timedelta(seconds=1))}, {'onset': iso(NOW + timedelta(minutes=5))},
])
def test_severe_other_hazards_cancelled_expired_and_future_alerts_cannot_trigger(changes):
    assert feeds.watch_signals(raw_alert(**changes), 'watches', NOW) == []


def product(concern='Tornado Watch 123...', *, valid=None, expires=None):
    valid, expires = valid or NOW - timedelta(minutes=10), expires or NOW + timedelta(hours=1)
    body = '\n'.join(['000', 'ACUS11 KWNS ' + valid.strftime('%d%H%M'), 'SWOMCD', 'Mesoscale Discussion 0123',
        'NWS Storm Prediction Center Norman OK', 'Concerning...' + concern,
        'Valid ' + valid.strftime('%d%H%M') + 'Z - ' + expires.strftime('%d%H%M') + 'Z',
        'SUMMARY...A discussion fixture. Tornadoes may be mentioned in mixed prose.',
        'LAT...LON 35009800 35009600 37009600 37009800 35009800'])
    return {'id': '01234567-89ab-4def-8123-0123456789ab', 'issuingOffice': 'KWNS', 'productCode': 'SWO',
            'issuanceTime': iso(valid), 'productText': body}


def test_only_explicit_tornado_watch_discussion_heading_qualifies():
    result = feeds.discussion_signal(product(), NOW)
    assert result and result['kind'] == 'discussions'
    assert shape(result['geometry']).area == 4
    for concern in ('Severe potential...Watch likely', 'Severe Thunderstorm Watch 123...', 'Heavy snow'):
        assert feeds.discussion_signal(product(concern), NOW) is None


def test_discussion_validity_resolves_month_and_midnight_rollover():
    issued = datetime(2026, 12, 31, 23, 30, tzinfo=timezone.utc)
    result = feeds.discussion_signal(product(valid=issued, expires=issued + timedelta(hours=2)), issued + timedelta(hours=1))
    assert result['expire'] == '2027-01-01T01:30:00Z'


def test_legacy_policy_keeps_duration_mode_and_original_runtime():
    old = policy()
    old.pop('activity')
    old['day1']['enabled'] = True
    old['limits']['max_runtime_seconds'] = 1800
    normalized = auto.validate_policy(old)
    assert normalized['activity']['enabled'] is False
    assert normalized['limits']['max_runtime_seconds'] == 1800


@pytest.mark.parametrize('field,value', [('quiet_period_seconds', 59), ('report_radius_km', 101), ('min_report_count', 0), ('report_max_age_seconds', 8000)])
def test_activity_criteria_require_finite_valid_limits(field, value):
    data = policy()
    data['activity'][field] = value
    with pytest.raises(ControlError):
        auto.validate_policy(data)


def test_activity_without_outlook_does_not_fetch_or_require_an_outlook_threshold():
    source = Mock()
    normalized = auto.validate_policy(policy())
    result = auto.preview_policy(normalized, client=source, activity_client=Source(), now=NOW)
    assert result['state'] == 'qualified' and result['will_spend'] is False
    assert result['matches'] == [] and result['signals'][0]['kind'] == 'watches'
    source.fetch.assert_not_called()


def test_out_of_area_and_expired_activity_cannot_qualify():
    source = Source({'watches': [signal(geometry=area(west=-80)['features'][0]['geometry']),
                                  signal(identifier='expired', expire=NOW - timedelta(seconds=1))]})
    assert auto.preview_policy(policy(), activity_client=source, now=NOW)['state'] == 'clear'


def test_partial_outage_never_invents_activity_and_does_not_block_other_verified_sources():
    source = Source({'watches': [signal()], 'discussions': RuntimeError('NWS offline')})
    result = auto.preview_policy(policy(), activity_client=source, now=NOW)
    assert result['state'] == 'qualified'
    assert result['source_status'][2]['state'] == 'unavailable'
    assert {item['kind'] for item in result['signals']} == {'watches'}


def test_report_freshness_count_and_area_buffer_are_enforced():
    data = policy()
    data['activity']['min_report_count'] = 2
    first = signal('reports', 'one')
    source = Source({'reports': [first]})
    assert auto.preview_policy(data, activity_client=source, now=NOW)['state'] == 'clear'
    source.values['reports'].append(signal('reports', 'two', geometry={'type': 'Point', 'coordinates': [-97.1, 36.1]}))
    result = auto.preview_policy(data, activity_client=source, now=NOW)
    assert len(result['signals']) == 2
    assert area_geometry(result['run_domain']).difference(area_geometry(data['aoi'])).area < 1e-10
    source.values['reports'] = [signal('reports', 'stale', valid=NOW - timedelta(hours=2))]
    assert auto.preview_policy(data, activity_client=source, now=NOW)['state'] == 'clear'


def test_report_label_correction_cannot_create_a_new_incident_identity():
    raw = {'type': 'FeatureCollection', 'features': [{'type': 'Feature',
        'geometry': {'type': 'Point', 'coordinates': [-97, 36]},
        'properties': {'descript': 'Tornado', 'lsr_validtime': int(NOW.timestamp() * 1000),
                       'wfo_id': 'OUN', 'loc_desc': 'Original location'}}]}
    first = feeds.report_signals(raw, NOW)[0]
    raw['features'][0]['properties']['loc_desc'] = 'Corrected location label'
    raw['features'][0]['properties']['wfo_id'] = 'oun'
    assert feeds.report_signals(raw, NOW)[0]['id'] == first['id']


def area_geometry(value):
    from backend_api.services.spc_service import area_geometry as geometry
    return geometry(value)


def start_run(source=None):
    saved = auto.save_policy(policy(), actor=OWNER)
    result = auto.evaluate(saved['id'], actor=OWNER, activity_client=source or Source(), now=NOW)
    identifier = result['run']['id']
    with db(write=True) as connection:
        connection.execute("UPDATE automation_runs SET state='running' WHERE id=?", (identifier,))
    return saved, identifier


def test_fresh_activity_extends_only_quiet_deadline_never_hard_deadline():
    saved, identifier = start_run()
    hard = auto.runs(OWNER)[0]['hard_deadline']
    source = Source()
    for minutes in (30, 60, 90):
        auto.evaluate(saved['id'], actor=OWNER, activity_client=source, now=NOW + timedelta(minutes=minutes))
    result = auto.runs(OWNER)[0]
    assert result['hard_deadline'] == hard
    assert result['quiet_deadline'] == iso(NOW + timedelta(minutes=150))
    assert len(auto.runs(OWNER)) == 1


def test_repeated_report_does_not_move_quiet_deadline_to_each_poll_time():
    source = Source({'reports': [signal('reports')]})
    saved, identifier = start_run(source)
    quiet = auto.runs(OWNER)[0]['quiet_deadline']
    auto.evaluate(saved['id'], actor=OWNER, activity_client=source, now=NOW + timedelta(minutes=20))
    row = auto.runs(OWNER)[0]
    assert row['quiet_deadline'] == quiet
    assert row['last_activity_at'] == iso(NOW - timedelta(minutes=5))


def test_outage_does_not_extend_deadline_and_expiry_blocks_before_provider_request():
    saved, identifier = start_run()
    original = auto.runs(OWNER)[0]['quiet_deadline']
    source = Source({kind: RuntimeError('NOAA unavailable') for kind in feeds.SOURCES})
    auto.evaluate(saved['id'], actor=OWNER, activity_client=source, now=NOW + timedelta(minutes=30))
    assert auto.runs(OWNER)[0]['quiet_deadline'] == original
    assert incidents.execution_state(identifier, NOW + timedelta(minutes=61))['stop']
    with db(write=True) as connection:
        connection.execute('UPDATE automation_runs SET quiet_deadline=? WHERE id=?', (iso(NOW - timedelta(seconds=1)), identifier))
    with pytest.raises(usage.ProviderBudgetError, match='deadline'):
        usage.reserve({'actor_id': OWNER['id'], 'policy_id': saved['id'], 'run_id': identifier})
    assert usage.summary(include_all=True)['account_requests'] == 0


def test_completed_incident_cannot_be_restarted_by_cached_product_but_new_product_can():
    saved, identifier = start_run()
    auto.evaluate(saved['id'], actor=OWNER, activity_client=Source(), now=NOW + timedelta(minutes=5))
    with db(write=True) as connection:
        connection.execute("UPDATE automation_runs SET state='completed' WHERE id=?", (identifier,))
    result = auto.evaluate(saved['id'], actor=OWNER, activity_client=Source(), now=NOW + timedelta(minutes=10))
    assert result['run'] is None and len(auto.runs(OWNER)) == 1
    result = auto.evaluate(saved['id'], actor=OWNER, activity_client=Source({'warnings': [signal('warnings', 'new')]}), now=NOW + timedelta(minutes=10))
    assert result['run']['id'] != identifier and result['run']['state'] == 'queued'


def test_hard_deadline_wins_even_when_activity_remains_active():
    saved, identifier = start_run()
    with db(write=True) as connection:
        connection.execute('UPDATE automation_runs SET quiet_deadline=?,hard_deadline=? WHERE id=?',
                           (iso(NOW + timedelta(hours=1)), iso(NOW - timedelta(seconds=1)), identifier))
    result = incidents.execution_state(identifier, NOW)
    assert result['stop'] and result['reason'] == 'hard_runtime'


def test_dispatch_and_worker_confirmation_use_activity_not_unrelated_outlook(monkeypatch):
    from backend_api.services.job_service import JobService
    from backend_api.routes import tweets
    source = Source()
    saved = auto.save_policy(policy(), actor=OWNER)
    identifier = auto.evaluate(saved['id'], actor=OWNER, activity_client=source, now=NOW)['run']['id']
    launch = Mock()
    monkeypatch.setattr(JobService, 'run_in_background', launch)
    assert auto.dispatch_once(activity_client=source, now=NOW) == identifier
    monkeypatch.setattr(feeds.ActivityClient, 'fetch', lambda self, kind, now=None: source.fetch(kind, now))
    collect = Mock(return_value={'success': True})
    monkeypatch.setattr(tweets, '_background_collect', collect)
    assert auto._run_collection(*launch.call_args.kwargs['args'])['success']
    collect.assert_called_once()
    with db() as connection:
        assert connection.execute('SELECT COUNT(*) FROM automation_signal_seen').fetchone()[0] == 1


def test_future_day2_outlook_waits_then_rechecks_current_day1_before_dispatch(monkeypatch):
    from backend_api.services.job_service import JobService
    start, end = NOW + timedelta(hours=6), NOW + timedelta(hours=30)
    def outlook(day, valid, expire):
        value = area()
        value['features'][0]['properties'] = {'dn': 10, 'issue': iso(NOW - timedelta(hours=1)),
            'valid': iso(valid), 'expire': iso(expire), 'idp_source': f'day{day}otlk_20261109_0600_torn'}
        return value
    class Forecasts:
        def __init__(self):
            self.values = {2: outlook(2, start, end), 1: outlook(1, start, end)}
        def fetch(self, day):
            return self.values[day]
    data = policy()
    data['activity']['include_outlook'] = True
    data['day2']['enabled'] = True
    saved = auto.save_policy(data, actor=OWNER)
    forecasts = Forecasts()
    source = Source({'watches': []})
    result = auto.evaluate(saved['id'], actor=OWNER, activity_client=source, client=forecasts, now=NOW)
    assert result['decision']['state'] == 'scheduled'
    assert auto.dispatch_once(now=NOW, client=forecasts, activity_client=source) is None
    forecasts.values[2] = outlook(2, end, end + timedelta(hours=24))
    launch = Mock()
    monkeypatch.setattr(JobService, 'run_in_background', launch)
    assert auto.dispatch_once(now=start, client=forecasts, activity_client=source) == result['run']['id']
    launch.assert_called_once()


def test_running_incident_never_expands_domain_or_extends_from_outside_activity():
    data = policy()
    original = signal(geometry=area(width=.5)['features'][0]['geometry'])
    saved = auto.save_policy(data, actor=OWNER)
    identifier = auto.evaluate(saved['id'], actor=OWNER, activity_client=Source({'watches': [original]}), now=NOW)['run']['id']
    with db(write=True) as connection:
        connection.execute("UPDATE automation_runs SET state='running' WHERE id=?", (identifier,))
        old = dict(connection.execute('SELECT * FROM automation_runs WHERE id=?', (identifier,)).fetchone())
    elsewhere = signal('warnings', 'elsewhere', geometry=area(west=-96.8, south=36, width=.5)['features'][0]['geometry'])
    auto.evaluate(saved['id'], actor=OWNER, activity_client=Source({'warnings': [elsewhere]}), now=NOW + timedelta(minutes=30))
    with db() as connection:
        current = dict(connection.execute('SELECT * FROM automation_runs WHERE id=?', (identifier,)).fetchone())
    assert current['quiet_deadline'] == old['quiet_deadline']
    assert json.loads(current['payload'])['preview']['run_domain'] == json.loads(old['payload'])['preview']['run_domain']


def test_paid_polling_stops_at_dynamic_quiet_deadline_without_retrying(monkeypatch):
    import backend_api.services.tweet_service as service
    from backend_api.services.project_service import ProjectService
    key = ProjectService.create_project('Quiet cutoff integration')['key']
    checks = []
    def state(identifier):
        checks.append(identifier)
        return {'stop': len(checks) > 1, 'reason': 'quiet_period'}
    monkeypatch.setattr(incidents, 'execution_state', state)
    search = Mock(return_value={'success': True, 'tweets': [], 'raw_tweets': []})
    monkeypatch.setattr(service, 'collect', search)
    result = service.TweetService.collect_tweets_polling({'project_key': key, 'max_results': 10,
             'poll_max_lifetime_seconds': 43200, '_automation_run_id': 'test-incident'})
    assert search.call_count == 1
    assert result['summary']['stop_reason'] == 'quiet_period'


def test_live_signal_can_replace_future_outlook_without_extending_hard_cap_or_consuming_future_product():
    start, end = NOW + timedelta(hours=18), NOW + timedelta(hours=42)
    value = area()
    value['features'][0]['properties'] = {'dn': 10, 'issue': iso(NOW - timedelta(hours=1)),
        'valid': iso(start), 'expire': iso(end), 'idp_source': 'day2otlk_20261109_0600_torn'}
    forecast = Mock()
    forecast.fetch.return_value = value
    data = policy()
    data['activity']['include_outlook'] = True
    data['day2']['enabled'] = True
    saved = auto.save_policy(data, actor=OWNER)
    planned = auto.evaluate(saved['id'], actor=OWNER, client=forecast, activity_client=Source({'watches': []}), now=NOW)['run']
    current_time = NOW + timedelta(minutes=30)
    current = auto.evaluate(saved['id'], actor=OWNER, client=forecast, activity_client=Source(), now=current_time)['run']
    assert current['id'] == planned['id']
    assert current['hard_deadline'] == iso(current_time + timedelta(hours=12))
    with db(write=True) as connection:
        connection.execute("UPDATE automation_runs SET state='completed' WHERE id=?", (current['id'],))
        connection.execute('INSERT INTO automation_signal_seen VALUES(?,?,?,?)', (saved['id'], 'watches:one', current['id'], 0))
    planned_again = auto.evaluate(saved['id'], actor=OWNER, client=forecast, activity_client=Source({'watches': []}), now=current_time)['run']
    assert planned_again['id'] != current['id']
    assert planned_again['valid_start'] == iso(start)


def test_final_history_reports_actual_record_limit_instead_of_future_quiet_deadline(monkeypatch):
    from backend_api.services.job_service import JobService
    saved, identifier = start_run()
    with db(write=True) as connection:
        connection.execute("UPDATE automation_runs SET project_key='test-project',job_id='test-job' WHERE id=?", (identifier,))
    monkeypatch.setattr(JobService, 'get_job', lambda *args: {'worker_active': False, 'status': 'completed',
        'result': {'counts': {'raw': 100}, 'summary': {'stop_reason': 'result_limit'}}})
    auto.reconcile_runs()
    result = auto.runs(OWNER)[0]
    assert result['state'] == 'completed' and result['stop_reason'] == 'result_limit'
    assert result['records'] == 100 and 'result limit' in result['reason']


def test_retry_cannot_queue_a_failed_incident_after_its_quiet_window_has_ended():
    saved, identifier = start_run()
    with db(write=True) as connection:
        connection.execute("UPDATE automation_runs SET state='failed',quiet_deadline=? WHERE id=?", (iso(NOW - timedelta(seconds=1)), identifier))
    with pytest.raises(ControlError) as error:
        auto.retry_run(identifier, actor=OWNER)
    assert error.value.status == 409
    assert auto.runs(OWNER)[0]['state'] == 'failed'


def test_real_queued_worker_preserves_domain_and_finalizes_at_quiet_cutoff(monkeypatch):
    from backend_api.services import job_service as jobs
    from backend_api.services import tweet_service
    from backend_api.routes import streaming
    source = Source()
    monkeypatch.setattr(streaming, '_sessions', {})
    monkeypatch.setattr(feeds.ActivityClient, 'fetch', lambda self, kind, now=None: source.fetch(kind, now))
    fetched = threading.Event()
    def collect(config, cancel_check=None):
        fetched.set()
        return {'success': True, 'raw_tweets': [{'id': 'quiet-worker-row', 'text': 'Tornado observed',
            'created_at': iso(datetime.now(timezone.utc)),
            'geo': {'coordinates': {'type': 'Point', 'coordinates': [-97, 36]}, 'coordinate_source': 'exact'}}]}
    monkeypatch.setattr(tweet_service, 'collect', collect)
    saved = auto.save_policy(policy(), actor=OWNER)
    run = auto.evaluate(saved['id'], actor=OWNER, activity_client=source, now=NOW)['run']
    assert auto.dispatch_once(activity_client=source) == run['id']
    row = auto.runs(OWNER)[0]
    key, job_id = row['project_key'], row['job_id']
    try:
        assert fetched.wait(3)
        original_hard = row['hard_deadline']
        # Advance the DB deadline rather than waiting an hour. The worker,
        # durable argument codec, geometry filter and finalization are real.
        with db(write=True) as connection:
            connection.execute('UPDATE automation_runs SET quiet_deadline=? WHERE id=?',
                               (iso(datetime.now(timezone.utc) + timedelta(seconds=1)), run['id']))
        until = time.monotonic() + 6
        while time.monotonic() < until:
            job = jobs.JobService.get_job(key, job_id)
            if job['status'] == 'completed' and not job['worker_active']:
                break
            time.sleep(.05)
        assert job['status'] == 'completed' and not job['worker_active']
        assert job['result']['summary']['stop_reason'] == 'quiet_period'
        assert job['result']['counts']['filtered'] == 1
        auto.reconcile_runs()
        final = auto.runs(OWNER)[0]
        assert final['hard_deadline'] == original_hard
        assert final['stop_reason'] == 'quiet_period' and final['records'] == 1
    finally:
        job = jobs.JobService.get_job(key, job_id)
        if job and job['status'] in ('pending', 'running'):
            jobs.JobService.cancel_job(key, job_id)
        worker = jobs._running_jobs.get(job_id)
        if worker:
            worker.join(3)


def test_pending_owned_rule_recovery_blocks_paid_search_but_not_cleanup():
    from backend_api.services import stream_rule_service as rules
    tag = rules.prepare('dummy', {'actor_id': OWNER['id']})
    rules.cleanup_pending(tag, 'Creation outcome needs reconciliation')
    with pytest.raises(usage.ProviderBudgetError, match='streaming-rule cleanup'):
        usage.reserve({'actor_id': OWNER['id']})
    reservation = usage.reserve({'actor_id': OWNER['id']}, kind='stream_rule_cleanup', enforce_budget=False)
    usage.complete(reservation)
    assert usage.summary(include_all=True)['account_requests'] == 1


def test_pending_owned_rule_recovery_keeps_auto_intent_queued_without_spending_a_dispatch(monkeypatch):
    from backend_api.services import stream_rule_service as rules
    from backend_api.services.job_service import JobService
    saved = auto.save_policy(policy(), actor=OWNER)
    identifier = auto.evaluate(saved['id'], actor=OWNER, activity_client=Source(), now=NOW)['run']['id']
    tag = rules.prepare('dummy', {'actor_id': OWNER['id']})
    rules.cleanup_pending(tag, 'Pending provider cleanup')
    launch = Mock()
    monkeypatch.setattr(JobService, 'run_in_background', launch)
    assert auto.dispatch_once(now=NOW, activity_client=Source()) is None
    result = auto.runs(OWNER)[0]
    assert result['id'] == identifier and result['state'] == 'queued' and result['project_key'] is None
    with db() as connection:
        assert connection.execute('SELECT COUNT(*) FROM automation_dispatches').fetchone()[0] == 0
    launch.assert_not_called()


def test_missing_finished_project_metadata_cannot_block_all_later_automatic_work(monkeypatch):
    from backend_api.services.job_service import JobService
    saved, identifier = start_run()
    with db(write=True) as connection:
        connection.execute("UPDATE automation_runs SET project_key='deleted-project',job_id='missing-job' WHERE id=?", (identifier,))
    monkeypatch.setattr(JobService, 'get_job', lambda *args: None)
    auto.reconcile_runs()
    row = auto.runs(OWNER)[0]
    assert row['state'] == 'uncertain' and row['stop_reason'] == 'metadata_missing'
    assert row['id'] == identifier
