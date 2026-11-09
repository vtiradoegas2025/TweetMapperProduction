"""Persistent tornado-only SPC policies and restart-safe execution intents."""
from datetime import datetime, timedelta, timezone
import json
import logging
import os
import threading
import time
import uuid

from backend_api.services.control_store import Actor, ControlError, db, register_project
from backend_api.services.identity_service import current_actor
from backend_api.services.spc_service import PROBABILITIES, area_geometry, digest, forecast_time, iso, preview

logger = logging.getLogger(__name__)
BOOT_ID = uuid.uuid4().hex
_coordinator = None
_coordinator_lock = threading.Lock()
TORNADO_QUERY = '(tornado OR tornadoes OR tornadic OR "funnel cloud" OR #tornado)'


def _schema(connection):
    connection.execute('''CREATE TABLE IF NOT EXISTS automation_policies(
      id TEXT PRIMARY KEY,revision INTEGER NOT NULL,owner_id TEXT NOT NULL,owner_name TEXT NOT NULL,
      name TEXT NOT NULL,enabled INTEGER NOT NULL,payload TEXT NOT NULL,created_at REAL NOT NULL,
      updated_at REAL NOT NULL,last_check REAL,last_decision TEXT,next_check REAL NOT NULL DEFAULT 0)''')
    connection.execute('''CREATE TABLE IF NOT EXISTS automation_runs(
      id TEXT PRIMARY KEY,policy_id TEXT NOT NULL,policy_revision INTEGER NOT NULL,owner_id TEXT NOT NULL,
      episode_key TEXT NOT NULL UNIQUE,state TEXT NOT NULL,reason TEXT NOT NULL,payload TEXT NOT NULL,
      valid_start TEXT NOT NULL,valid_end TEXT NOT NULL,created_at REAL NOT NULL,updated_at REAL NOT NULL,
      project_key TEXT,job_id TEXT,boot_id TEXT,records INTEGER NOT NULL DEFAULT 0,requests INTEGER NOT NULL DEFAULT 0)''')
    connection.execute('''CREATE TABLE IF NOT EXISTS automation_history(
      id INTEGER PRIMARY KEY AUTOINCREMENT,policy_id TEXT NOT NULL,revision INTEGER NOT NULL,
      actor_id TEXT NOT NULL,action TEXT NOT NULL,payload TEXT NOT NULL,created_at REAL NOT NULL)''')
    connection.execute('CREATE TABLE IF NOT EXISTS automation_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL)')
    connection.execute('CREATE TABLE IF NOT EXISTS automation_dispatches(id TEXT PRIMARY KEY,run_id TEXT NOT NULL,policy_id TEXT NOT NULL,created_at REAL NOT NULL)')
    if 'dispatched_at' not in {row['name'] for row in connection.execute('PRAGMA table_info(automation_runs)')}:
        connection.execute('ALTER TABLE automation_runs ADD COLUMN dispatched_at REAL')
    if 'dispatch_after' not in {row['name'] for row in connection.execute('PRAGMA table_info(automation_runs)')}:
        connection.execute('ALTER TABLE automation_runs ADD COLUMN dispatch_after REAL NOT NULL DEFAULT 0')
    columns = {row['name'] for row in connection.execute('PRAGMA table_info(automation_runs)')}
    for name, declaration in (('activity_mode', 'INTEGER NOT NULL DEFAULT 0'), ('quiet_deadline', 'TEXT'),
                              ('hard_deadline', 'TEXT'), ('last_activity_at', 'TEXT'), ('stop_reason', 'TEXT')):
        if name not in columns:
            connection.execute(f'ALTER TABLE automation_runs ADD COLUMN {name} {declaration}')
    connection.execute('''CREATE TABLE IF NOT EXISTS automation_signal_seen(
        policy_id TEXT NOT NULL,signal_id TEXT NOT NULL,run_id TEXT NOT NULL,created_at REAL NOT NULL,
        PRIMARY KEY(policy_id,signal_id))''')


