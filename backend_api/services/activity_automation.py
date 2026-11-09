"""Incident-based tornado collection: live signals, quiet period, hard stop."""
from datetime import datetime, timedelta, timezone
import json
import time
import uuid

from pyproj import Geod
from shapely.geometry import mapping, shape
from shapely.ops import unary_union

from backend_api.services.control_store import db
from backend_api.services.spc_service import area_geometry, digest, forecast_time, iso, preview as outlook_preview
from backend_api.services.spc_activity_service import preview_activity


def _time(value):
    return forecast_time(value)


def timing(policy, now, quiet=None, hard=None):
    hard = hard or now + timedelta(seconds=policy['limits']['max_runtime_seconds'])
    quiet = quiet or now + timedelta(seconds=policy['activity']['quiet_period_seconds'])
    stop = min(quiet, hard)
    return {'mode': 'activity', 'quiet_period_seconds': policy['activity']['quiet_period_seconds'],
            'hard_max_runtime_seconds': policy['limits']['max_runtime_seconds'],
            'projected_stop': iso(stop), 'hard_stop': iso(hard),
            'stop_reason': 'hard_runtime' if hard <= quiet else 'quiet_period'}


def preview_policy(policy, *, client=None, outlook_client=None, now=None, domain=None):
    now = now or datetime.now(timezone.utc)
    result = preview_activity(policy, client=client, now=now, domain=domain)
    signals = list(result['signals'])
    matches = []
    statuses = list(result['source_status'])
    if policy['activity']['include_outlook']:
        outlook = outlook_preview(policy, client=outlook_client, now=now)
        matches = outlook['matches']
        statuses.append({'source': 'outlooks', 'state': outlook['state'], 'reason': outlook['reason'], 'checked_at': iso(now)})
        for match in matches:
            valid = _time(match['valid'])
            geometry = area_geometry(match['geojson'])
            if domain is not None:
                geometry = geometry.intersection(area_geometry(domain))
                if geometry.is_empty or geometry.area <= 0:
                    continue
            signals.append({'id': 'outlook:' + digest([match['day'], match['issue'], match['expire']]),
                'kind': 'outlook', 'day': match['day'], 'title': f'Day {match["day"]} tornado probability {match["probability"]}%+',
                'issued': match['issue'], 'valid': match['valid'], 'expire': match['expire'], 'active': False,
                'quiet_until': iso(max(now, valid) + timedelta(seconds=policy['activity']['quiet_period_seconds'])),
                'geojson': {'type': 'FeatureCollection', 'features': [{'type': 'Feature', 'properties': {'hazard_type': 'tornado'}, 'geometry': mapping(geometry)}]}})
    current = [signal for signal in signals if _time(signal['valid']) <= now < _time(signal['expire'])]
    selected = current or ([signal for signal in signals if signal['valid'] == min(item['valid'] for item in signals)] if signals else [])
    if selected:
        geometry = unary_union([area_geometry(signal['geojson']) for signal in selected])
        area, _ = Geod(ellps='WGS84').geometry_area_perimeter(geometry)
        start = max(now, min(_time(signal['valid']) for signal in selected))
        quiet = max(_time(signal['quiet_until']) for signal in selected)
        result.update(state='qualified' if current else 'scheduled', signals=selected,
            run_domain={'type': 'FeatureCollection', 'features': [{'type': 'Feature', 'properties': {'hazard_type': 'tornado'}, 'geometry': mapping(geometry)}]},
            area_km2=round(abs(area) / 1e6, 3),
            reason='A verified enabled tornado signal qualifies independently of the outlook threshold')
        result['timing'] = timing(policy, start, quiet=quiet)
    else:
        result['timing'] = timing(policy, now)
        result['state'] = 'clear' if any(item['state'] not in ('unavailable',) for item in statuses) else 'unavailable'
        if any(item['state'] == 'unavailable' for item in statuses):
            result['reason'] += '; some configured feeds are unavailable and cannot trigger collection'
    result['matches'], result['source_status'] = matches, statuses
    return result


