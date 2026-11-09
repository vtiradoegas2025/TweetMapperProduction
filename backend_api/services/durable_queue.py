"""Bounded, durable background intent queue for the single application worker.

Only intents never dispatched are resumed. Interrupted work requires operator
reconciliation, since a provider may have accepted a request before the crash.
"""
import importlib
import json
import logging
import os
import threading
import time
import uuid

from backend_api.services.control_store import db

logger = logging.getLogger(__name__)
BOOT_ID = uuid.uuid4().hex
_lock = threading.RLock()
_thread = None
_local_targets = {}
QUEUE_LIMIT = 128


def _schema(connection):
    connection.execute('''CREATE TABLE IF NOT EXISTS durable_tasks(
      job_id TEXT PRIMARY KEY,project_key TEXT NOT NULL,actor_id TEXT NOT NULL,
      job_type TEXT NOT NULL,target_module TEXT NOT NULL,target_name TEXT NOT NULL,
      arguments TEXT NOT NULL,state TEXT NOT NULL,priority INTEGER NOT NULL,
      type_limit INTEGER,created_at REAL NOT NULL,updated_at REAL NOT NULL,
      boot_id TEXT,reason TEXT)''')


def _encode(value):
    if hasattr(value, 'context') and hasattr(value.context, 'wkb_hex'):
        return {'__prepared_geometry__': value.context.wkb_hex}
    if isinstance(value, (tuple, list)):
        return [_encode(item) for item in value]
    if isinstance(value, dict):
        return {key: _encode(item) for key, item in value.items()}
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    raise TypeError('Unsupported durable task argument: ' + type(value).__name__)


def _decode(value):
    if isinstance(value, dict) and set(value) == {'__prepared_geometry__'}:
        from shapely import wkb
        from shapely.prepared import prep
        return prep(wkb.loads(value['__prepared_geometry__'], hex=True))
    if isinstance(value, dict):
        return {key: _decode(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_decode(item) for item in value]
    return value


def count_queued():
    with db(write=True) as connection:
        _schema(connection)
        return connection.execute("SELECT COUNT(*) FROM durable_tasks WHERE state='queued'").fetchone()[0]


def is_queued(job_id):
    with db(write=True) as connection:
        _schema(connection)
        return connection.execute("SELECT 1 FROM durable_tasks WHERE job_id=? AND state='queued'", (job_id,)).fetchone() is not None


def enqueue(project_key, job_id, target, args, kwargs):
    from backend_api.services.job_service import JobService, JobCapacityError
    from backend_api.utils.project_config import get_project_dir
    if not (get_project_dir(project_key) / 'manifest.json').is_file():
        logger.info('Discarding launch for deleted project %s', project_key)
        return
    job = JobService._load_job(project_key, job_id)
    if not job or job['status'] in ('completed', 'failed', 'cancelled'):
        return
    config = job.get('config') or {}
    payload = json.dumps(_encode({'args': args, 'kwargs': kwargs}))
    module, name = target.__module__, target.__qualname__
    with db(write=True) as connection:
        _schema(connection)
        if connection.execute('SELECT 1 FROM durable_tasks WHERE job_id=?', (job_id,)).fetchone():
            return
        if connection.execute("SELECT COUNT(*) FROM durable_tasks WHERE state='queued'").fetchone()[0] >= QUEUE_LIMIT:
            raise JobCapacityError('The pending queue is full (128 jobs). Cancel pending work or retry later.')
        connection.execute('INSERT INTO durable_tasks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                           (job_id, project_key, job['actor_id'], job['type'], module, name, payload,
                            'queued', 10 if config.get('_automation_run_id') else 0,
                            config.get('_queue_type_limit'), time.time(), time.time(), None, None))
    _local_targets[job_id] = target
    process_once()


def cancel(job_id):
    with db(write=True) as connection:
        _schema(connection)
        connection.execute("UPDATE durable_tasks SET state='cancelled',updated_at=? WHERE job_id=? AND state='queued'", (time.time(), job_id))