def _integer(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ControlError(f'{name} must be a whole number from {low} to {high}', 400)
    return value


def validate_policy(data):
    if not isinstance(data, dict):
        raise ControlError('Policy must be an object', 400)
    if data.get('hazard', 'tornado') != 'tornado':
        raise ControlError('Autopilot supports tornadoes only', 400)
    name = str(data.get('name') or '').strip()
    if not name or len(name) > 100:
        raise ControlError('A policy name of at most 100 characters is required', 400)
    enabled = data.get('enabled', False)
    if not isinstance(enabled, bool):
        raise ControlError('enabled must be a boolean', 400)
    aoi = data.get('aoi')
    try:
        if len(json.dumps(aoi).encode()) > 2 * 1024 * 1024:
            raise ValueError('Area of interest exceeds 2 MB')
        area_geometry(aoi)
    except (ValueError, TypeError) as exc:
        raise ControlError(str(exc), 400) from exc
    policy = {'name': name, 'enabled': enabled, 'hazard': 'tornado', 'aoi': aoi,
              'aoi_name': str(data.get('aoi_name') or name)[:100]}
    for day in (1, 2):
        setting = data.get(f'day{day}', {'enabled': day == 1, 'probability': 10})
        if not isinstance(setting, dict) or not isinstance(setting.get('enabled'), bool):
            raise ControlError(f'Day {day} needs an enabled toggle and tornado probability', 400)
        probability = setting.get('probability')
        if isinstance(probability, bool) or probability not in PROBABILITIES:
            raise ControlError(f'Day {day} probability must be one of {PROBABILITIES}', 400)
        policy[f'day{day}'] = {'enabled': setting['enabled'], 'probability': int(probability)}
    activity = data.get('activity', {})
    if not isinstance(activity, dict):
        raise ControlError('activity must be an object', 400)
    activity_enabled = activity.get('enabled', False)
    include_outlook = activity.get('include_outlook', False)
    if not isinstance(activity_enabled, bool) or not isinstance(include_outlook, bool):
        raise ControlError('Activity mode and outlook trigger toggles must be booleans', 400)
    sources = activity.get('sources', {key: True for key in ('watches', 'warnings', 'discussions', 'reports')})
    if not isinstance(sources, dict) or any(not isinstance(sources.get(key), bool) for key in ('watches', 'warnings', 'discussions', 'reports')):
        raise ControlError('Each tornado activity source needs an enabled toggle', 400)
    radius = activity.get('report_radius_km', 25)
    if isinstance(radius, bool) or not isinstance(radius, (int, float)) or not 1 <= radius <= 100:
        raise ControlError('Report radius must be from 1 to 100 km', 400)
    policy['activity'] = {'enabled': activity_enabled, 'include_outlook': include_outlook,
        'sources': {key: sources[key] for key in ('watches', 'warnings', 'discussions', 'reports')},
        'quiet_period_seconds': _integer(activity.get('quiet_period_seconds', 3600), 'quiet_period_seconds', 600, 21600),
        'report_max_age_seconds': _integer(activity.get('report_max_age_seconds', 3600), 'report_max_age_seconds', 600, 7200),
        'report_radius_km': radius, 'min_report_count': _integer(activity.get('min_report_count', 1), 'min_report_count', 1, 20)}
    if enabled and (not activity_enabled or include_outlook) and not any(policy[f'day{day}']['enabled'] for day in (1, 2)):
        raise ControlError('Select at least one tornado outlook day before enabling the outlook trigger', 400)
    if activity_enabled and not any(sources.values()) and not include_outlook:
        raise ControlError('Enable at least one tornado activity source or the outlook trigger', 400)
    limits = data.get('limits')
    if not isinstance(limits, dict):
        raise ControlError('Explicit collection and daily limits are required', 400)
    policy['limits'] = {
        key: _integer(limits.get(key), key, low, high) for key, low, high in (
            ('max_results_per_run', 1, 5000), ('max_runtime_seconds', 60, 86400),
            ('max_runs_per_day', 1, 50), ('max_requests_per_day', 1, 2000),
        )
    }
    collection = data.get('collection') or {}
    if not isinstance(collection, dict):
        raise ControlError('collection settings must be an object', 400)
    media = collection.get('media_required', True)
    if not isinstance(media, bool):
        raise ControlError('media_required must be a boolean', 400)
    locations = collection.get('location_keywords') or []
    import re
    if (not isinstance(locations, list) or len(locations) > 20
            or any(not isinstance(term, str) or not term.strip() or len(term) > 80
                   or not re.fullmatch(r"[\w\s.,'-]+", term) for term in locations)):
        raise ControlError('Location keywords must be up to 20 plain place names (80 characters each)', 400)
    policy['collection'] = {'media_required': media,
                            'min_likes': _integer(collection.get('min_likes', 0), 'min_likes', 0, 1000000),
                            'location_keywords': [term.strip() for term in locations]}
    return policy


def _policy(row, actor=None):
    actor = actor or current_actor()
    return {**json.loads(row['payload']), 'id': row['id'], 'revision': row['revision'],
            'owner_id': row['owner_id'], 'owner_name': row['owner_name'], 'enabled': bool(row['enabled']),
            'created_at': row['created_at'], 'updated_at': row['updated_at'], 'last_check': row['last_check'],
            'last_decision': json.loads(row['last_decision']) if row['last_decision'] else None,
            'can_edit': actor['is_admin'] or actor['id'] == row['owner_id']}


def policies(actor=None):
    actor = actor or current_actor()
    with db(write=True) as connection:
        _schema(connection)
        return [_policy(row, actor) for row in connection.execute('SELECT * FROM automation_policies ORDER BY created_at DESC')]


def get_policy(identifier, actor=None):
    actor = actor or current_actor()
    with db(write=True) as connection:
        _schema(connection)
        row = connection.execute('SELECT * FROM automation_policies WHERE id=?', (identifier,)).fetchone()
        if not row:
            raise ControlError('Autopilot policy not found', 404)
        return _policy(row, actor)


def save_policy(data, *, identifier=None, revision=None, actor=None):
    actor = actor or current_actor()
    policy = validate_policy(data)
    now = time.time()
    with db(write=True) as connection:
        _schema(connection)
        if identifier:
            old = connection.execute('SELECT * FROM automation_policies WHERE id=?', (identifier,)).fetchone()
            if not old:
                raise ControlError('Policy not found', 404)
            if old['owner_id'] != actor['id'] and not actor['is_admin']:
                raise ControlError('Only the policy owner or maintainer can change it', 403)
            if revision is None:
                raise ControlError('Policy revision is required (If-Match)', 428)
            try:
                parsed_revision = int(revision)
            except (TypeError, ValueError) as exc:
                raise ControlError('Policy revision must be a whole number', 400) from exc
            if parsed_revision != old['revision']:
                raise ControlError('Policy changed; reload before saving', 412, revision=old['revision'])
            next_revision = old['revision'] + 1
            connection.execute('UPDATE automation_policies SET revision=?,name=?,enabled=?,payload=?,updated_at=?,next_check=0 WHERE id=?',
                               (next_revision, policy['name'], int(policy['enabled']), json.dumps(policy), now, identifier))
        else:
            identifier, next_revision = uuid.uuid4().hex, 1
            connection.execute('INSERT INTO automation_policies(id,revision,owner_id,owner_name,name,enabled,payload,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
                               (identifier, 1, actor['id'], actor['name'], policy['name'], int(policy['enabled']), json.dumps(policy), now, now))
        connection.execute('INSERT INTO automation_history(policy_id,revision,actor_id,action,payload,created_at) VALUES(?,?,?,?,?,?)',
                           (identifier, next_revision, actor['id'], 'save', json.dumps(policy), now))
        if not policy['enabled']:
            connection.execute("UPDATE automation_runs SET state='cancelled',reason='Policy paused',updated_at=? WHERE policy_id=? AND state='queued'", (now, identifier))
    if not policy['enabled']:
        _cancel_policy_jobs(identifier)
    return get_policy(identifier, actor)


def _cancel_policy_jobs(policy_id):
    from backend_api.services.job_service import JobService
    with db(write=True) as connection:
        _schema(connection)
        rows = [dict(row) for row in connection.execute("SELECT * FROM automation_runs WHERE policy_id=? AND state='running'", (policy_id,))]
    for row in rows:
        if row['job_id']:
            try:
                JobService.cancel_job(row['project_key'], row['job_id'])
            except Exception as exc:
                logger.warning('Automated run is finishing during pause: %s', exc)


def pause(identifier, revision=None, actor=None):
    policy = get_policy(identifier, actor)
    policy['enabled'] = False
    return save_policy(policy, identifier=identifier, revision=revision, actor=actor)


def preview_policy(data, *, client=None, activity_client=None, now=None):
    policy = validate_policy(data)
    try:
        if policy['activity']['enabled']:
            from backend_api.services.activity_automation import preview_policy as activity_preview
            return activity_preview(policy, client=activity_client, outlook_client=client, now=now)
        result = preview(policy, client=client, now=now)
        now = now or datetime.now(timezone.utc)
        end = None
        if result['matches']:
            match = min(result['matches'], key=lambda item: forecast_time(item['valid']))
            end = min(forecast_time(match['expire']), max(now, forecast_time(match['valid'])) + timedelta(seconds=policy['limits']['max_runtime_seconds']))
        result['timing'] = {'mode': 'duration', 'hard_max_runtime_seconds': policy['limits']['max_runtime_seconds'],
            'projected_stop': iso(end) if end else None, 'hard_stop': iso(end) if end else None,
            'stop_reason': 'hard_runtime_or_outlook_expiry'}
        return result
    except ValueError as exc:
        raise ControlError(str(exc), 400) from exc


def evaluate(identifier, *, actor=None, client=None, activity_client=None, now=None, coordinator=False):
    actor = actor or current_actor()
    policy = get_policy(identifier, actor)
    if not coordinator and not policy['can_edit']:
        raise ControlError('Only the policy owner or maintainer can evaluate execution', 403)
    if (policy.get('activity') or {}).get('enabled'):
        from backend_api.services.activity_automation import evaluate_policy
        return evaluate_policy(policy, actor=actor, client=activity_client, outlook_client=client, now=now)
    result = preview_policy(policy, client=client, now=now)
    now = now or datetime.now(timezone.utc)
    run = None
    with db(write=True) as connection:
        _schema(connection)
        # Reload under the transaction: a pause/edit during the free network
        # preview must not dispatch the previous policy revision.
        fresh = connection.execute('SELECT * FROM automation_policies WHERE id=?', (identifier,)).fetchone()
        if fresh['revision'] != policy['revision'] or not fresh['enabled']:
            result = {**result, 'state': 'paused', 'reason': 'Policy is disabled or changed during evaluation'}
        if result['state'] in ('qualified', 'scheduled'):
            # Each convective period is its own intent. A future Day 2 area
            # must never enter today's collection domain merely because both
            # independent outlook toggles are enabled.
            from shapely.geometry import shape, mapping
            from shapely.ops import unary_union
            groups = {}
            for match in result['matches']:
                groups.setdefault(match['expire'], []).append(match)
            for expiry, matches in sorted(groups.items()):
                earliest = min(forecast_time(match['valid']) for match in matches)
                latest = forecast_time(expiry)
                geometry = unary_union([shape(feature['geometry']) for match in matches for feature in match['geojson']['features']])
                group_preview = {**result, 'matches': matches, 'run_domain': {
                    'type': 'FeatureCollection', 'features': [{'type': 'Feature',
                    'properties': {'hazard_type': 'tornado', 'name': policy['aoi_name']},
                    'geometry': mapping(geometry)}]}}
                episode_key = digest({'policy': identifier, 'aoi': policy['aoi'], 'expire': iso(latest)})
                existing = connection.execute('SELECT * FROM automation_runs WHERE episode_key=?', (episode_key,)).fetchone()
                if existing:
                    result['reason'] = 'Outlook episode already recorded; no duplicate execution'
                    if existing['state'] == 'skipped' and existing['dispatched_at'] is None:
                        # A verified downgrade may have skipped an intent
                        # before any execution. A later upgrade can qualify
                        # that same unused intent without duplicating paid work.
                        connection.execute("UPDATE automation_runs SET state='queued',reason='Outlook qualified again before any execution',dispatch_after=0,updated_at=? WHERE id=? AND state='skipped' AND dispatched_at IS NULL", (time.time(), existing['id']))
                        existing = connection.execute('SELECT * FROM automation_runs WHERE id=?', (existing['id'],)).fetchone()
                        result['reason'] = 'Outlook qualified again; the never-dispatched intent is queued'
                    if existing['state'] == 'queued':
                        connection.execute('UPDATE automation_runs SET payload=?,policy_revision=?,valid_start=?,updated_at=? WHERE id=?',
                                           (json.dumps({'policy': policy, 'preview': group_preview}), policy['revision'], iso(earliest), time.time(), existing['id']))
                    run = run or dict(existing)
                    continue
                today = datetime.now(timezone.utc).date().isoformat()
                count = connection.execute("SELECT COUNT(*) FROM automation_runs WHERE policy_id=? AND date(created_at,'unixepoch')=?", (identifier, today)).fetchone()[0]
                if count >= policy['limits']['max_runs_per_day']:
                    result['state'], result['reason'] = 'budget_blocked', 'Policy reached its daily run limit'
                    break
                run_id, timestamp = uuid.uuid4().hex, time.time()
                connection.execute('INSERT INTO automation_runs(id,policy_id,policy_revision,owner_id,episode_key,state,reason,payload,valid_start,valid_end,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                                   (run_id, identifier, policy['revision'], policy['owner_id'], episode_key, 'queued', 'Awaiting forecast validity and shared queue capacity',
                                    json.dumps({'policy': policy, 'preview': group_preview}), iso(earliest), iso(latest), timestamp, timestamp))
                run = run or dict(connection.execute('SELECT * FROM automation_runs WHERE id=?', (run_id,)).fetchone())
        connection.execute('UPDATE automation_policies SET last_check=?,last_decision=?,next_check=? WHERE id=?',
                           (time.time(), json.dumps({k: v for k, v in result.items() if k != 'run_domain'}), time.time() + 300, identifier))
    return {'decision': result, 'run': _run(run) if run else None}


