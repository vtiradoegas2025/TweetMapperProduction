"""Read-only shared-worker health and actor-aware job operations."""
import shutil
from flask import Blueprint, jsonify
from backend_api.services.identity_service import current_actor
from backend_api.services.project_service import ProjectService
from backend_api.services.job_service import JobService, MAX_CONCURRENT_JOBS, MAX_CONCURRENT_JOBS_PER_ACTOR
from backend_api.services import automation_service, durable_queue, usage_service
from backend_api.utils.project_config import get_projects_base_dir

bp = Blueprint('operations', __name__)


@bp.get('/status')
def status():
    actor = current_actor()
    jobs = []
    for project in ProjectService.list_projects():
        for job in JobService.list_jobs(project['key'], limit=20):
            # Runtime geometry, raw searches and unrelated provider payloads
            # have no place in the shared overview.
            jobs.append({key: value for key, value in job.items() if key != 'config'} | {
                'can_cancel': actor['is_admin'] or job.get('actor_id') == actor['id'],
                'automatic': bool((job.get('config') or {}).get('_automation_run_id'))})
    jobs.sort(key=lambda job: job['created_at'], reverse=True)
    root = get_projects_base_dir()
    root.mkdir(parents=True, exist_ok=True)
    disk = shutil.disk_usage(root)
    auto = automation_service.status(actor)
    from backend_api.services.stream_rule_service import status as stream_cleanup_status
    cleanup = stream_cleanup_status()
    checks = auto['source_status']
    checked = [check for check in checks if check.get('last_check')]
    if checked:
        import json
        recent = max(checked, key=lambda check: check['last_check'])
        decision = json.loads(recent.get('last_decision') or '{}')
        spc = {'state': decision.get('state', 'unknown'), 'last_check': recent['last_check'],
               'reason': decision.get('reason', 'See Autopilot policy checks')}
    else:
        spc = {'state': 'not_checked', 'reason': 'No policy source check has been recorded'}
    return jsonify(success=True, status={
        'identity': actor, 'capacity': {'max_concurrent_jobs': MAX_CONCURRENT_JOBS, 'max_concurrent_jobs_per_analyst': MAX_CONCURRENT_JOBS_PER_ACTOR, 'queue_limit': durable_queue.QUEUE_LIMIT},
        'queue': durable_queue.summary(), 'jobs': jobs[:200],
        'disk': {'total_bytes': disk.total, 'free_bytes': disk.free, 'used_bytes': disk.used},
        'budgets': usage_service.summary(actor['id'], include_all=actor['is_admin']),
        'execution_hold': auto['execution_hold'], 'dispatch_enabled': auto['dispatch_enabled'],
        'providers': {'spc': spc, 'twitter_stream_cleanup': cleanup}, 'last_backup': None})