def execution_state(run_id, now=None):
    """A local DB read only: safe at every poll/page boundary, no feed calls."""
    now = now or datetime.now(timezone.utc)
    with db() as connection:
        row = connection.execute('''SELECT r.*,p.enabled FROM automation_runs r
            JOIN automation_policies p ON r.policy_id=p.id WHERE r.id=?''', (run_id,)).fetchone()
    if not row:
        return {'stop': True, 'reason': 'run_missing', 'effective_stop': None}
    candidates = [(row['hard_deadline'], 'hard_runtime'), (row['quiet_deadline'], 'quiet_period')]
    candidates = [(value, reason) for value, reason in candidates if value]
    if not candidates:
        return {'stop': False, 'reason': None, 'effective_stop': None}
    value, reason = min(candidates, key=lambda item: _time(item[0]))
    stopped = not row['enabled'] or row['state'] not in ('running', 'dispatching', 'queued')
    return {'stop': stopped or now >= _time(value), 'reason': 'policy_stopped' if stopped else reason,
            'effective_stop': value, 'quiet_deadline': row['quiet_deadline'], 'hard_deadline': row['hard_deadline']}


def _signals_in_domain(signals, domain, now):
    geometry = area_geometry(domain)
    return [signal for signal in signals if _time(signal['valid']) <= now < _time(signal['expire'])
            and area_geometry(signal['geojson']).intersection(geometry).area > 0]


def _extend(connection, row, signals, policy, now, *, consume=False):
    hard, quiet = _time(row['hard_deadline']), _time(row['quiet_deadline'])
    if now >= min(hard, quiet):
        return
    seen = {item['signal_id'] for item in connection.execute('SELECT signal_id FROM automation_signal_seen WHERE policy_id=?', (policy['id'],))}
    accepted = []
    for signal in signals:
        if signal['kind'] == 'outlook' and signal['id'] in seen:
            continue
        quiet = max(quiet, _time(signal['quiet_until']))
        accepted.append(signal)
    if accepted:
        observed = max(now if signal['active'] or signal['kind'] == 'outlook' else _time(signal['valid']) for signal in accepted)
        if row['last_activity_at']:
            observed = max(observed, _time(row['last_activity_at']))
        connection.execute('UPDATE automation_runs SET quiet_deadline=?,last_activity_at=?,updated_at=? WHERE id=?',
                           (iso(min(quiet, hard)), iso(observed), time.time(), row['id']))
    if consume:
        for signal in accepted:
            connection.execute('INSERT OR IGNORE INTO automation_signal_seen VALUES(?,?,?,?)',
                               (policy['id'], signal['id'], row['id'], time.time()))