def _run(row):
    if row is None:
        return None
    result = {key: value for key, value in dict(row).items() if key not in ('payload', 'episode_key', 'boot_id')}
    candidates = [value for value in (result.get('quiet_deadline'), result.get('hard_deadline')) if value]
    result['effective_stop'] = min(candidates, key=forecast_time) if candidates else None
    if result.get('quiet_deadline') and result.get('hard_deadline'):
        if result['state'] in ('queued', 'dispatching', 'running', 'cancelling'):
            result['stop_reason'] = result.get('stop_reason') or ('hard_runtime' if forecast_time(result['hard_deadline']) <= forecast_time(result['quiet_deadline']) else 'quiet_period')
    return result


def runs(actor=None):
    actor = actor or current_actor()
    with db(write=True) as connection:
        _schema(connection)
        from backend_api.services.usage_service import _schema as usage_schema
        usage_schema(connection)
        rows = connection.execute('''SELECT r.*,p.name policy_name FROM automation_runs r
            JOIN automation_policies p ON r.policy_id=p.id ORDER BY r.created_at DESC LIMIT 200''')
        output = []
        for row in rows:
            attempts = connection.execute('SELECT COUNT(*),COALESCE(SUM(rows_received),0) FROM provider_attempts WHERE run_id=?', (row['id'],)).fetchone()
            output.append({**_run(row), 'requests': attempts[0], 'provider_rows_received': attempts[1],
                           'can_cancel': actor['is_admin'] or actor['id'] == row['owner_id']})
        return output


