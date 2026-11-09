"""Durable, conservative accounting for shared Twitter provider requests.

Reserve before an HTTP attempt. A transport timeout remains uncertain; it is
never silently released or automatically replayed by Autopilot after restart.
Request limits are enforceable. They are not a promise about provider dollars.
"""
from datetime import datetime, timezone
import json
import os
import time
import uuid

from backend_api.services.control_store import db


class ProviderBudgetError(RuntimeError):
    pass


class ProviderAttemptUncertain(RuntimeError):
    pass


def _integer(name, default):
    try:
        return max(1, int(os.getenv(name, str(default))))
    except (ValueError, TypeError):
        return default


def _schema(connection):
    connection.execute('''CREATE TABLE IF NOT EXISTS provider_attempts(
      id TEXT PRIMARY KEY,day TEXT NOT NULL,actor_id TEXT NOT NULL,policy_id TEXT,
      run_id TEXT,kind TEXT NOT NULL,state TEXT NOT NULL,rows_received INTEGER NOT NULL DEFAULT 0,
      created_at REAL NOT NULL,finished_at REAL,detail TEXT)''')
    connection.execute('CREATE INDEX IF NOT EXISTS attempts_day ON provider_attempts(day,policy_id)')


def reserve(context=None, kind='search', *, enforce_budget=True):
    from backend_api.services.streaming_lifecycle import shutting_down
    if enforce_budget and shutting_down():
        raise ProviderBudgetError('Application is stopping; no new provider requests are allowed')
    from backend_api.utils.execution_pause import execution_paused
    if enforce_budget and execution_paused():
        raise ProviderBudgetError('Storage restore holds provider execution until the maintainer reconciles the restored work and budget ledger')
    if enforce_budget:
        from backend_api.services.stream_rule_service import pending
        key = os.getenv('TWITTERAPIIO_KEY', '')
        if key and pending(key):
            raise ProviderBudgetError('Owned streaming-rule cleanup is pending; resolve it before starting more paid provider work')
    context = context or {}
    today = datetime.now(timezone.utc).date().isoformat()
    account_limit = _integer('TWITTER_ACCOUNT_MAX_REQUESTS_PER_DAY', 2000)
    manual_reserve = min(account_limit, _integer('TWITTER_MANUAL_REQUEST_RESERVE', 100))
    automatic = bool(context.get('policy_id'))
    with db(write=True) as connection:
        _schema(connection)
        if automatic:
            if connection.execute("SELECT 1 FROM provider_attempts WHERE run_id=? AND state IN ('in_flight','response_received','uncertain')", (context.get('run_id'),)).fetchone():
                raise ProviderAttemptUncertain('An earlier provider attempt is uncertain; automatic replay is disabled')
            policy = connection.execute('SELECT enabled,payload,owner_id FROM automation_policies WHERE id=?', (context['policy_id'],)).fetchone()
            run = connection.execute('SELECT state,valid_end,owner_id,quiet_deadline,hard_deadline FROM automation_runs WHERE id=? AND policy_id=?', (context.get('run_id'), context['policy_id'])).fetchone()
            from backend_api.services.spc_service import forecast_time
            if not policy or not policy['enabled'] or not run or run['state'] != 'running' or forecast_time(run['valid_end']) <= datetime.now(timezone.utc):
                raise ProviderBudgetError('Autopilot policy is paused, expired, or no longer running')
            if context.get('actor_id') != policy['owner_id'] or context.get('actor_id') != run['owner_id']:
                raise ProviderBudgetError('Automatic request attribution does not match the policy and run owner')
            deadlines = [forecast_time(value) for value in (run['quiet_deadline'], run['hard_deadline']) if value]
            if deadlines and datetime.now(timezone.utc) >= min(deadlines):
                raise ProviderBudgetError('Automated collection reached its quiet-period or hard deadline')
        account_count = connection.execute('SELECT COUNT(*) FROM provider_attempts WHERE day=?', (today,)).fetchone()[0]
        ceiling = account_limit - manual_reserve if automatic else account_limit
        if enforce_budget and account_count >= ceiling:
            raise ProviderBudgetError('The shared daily provider request budget is exhausted; automatic work preserves manual-use headroom')
        if automatic and enforce_budget:
            count = connection.execute('SELECT COUNT(*) FROM provider_attempts WHERE day=? AND policy_id=?',
                                       (today, context['policy_id'])).fetchone()[0]
            current_limit = json.loads(policy['payload'])['limits']['max_requests_per_day']
            if count >= min(current_limit, int(context.get('max_requests_per_day', 100))):
                raise ProviderBudgetError('This Autopilot policy reached its daily provider request limit')
        identifier = uuid.uuid4().hex
        connection.execute('INSERT INTO provider_attempts(id,day,actor_id,policy_id,run_id,kind,state,created_at) VALUES(?,?,?,?,?,?,?,?)',
                           (identifier, today, context.get('actor_id') or 'service:system', context.get('policy_id'),
                            context.get('run_id'), kind, 'in_flight', time.time()))
        return identifier