def evaluate_policy(policy, *, actor, client=None, outlook_client=None, now=None):
    from backend_api.services import automation_service as auto
    now = now or datetime.now(timezone.utc)
    auto.reconcile_runs()
    result = preview_policy(policy, client=client, outlook_client=outlook_client, now=now)
    run = None
    with db(write=True) as connection:
        auto._schema(connection)
        fresh = connection.execute('SELECT enabled,revision FROM automation_policies WHERE id=?', (policy['id'],)).fetchone()
        if not fresh['enabled'] or fresh['revision'] != policy['revision']:
            result.update(state='paused', reason='Policy is disabled or changed during evaluation')
        else:
            row = connection.execute("SELECT * FROM automation_runs WHERE policy_id=? AND activity_mode=1 AND state IN ('queued','dispatching','running','cancelling') ORDER BY created_at LIMIT 1", (policy['id'],)).fetchone()
            if row:
                if row['state'] == 'running':
                    selected = _signals_in_domain(result['signals'], json.loads(row['payload'])['preview']['run_domain'], now)
                    _extend(connection, row, selected, policy, now, consume=True)
                elif row['state'] == 'queued' and result['state'] == 'qualified':
                    seen = {item['signal_id'] for item in connection.execute('SELECT signal_id FROM automation_signal_seen WHERE policy_id=?', (policy['id'],))}
                    selected = [signal for signal in result['signals'] if signal['id'] not in seen]
                    if selected:
                        generation = 'activity:' + digest([policy['id'], policy['aoi'], sorted(signal['id'] for signal in selected)])
                        recorded = connection.execute('SELECT id FROM automation_runs WHERE episode_key=? AND id<>?', (generation, row['id'])).fetchone()
                        if recorded:
                            selected = []
                    if selected:
                        geometry = unary_union([area_geometry(signal['geojson']) for signal in selected])
                        updated = {**result, 'signals': selected, 'run_domain': {'type': 'FeatureCollection', 'features': [
                            {'type': 'Feature', 'properties': {'hazard_type': 'tornado'}, 'geometry': mapping(geometry)}]}}
                        hard = min(_time(row['hard_deadline']), now + timedelta(seconds=policy['limits']['max_runtime_seconds']))
                        quiet = min(hard, max(_time(signal['quiet_until']) for signal in selected))
                        connection.execute('UPDATE automation_runs SET episode_key=?,payload=?,policy_revision=?,valid_start=?,valid_end=?,hard_deadline=?,quiet_deadline=?,updated_at=? WHERE id=?',
                            (generation, json.dumps({'policy': policy, 'preview': updated}), policy['revision'], iso(now), iso(hard), iso(hard), iso(quiet), time.time(), row['id']))
                run = dict(connection.execute('SELECT * FROM automation_runs WHERE id=?', (row['id'],)).fetchone())
                result['reason'] = 'Existing incident retained; qualifying activity can extend only its quiet deadline'
            elif result['state'] in ('qualified', 'scheduled'):
                seen = {item['signal_id'] for item in connection.execute('SELECT signal_id FROM automation_signal_seen WHERE policy_id=?', (policy['id'],))}
                selected = [signal for signal in result['signals'] if signal['id'] not in seen]
                if not selected:
                    result['reason'] = 'These tornado products were already used; cached signals cannot restart a completed incident'
                else:
                    identifier = 'activity:' + digest([policy['id'], policy['aoi'], sorted(signal['id'] for signal in selected)])
                    previous = connection.execute('SELECT * FROM automation_runs WHERE episode_key=?', (identifier,)).fetchone()
                    count = connection.execute("SELECT COUNT(*) FROM automation_runs WHERE policy_id=? AND date(created_at,'unixepoch')=?", (policy['id'], datetime.now(timezone.utc).date().isoformat())).fetchone()[0]
                    if previous and (previous['state'] != 'skipped' or previous['dispatched_at'] is not None):
                        result['reason'] = 'This incident is already recorded; no automatic replay'
                        run = dict(previous)
                    elif count >= policy['limits']['max_runs_per_day'] and not previous:
                        result.update(state='budget_blocked', reason='Policy reached its daily incident limit')
                    else:
                        start = max(now, min(_time(signal['valid']) for signal in selected))
                        hard = start + timedelta(seconds=policy['limits']['max_runtime_seconds'])
                        quiet = min(hard, max(_time(signal['quiet_until']) for signal in selected))
                        geometry = unary_union([area_geometry(signal['geojson']) for signal in selected])
                        frozen = {**result, 'signals': selected, 'run_domain': {'type': 'FeatureCollection', 'features': [
                            {'type': 'Feature', 'properties': {'hazard_type': 'tornado'}, 'geometry': mapping(geometry)}]}}
                        payload = json.dumps({'policy': policy, 'preview': frozen})
                        if previous:
                            run_id = previous['id']
                            connection.execute("UPDATE automation_runs SET state='queued',payload=?,policy_revision=?,valid_start=?,valid_end=?,hard_deadline=?,quiet_deadline=?,dispatch_after=0,updated_at=? WHERE id=?", (payload, policy['revision'], iso(start), iso(hard), iso(hard), iso(quiet), time.time(), run_id))
                        else:
                            run_id = uuid.uuid4().hex
                            connection.execute('''INSERT INTO automation_runs(id,policy_id,policy_revision,owner_id,episode_key,state,reason,payload,
                                valid_start,valid_end,created_at,updated_at,activity_mode,quiet_deadline,hard_deadline,last_activity_at)
                                VALUES(?,?,?,?,?,'queued','Tornado incident awaiting shared queue',?,?,?,?,?,1,?,?,?)''',
                                (run_id, policy['id'], policy['revision'], policy['owner_id'], identifier, payload,
                                 iso(start), iso(hard), time.time(), time.time(), iso(quiet), iso(hard),
                                 iso(max(now if signal['active'] or signal['kind'] == 'outlook' else _time(signal['valid']) for signal in selected))))
                        run = dict(connection.execute('SELECT * FROM automation_runs WHERE id=?', (run_id,)).fetchone())
        connection.execute('UPDATE automation_policies SET last_check=?,last_decision=?,next_check=? WHERE id=?',
                           (time.time(), json.dumps({key: value for key, value in result.items() if key != 'run_domain'}), time.time() + 120, policy['id']))
    return {'decision': result, 'run': auto._run(run) if run else None}