def cancel_run(identifier, *, actor=None):
    actor = actor or current_actor()
    with db(write=True) as connection:
        _schema(connection)
        row = connection.execute('SELECT * FROM automation_runs WHERE id=?', (identifier,)).fetchone()
        if not row:
            raise ControlError('Run not found', 404)
        if row['owner_id'] != actor['id'] and not actor['is_admin']:
            raise ControlError('Only the owner or maintainer can stop this run', 403)
        if row['state'] in ('queued', 'dispatching'):
            connection.execute("UPDATE automation_runs SET state='cancelled',reason='Stopped by owner',updated_at=? WHERE id=?", (time.time(), identifier))
        elif row['state'] == 'running':
            connection.execute("UPDATE automation_runs SET state='cancelling',reason='Stop requested by owner',updated_at=? WHERE id=?", (time.time(), identifier))
    if row['state'] == 'running' and row['job_id']:
        from backend_api.services.job_service import JobService
        JobService.cancel_job(row['project_key'], row['job_id'])
    return next(run for run in runs(actor) if run['id'] == identifier)


def _refresh_run(selected, *, client=None, activity_client=None, now=None):
    """Free, current forecast confirmation immediately before paid admission."""
    from shapely.geometry import mapping, shape
    from shapely.ops import unary_union
    policy = get_policy(selected['policy_id'])
    if selected.get('activity_mode'):
        from backend_api.services.activity_automation import refresh_run
        return refresh_run(selected, policy, client=activity_client, outlook_client=client, now=now)
    previous = json.loads(selected['payload'])
    original = previous.get('trigger_matches') or previous['preview']['matches']
    enabled = [match for match in original if policy[f'day{match["day"]}']['enabled']]
    if not enabled:
        return None, 'clear', 'The triggering outlook day is disabled'
    # Admission only happens inside the intent's validity period, which is
    # covered by the current Day 1 feed. A prior Day 2 intent keeps its Day 2
    # threshold; it never trusts a cached, superseded Day 2 polygon. Independent
    # future-day outages cannot block a verified current-period trigger.
    threshold = min(policy[f'day{match["day"]}']['probability'] for match in enabled)
    confirmation = {**policy, 'day1': {'enabled': True, 'probability': threshold},
                    'day2': {'enabled': False, 'probability': threshold}}
    result = preview_policy(confirmation, client=client, now=now)
    matches = [match for match in result['matches'] if match['expire'] == selected['valid_end']]
    if result['state'] == 'unavailable':
        return None, 'unavailable', result['reason']
    if not matches:
        return None, 'clear', 'Current tornado outlook no longer qualifies for this queued period'
    current = [match for match in matches if forecast_time(match['valid']) <= now]
    if not current:
        return None, 'scheduled', 'Current outlook period is not yet valid'
    geometry = unary_union([shape(feature['geometry']) for match in current for feature in match['geojson']['features']])
    result = {**result, 'matches': current, 'run_domain': {'type': 'FeatureCollection', 'features': [
        {'type': 'Feature', 'properties': {'hazard_type': 'tornado', 'name': policy['aoi_name']}, 'geometry': mapping(geometry)}]}}
    return {'policy': policy, 'preview': result, 'trigger_matches': original}, 'qualified', result['reason']