def process_once():
    from backend_api.services.streaming_lifecycle import shutting_down
    if shutting_down():
        return
    from backend_api.utils.execution_pause import execution_paused
    if execution_paused():
        return
    if os.getenv('QUEUE_DISPATCH_ENABLED', 'true').lower() not in ('true', '1'):
        return
    from backend_api.services import job_service as jobs
    service = jobs.JobService
    with _lock:
        with db(write=True) as connection:
            _schema(connection)
            candidates = [dict(row) for row in connection.execute("SELECT * FROM durable_tasks WHERE state IN ('queued','running') ORDER BY (priority - MIN(20, (? - created_at)/60)), created_at", (time.time(),))]
        for row in candidates:
            key, identifier = row['project_key'], row['job_id']
            job = service._load_job(key, identifier)
            worker = jobs._running_jobs.get(identifier)
            live = bool(worker and worker.is_alive())
            if not job or (job['status'] in jobs._TERMINAL_STATUSES and not live):
                with db(write=True) as connection:
                    connection.execute('UPDATE durable_tasks SET state=?,updated_at=? WHERE job_id=?', (job['status'] if job else 'failed', time.time(), identifier))
                _local_targets.pop(identifier, None)
                continue
            if row['state'] != 'queued':
                continue
            with jobs.collection_start_lock, jobs._job_create_lock:
                service._prune_active_jobs()
                other = {jid: meta for jid, meta in jobs._active_jobs.items() if jid != identifier}
                if len(other) >= jobs.MAX_CONCURRENT_JOBS:
                    continue
                actor_live = sum((service._load_job(key, jid) or {}).get('actor_id') == row['actor_id']
                                 for jid, (key, _) in other.items())
                if actor_live >= jobs.MAX_CONCURRENT_JOBS_PER_ACTOR:
                    continue
                if row['type_limit'] and sum(meta[1] == row['job_type'] for meta in other.values()) >= row['type_limit']:
                    continue
                jobs._active_jobs[identifier] = (key, row['job_type'])
            service.update_job_status(key, identifier, jobs.JobStatus.PENDING,
                                      progress={'message': 'Dispatching queued work'})
            with db(write=True) as connection:
                changed = connection.execute("UPDATE durable_tasks SET state='running',boot_id=?,updated_at=? WHERE job_id=? AND state='queued'", (BOOT_ID, time.time(), identifier)).rowcount
            if not changed:
                jobs._active_jobs.pop(identifier, None)
                continue
            try:
                target = _local_targets.get(identifier)
                if target is None:
                    if not row['target_module'].startswith('backend_api.') or '<locals>' in row['target_name']:
                        raise RuntimeError('Task target cannot be safely recovered')
                    target = importlib.import_module(row['target_module'])
                    for part in row['target_name'].split('.'):
                        target = getattr(target, part)
                payload = _decode(json.loads(row['arguments']))
                service._run_immediate(key, identifier, target, tuple(payload['args']), payload['kwargs'])
            except Exception as exc:
                jobs._active_jobs.pop(identifier, None)
                service.update_job_status(key, identifier, jobs.JobStatus.FAILED, error=str(exc))


def recover():
    from backend_api.services.job_service import JobService, JobStatus
    with db(write=True) as connection:
        _schema(connection)
        interrupted = [dict(row) for row in connection.execute("SELECT * FROM durable_tasks WHERE state='running' AND COALESCE(boot_id,'')<>?", (BOOT_ID,))]
        connection.execute("UPDATE durable_tasks SET state='uncertain',reason='Process restarted after dispatch; reconcile before retry',updated_at=? WHERE state='running' AND COALESCE(boot_id,'')<>?", (time.time(), BOOT_ID))
    for row in interrupted:
        JobService.update_job_status(row['project_key'], row['job_id'], JobStatus.FAILED,
                                     error='Execution interrupted; provider outcome uncertain. No automatic retry.')


def summary():
    with db(write=True) as connection:
        _schema(connection)
        return {row['state']: row['count'] for row in connection.execute('SELECT state,COUNT(*) count FROM durable_tasks GROUP BY state')}


def start(app):
    global _thread
    if app.config.get('TESTING') or os.getenv('PYTEST_CURRENT_TEST'):
        return
    with _lock:
        if _thread and _thread.is_alive():
            return
        recover()
        def loop():
            while True:
                try:
                    with app.app_context():
                        process_once()
                except Exception:
                    logger.exception('Background queue tick failed')
                time.sleep(1)
        _thread = threading.Thread(target=loop, name='durable-job-queue', daemon=True)
        _thread.start()