def complete(identifier, *, rows=0, state='completed', detail=None):
    with db(write=True) as connection:
        _schema(connection)
        connection.execute('UPDATE provider_attempts SET state=?,rows_received=?,finished_at=?,detail=? WHERE id=?',
                           (state, max(0, int(rows)), time.time(), str(detail or '')[:300], identifier))


def context_from_config(config):
    return {
        'actor_id': config.get('_actor_id') or 'service:system',
        'policy_id': config.get('_automation_policy_id'),
        'run_id': config.get('_automation_run_id'),
        'max_requests_per_day': config.get('_automation_max_requests_per_day', 100),
    }


def response_rows(data):
    if not isinstance(data, dict):
        return 0
    for key in ('tweets', 'data', 'items'):
        if isinstance(data.get(key), list):
            return len(data[key])
    return 0


def summary(actor_id=None, *, include_all=False):
    today = datetime.now(timezone.utc).date().isoformat()
    with db(write=True) as connection:
        _schema(connection)
        where, params = 'day=?', [today]
        if actor_id and not include_all:
            where += ' AND actor_id=?'
            params.append(actor_id)
        row = connection.execute(f'''SELECT COUNT(*) requests,COALESCE(SUM(rows_received),0) rows_received,
            COALESCE(SUM(CASE WHEN state IN ('uncertain','in_flight','response_received') THEN 1 ELSE 0 END),0) uncertain
            FROM provider_attempts WHERE {where}''', params).fetchone()
        total = connection.execute('SELECT COUNT(*) FROM provider_attempts WHERE day=?', (today,)).fetchone()[0]
        connection.execute('CREATE TABLE IF NOT EXISTS stream_deliveries(day TEXT,actor_id TEXT,rows_received INTEGER,created_at REAL)')
        stream = connection.execute('SELECT COALESCE(SUM(rows_received),0) FROM stream_deliveries WHERE day=?' + (' AND actor_id=?' if actor_id and not include_all else ''), [today, actor_id] if actor_id and not include_all else [today]).fetchone()[0]
    return {**dict(row), 'day': today, 'account_requests': total,
            'stream_rows_received': stream,
            'account_request_limit': _integer('TWITTER_ACCOUNT_MAX_REQUESTS_PER_DAY', 2000),
            'manual_request_reserve': _integer('TWITTER_MANUAL_REQUEST_RESERVE', 100),
            'billing_note': 'Counts include retries and returned duplicate rows. Provider pricing is external.'}


def record_stream_rows(context, rows):
    with db(write=True) as connection:
        connection.execute('CREATE TABLE IF NOT EXISTS stream_deliveries(day TEXT,actor_id TEXT,rows_received INTEGER,created_at REAL)')
        connection.execute('INSERT INTO stream_deliveries VALUES(?,?,?,?)',
                           (datetime.now(timezone.utc).date().isoformat(), (context or {}).get('actor_id', 'service:system'), rows, time.time()))


def uncertain_for_run(run_id):
    with db(write=True) as connection:
        _schema(connection)
        return connection.execute("SELECT COUNT(*) FROM provider_attempts WHERE run_id=? AND state IN ('uncertain','in_flight','response_received')", (run_id,)).fetchone()[0]