def reconcile_runs():
    from backend_api.services.job_service import JobService
    with db(write=True) as connection:
        _schema(connection)
        rows = [dict(row) for row in connection.execute("SELECT * FROM automation_runs WHERE state IN ('running','cancelling')")]
    for row in rows:
        job = JobService.get_job(row['project_key'], row['job_id']) if row['job_id'] else None
        if row['job_id'] and job is None:
            with db(write=True) as connection:
                connection.execute("UPDATE automation_runs SET state='uncertain',reason='Execution metadata is missing; reconcile before retry',stop_reason='metadata_missing',updated_at=? WHERE id=?", (time.time(), row['id']))
            continue
        if job and not job.get('worker_active') and job['status'] in ('completed', 'failed', 'cancelled'):
            from backend_api.services.usage_service import uncertain_for_run
            state = 'uncertain' if uncertain_for_run(row['id']) else job['status']
            result = job.get('result') or {}
            stopped_by = (result.get('summary') or {}).get('stop_reason')
            reason = result.get('error') or job.get('error') or ('Collection ended: ' + stopped_by.replace('_', ' ') if stopped_by else 'Collection finalized')
            with db(write=True) as connection:
                connection.execute('UPDATE automation_runs SET state=?,reason=?,records=?,stop_reason=?,updated_at=? WHERE id=?',
                                   (state, reason, (result.get('counts') or {}).get('raw', 0), stopped_by, time.time(), row['id']))