def refresh_run(selected, policy, *, client=None, outlook_client=None, now=None):
    now = now or datetime.now(timezone.utc)
    if not policy['activity']['enabled']:
        return None, 'clear', 'Activity mode was disabled before dispatch'
    status = execution_state(selected['id'], now)
    if status['stop']:
        return None, 'clear', 'Incident reached its ' + status['reason'].replace('_', ' ')
    original = json.loads(selected['payload'])['preview']
    result = preview_policy(policy, client=client, outlook_client=outlook_client, now=now, domain=original['run_domain'])
    # Day 2 arming rolls into the current Day 1 product at its original threshold.
    if not _signals_in_domain(result['signals'], original['run_domain'], now) and policy['activity']['include_outlook']:
        for signal in original['signals']:
            if signal['kind'] != 'outlook' or signal.get('day') != 2 or not _time(signal['valid']) <= now < _time(signal['expire']):
                continue
            continuation = {**policy, 'day1': {'enabled': True, 'probability': policy['day2']['probability']}, 'day2': {'enabled': False, 'probability': policy['day2']['probability']}}
            confirm = outlook_preview(continuation, client=outlook_client, now=now)
            for match in confirm['matches']:
                if match['expire'] == signal['expire']:
                    result['signals'].append({**signal, 'geojson': match['geojson'], 'quiet_until': iso(now + timedelta(seconds=policy['activity']['quiet_period_seconds']))})
                    result['matches'].append(match)
    current = _signals_in_domain(result['signals'], original['run_domain'], now)
    if not current:
        unavailable = any(item['state'] == 'unavailable' for item in result['source_status'])
        return None, 'unavailable' if unavailable else 'clear', 'No fresh tornado signal confirms this queued incident'
    periods = {signal['expire'] for signal in current}
    result.update(state='qualified', signals=current, run_domain=original['run_domain'],
                  matches=[match for match in result['matches'] if match['expire'] in periods])
    return {'policy': policy, 'preview': result}, 'qualified', result['reason']


def accept_dispatch(connection, selected, refreshed, now):
    row = connection.execute('SELECT * FROM automation_runs WHERE id=?', (selected['id'],)).fetchone()
    _extend(connection, row, refreshed['preview']['signals'], refreshed['policy'], now, consume=True)


def record_worker_refresh(run_id, refreshed):
    now = datetime.now(timezone.utc)
    with db(write=True) as connection:
        row = connection.execute('SELECT * FROM automation_runs WHERE id=?', (run_id,)).fetchone()
        if row and row['state'] == 'running':
            _extend(connection, row, refreshed['preview']['signals'], refreshed['policy'], now, consume=True)