def dispatch_once(*, now=None, client=None, activity_client=None):
    """Claim one freshly confirmed intent before any paid task."""
    from backend_api.utils.execution_pause import execution_paused
    from backend_api.services.streaming_lifecycle import shutting_down
    if shutting_down():
        return None
    if execution_paused():
        return None
    if os.getenv('QUEUE_DISPATCH_ENABLED', 'true').lower() not in ('true', '1'):
        return None
    reconcile_runs()
    from backend_api.services.stream_rule_service import pending as pending_rules
    key = os.getenv('TWITTERAPIIO_KEY', '')
    if key and pending_rules(key):
        with db(write=True) as connection:
            _schema(connection)
            connection.execute("UPDATE automation_runs SET reason='Waiting for owned streaming-rule cleanup' WHERE state='queued'")
        return None
    from backend_api.services.job_service import JobService, JobType
    from backend_api.services.project_service import ProjectService
    from backend_api.services.domain_service import DomainService
    from backend_api.utils.domain_bounds import resolve_project_domain
    now = now or datetime.now(timezone.utc)
    # Manual work keeps priority and the shared provider socket is never
    # multiplied by AOI. Automated collections use the bounded polling path.
    from backend_api.routes.streaming import _sessions, _sessions_lock
    with _sessions_lock:
        if any(session.is_running or not session._finalized_event.is_set() for session in _sessions.values()):
            return None
    for project in ProjectService.list_projects():
        if any(not (job.get('config') or {}).get('_automation_run_id') for job in JobService.get_active_jobs(project['key'])):
            return None
    with db(write=True) as connection:
        _schema(connection)
        if connection.execute("SELECT 1 FROM automation_runs WHERE state IN ('running','dispatching','cancelling')").fetchone():
            return None
        selected = None
        for row in connection.execute("SELECT r.*,p.enabled FROM automation_runs r JOIN automation_policies p ON r.policy_id=p.id WHERE r.state='queued' ORDER BY r.created_at"):
            if not row['enabled'] or forecast_time(row['valid_end']) <= now or (row['quiet_deadline'] and forecast_time(row['quiet_deadline']) <= now):
                connection.execute("UPDATE automation_runs SET state='skipped',reason='Disabled or expired outlook',updated_at=? WHERE id=?", (time.time(), row['id']))
            elif forecast_time(row['valid_start']) <= now and row['dispatch_after'] <= time.time():
                selected = dict(row)
                break
        if selected is None:
            return None
    # No database or project lock is held while fetching free source data.
    refreshed, confirmation, reason = _refresh_run(selected, client=client, activity_client=activity_client, now=now)
    with db(write=True) as connection:
        if confirmation != 'qualified':
            connection.execute('UPDATE automation_runs SET state=?,reason=?,dispatch_after=?,updated_at=? WHERE id=? AND state=\'queued\'',
                               ('skipped' if confirmation == 'clear' else 'queued', reason, time.time() + 300, time.time(), selected['id']))
            return None
        latest = connection.execute('SELECT enabled,revision FROM automation_policies WHERE id=?', (selected['policy_id'],)).fetchone()
        if not latest['enabled'] or latest['revision'] != refreshed['policy']['revision']:
            return None
        if connection.execute("SELECT 1 FROM automation_runs WHERE state IN ('running','dispatching','cancelling') AND id<>?", (selected['id'],)).fetchone():
            return None
        selected['payload'] = json.dumps(refreshed)
        selected['policy_revision'] = refreshed['policy']['revision']
        frozen = refreshed['policy']
        today = datetime.now(timezone.utc).date().isoformat()
        count = connection.execute("SELECT COUNT(*) FROM automation_dispatches WHERE policy_id=? AND date(created_at,'unixepoch')=?", (selected['policy_id'], today)).fetchone()[0]
        if count >= frozen['limits']['max_runs_per_day']:
            connection.execute("UPDATE automation_runs SET state='skipped',reason='Daily execution limit reached',updated_at=? WHERE id=?", (time.time(), selected['id']))
            return None
        changed = connection.execute("UPDATE automation_runs SET state='dispatching',payload=?,policy_revision=?,boot_id=?,dispatched_at=?,updated_at=? WHERE id=? AND state='queued'", (selected['payload'], selected['policy_revision'], BOOT_ID, time.time(), time.time(), selected['id'])).rowcount
        if not changed:
            return None
        if selected['activity_mode']:
            from backend_api.services.activity_automation import accept_dispatch
            accept_dispatch(connection, selected, refreshed, now)
        else:
            hard = min(forecast_time(selected['valid_end']), now + timedelta(seconds=frozen['limits']['max_runtime_seconds']))
            selected['hard_deadline'] = iso(hard)
            connection.execute('UPDATE automation_runs SET hard_deadline=? WHERE id=?', (iso(hard), selected['id']))
        connection.execute('INSERT INTO automation_dispatches VALUES(?,?,?,?)', (uuid.uuid4().hex, selected['id'], selected['policy_id'], time.time()))
    try:
        payload = json.loads(selected['payload'])
        policy = payload['policy']
        # An execution intent owns a dedicated project; manual projects and
        # annotation layers are never repurposed by a forecast update.
        project = ProjectService.create_project('Auto tornado ' + policy['name'] + ' ' + now.strftime('%Y%m%d'))
        key = project['key']
        register_project(key, Actor(policy['owner_id'], policy['owner_name'], 'automation'))
        with db(write=True) as connection:
            connection.execute('UPDATE automation_runs SET project_key=? WHERE id=?', (key, selected['id']))
        from backend_api.services.tweet_storage import atomic_json_write
        from backend_api.utils.project_config import get_project_dir
        atomic_json_write(get_project_dir(key) / 'automation_origin.json', {
            'schema_version': 1, 'run_id': selected['id'], 'project_key': key,
            'policy_id': policy['id'], 'policy_revision': selected['policy_revision'],
            'captured_at': iso(now), 'policy': policy, 'forecast': payload['preview'],
            'trigger_matches': payload.get('trigger_matches', payload['preview']['matches']),
        })
        end = forecast_time(selected['hard_deadline'])
        config = {'mode': 'realtime', 'start_time': iso(max(now - timedelta(seconds=180), forecast_time(selected['valid_start']))), 'end_time': iso(end)}
        DomainService.export_domain(payload['preview']['run_domain'], config, key)
        bounds, geometry = resolve_project_domain(key, require_executed=True)
        query = TORNADO_QUERY
        locations = policy['collection']['location_keywords']
        if locations:
            query += ' (' + ' OR '.join('"' + term + '"' for term in locations) + ')'
        if policy['collection']['media_required']:
            query += ' filter:media'
        runtime = {**config, 'project_key': key, 'query_mode': 'raw', 'raw_query': query,
                   'domain_bounds': bounds, 'domain_geometry': geometry,
                   'max_results': policy['limits']['max_results_per_run'], 'max_results_per_poll': 100,
                   'poll_max_lifetime_seconds': policy['limits']['max_runtime_seconds'],
                   'poll_interval_seconds': 45, 'poll_window_seconds': 180, 'searches_per_minute': 10,
                   'media_required': policy['collection']['media_required'], 'min_likes': policy['collection']['min_likes'],
                   'severe_weather_only': True, '_automation_hazard': 'tornado',
                   '_actor_id': policy['owner_id'], '_actor_name': policy['owner_name'],
                   '_automation_policy_id': policy['id'], '_automation_run_id': selected['id'],
                   '_automation_max_requests_per_day': policy['limits']['max_requests_per_day']}
        job, active = JobService.create_job_if_none_active(key, JobType.TWEET_COLLECTION, runtime)
        if active:
            raise RuntimeError('Automated project already has active work')
        with db(write=True) as connection:
            current = connection.execute('SELECT enabled,revision FROM automation_policies WHERE id=?', (policy['id'],)).fetchone()
            run_state = connection.execute('SELECT state FROM automation_runs WHERE id=?', (selected['id'],)).fetchone()['state']
            if not current['enabled'] or current['revision'] != selected['policy_revision'] or run_state != 'dispatching':
                connection.execute("UPDATE automation_runs SET state='cancelled',project_key=?,job_id=?,reason='Policy or run stopped before dispatch',updated_at=? WHERE id=?", (key, job['job_id'], time.time(), selected['id']))
                launch = False
            else:
                connection.execute("UPDATE automation_runs SET state='running',project_key=?,job_id=?,reason='Collection queued',updated_at=? WHERE id=?",
                                   (key, job['job_id'], time.time(), selected['id']))
                launch = True
        if not launch:
            JobService.cancel_job(key, job['job_id'])
            return None
        JobService.run_in_background(project_key=key, job_id=job['job_id'], target=_run_collection,
                                     args=(key, job['job_id'], runtime))
        return selected['id']
    except Exception as exc:
        with db(write=True) as connection:
            connection.execute("UPDATE automation_runs SET state='failed',reason=?,updated_at=? WHERE id=?", (str(exc)[:500], time.time(), selected['id']))
        logger.exception('Automated dispatch failed')
        return None


def _run_collection(project_key, job_id, config):
    # The durable worker may have waited after admission. Confirm again at
    # actual start; never spend against an obsolete queued polygon snapshot.
    with db() as connection:
        row = connection.execute('SELECT * FROM automation_runs WHERE id=?', (config['_automation_run_id'],)).fetchone()
        selected = dict(row) if row else None
    if not selected or selected['state'] != 'running':
        return {'success': False, 'error': 'Automated run was stopped before worker start'}
    refreshed, state, reason = _refresh_run(selected, now=datetime.now(timezone.utc))
    if state != 'qualified':
        return {'success': False, 'error': 'Current tornado forecast could not confirm worker start: ' + reason}
    if selected.get('activity_mode'):
        from backend_api.services.activity_automation import record_worker_refresh
        record_worker_refresh(selected['id'], refreshed)
    from backend_api.services.spc_service import area_geometry
    current = area_geometry(refreshed['preview']['run_domain'])
    original = config.get('domain_geometry')
    original = getattr(original, 'context', original)
    if original is None or not original.equals(current):
        return {'success': False, 'error': 'Tornado overlap changed while queued; review the updated forecast before retrying'}
    from backend_api.routes.tweets import _background_collect
    return _background_collect(project_key, job_id, config)


def manual_takeover_allowed(project_key):
    with db(write=True) as connection:
        _schema(connection)
        return connection.execute("SELECT 1 FROM automation_runs r JOIN automation_policies p ON p.id=r.policy_id WHERE r.project_key=? AND (p.enabled=1 OR r.state IN ('queued','dispatching','running','cancelling'))", (project_key,)).fetchone() is None


def retry_run(identifier, *, actor=None):
    actor = actor or current_actor()
    with db(write=True) as connection:
        _schema(connection)
        row = connection.execute('SELECT r.*,p.enabled FROM automation_runs r JOIN automation_policies p ON p.id=r.policy_id WHERE r.id=?', (identifier,)).fetchone()
        if not row:
            raise ControlError('Run not found', 404)
        if row['owner_id'] != actor['id'] and not actor['is_admin']:
            raise ControlError('Only the creator or maintainer may retry this run', 403)
        from backend_api.services.usage_service import uncertain_for_run
        # Query outside this transaction below to avoid nesting SQLite writers.
        saved = dict(row)
    if uncertain_for_run(identifier):
        raise ControlError('Provider outcome is uncertain. Reconcile provider activity before creating a new execution intent.', 409)
    now = datetime.now(timezone.utc)
    if (saved['state'] != 'failed' or not saved['enabled'] or forecast_time(saved['valid_end']) <= now
            or (saved['quiet_deadline'] and forecast_time(saved['quiet_deadline']) <= now)):
        raise ControlError('Only a known failed run from an enabled, still-valid policy can be retried', 409)
    with db(write=True) as connection:
        changed = connection.execute("UPDATE automation_runs SET state='queued',reason='Explicit owner retry',job_id=NULL,project_key=NULL,updated_at=? WHERE id=? AND state='failed'", (time.time(), identifier)).rowcount
        if not changed:
            raise ControlError('Run changed; reload before retrying', 409)
    return next(run for run in runs(actor) if run['id'] == identifier)


def status(actor=None):
    from backend_api.services.usage_service import summary
    from backend_api.utils.execution_pause import execution_pause_status
    actor = actor or current_actor()
    with db(write=True) as connection:
        _schema(connection)
        counts = {row['state']: row['total'] for row in connection.execute('SELECT state,COUNT(*) total FROM automation_runs GROUP BY state')}
        policies_count = connection.execute('SELECT COUNT(*) FROM automation_policies WHERE enabled=1').fetchone()[0]
        checks = [dict(row) for row in connection.execute('SELECT id,name,last_check,last_decision FROM automation_policies ORDER BY updated_at DESC LIMIT 50')]
    return {'enabled_policies': policies_count, 'scheduler_enabled': os.getenv('AUTOMATION_SCHEDULER_ENABLED', 'true').lower() in ('true', '1'),
            'execution_hold': execution_pause_status(), 'dispatch_enabled': os.getenv('QUEUE_DISPATCH_ENABLED', 'true').lower() in ('true', '1'),
            'queued': counts.get('queued', 0), 'running': sum(counts.get(state, 0) for state in ('running','dispatching','cancelling')), 'uncertain': counts.get('uncertain', 0),
            'last_check': max((row['last_check'] or 0 for row in checks), default=0) or None,
            'source_status': checks, 'account_budget': summary(actor['id'], include_all=actor['is_admin'])}


def start_coordinator(app):
    global _coordinator
    if app.config.get('TESTING') or os.getenv('PYTEST_CURRENT_TEST'):
        return
    with _coordinator_lock:
        if _coordinator is not None and _coordinator.is_alive():
            return
        with db(write=True) as connection:
            _schema(connection)
            connection.execute("UPDATE automation_runs SET state='uncertain',reason='Process restarted during execution; reconcile before retry',updated_at=? WHERE state IN ('running','dispatching','cancelling') AND COALESCE(boot_id,'')<>?", (time.time(), BOOT_ID))
        if os.getenv('AUTOMATION_SCHEDULER_ENABLED', 'true').lower() not in ('true', '1'):
            return
        def loop():
            while True:
                try:
                    with app.app_context():
                        with db(write=True) as connection:
                            pending = [row['id'] for row in connection.execute('SELECT id FROM automation_policies WHERE enabled=1 AND next_check<=?', (time.time(),))]
                        from backend_api.services.streaming_lifecycle import shutting_down
                        if shutting_down():
                            return
                        for identifier in pending:
                            try:
                                evaluate(identifier, actor={'id': 'service:system', 'name': 'SPC coordinator', 'is_admin': True}, coordinator=True)
                            except Exception:
                                logger.exception('SPC policy evaluation failed')
                        dispatch_once()
                except Exception:
                    logger.exception('SPC coordinator tick failed')
                time.sleep(5)
        _coordinator = threading.Thread(target=loop, daemon=True, name='spc-tornado-coordinator')
        _coordinator.start()
