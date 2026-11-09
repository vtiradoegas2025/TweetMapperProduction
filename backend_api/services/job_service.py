"""
Job Service
Manages background jobs for long-running operations like tweet collection.
Job metadata persists to filesystem so status can be recovered across reloads.
If the server restarts mid-job, orphaned jobs are marked failed gracefully.
"""
import json
import logging
import os
import socket
import threading
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend_api.utils.project_config import get_project_dir, validate_job_id

logger = logging.getLogger(__name__)


class JobStatus(Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class JobType(Enum):
    TWEET_COLLECTION = "tweet_collection"
    DAMAGE_SYNC = "damage_sync"
    RADAR_RENDER = "radar_render"


class JobCapacityError(RuntimeError):
    """Raised when the global concurrent-job cap (MAX_CONCURRENT_JOBS) is reached.

    Distinct from the per-project "already running" guard: routes map this to
    HTTP 503 (server busy — retry shortly), not 409 (Conflict).
    """


# In-memory registry of running jobs (for cancellation)
_running_jobs: Dict[str, threading.Thread] = {}
_job_cancel_flags: Dict[str, bool] = {}
_job_io_lock = threading.Lock()
# Serializes the "no active job? -> create one" sequence so two concurrent
# requests can't both pass the check and start duplicate collections (TOCTOU).
# Distinct from _job_io_lock (per-file I/O) so the two never deadlock: a holder
# of _job_create_lock calls get_active_jobs()/create_job(), which acquire
# _job_io_lock internally.
_job_create_lock = threading.Lock()
# Serializes collection registration with streaming starts and project deletion.
collection_start_lock = threading.RLock()

# Global cap on concurrently active (pending/running) background jobs across ALL
# projects. The per-project/per-type guard (create_job_if_none_active) stops one
# project from double-syncing; this bounds TOTAL fan-out so many projects/users
# can't saturate the single worker's CPU/memory or external-API quota at once.
# Tunable via the
# MAX_CONCURRENT_JOBS env var. In-memory: resets on restart and self-heals
# (slots are released as jobs reach a terminal state or their files disappear).
try:
    MAX_CONCURRENT_JOBS = max(1, int(os.environ.get('MAX_CONCURRENT_JOBS', '8')))
except (TypeError, ValueError):
    MAX_CONCURRENT_JOBS = 8
try:
    MAX_CONCURRENT_JOBS_PER_ACTOR = max(1, int(os.environ.get('MAX_CONCURRENT_JOBS_PER_ACTOR', '2')))
except (TypeError, ValueError):
    MAX_CONCURRENT_JOBS_PER_ACTOR = 2

# {job_id: (project_key, job_type_value)} for jobs counted against the global
# MAX_CONCURRENT_JOBS cap (and any per-type cap, e.g. heavy radar renders).
# Mutated under _job_create_lock at creation and discarded at every terminal
# transition (update_job_status) + when a worker thread exits; a check-time prune
# drops any whose file is gone/terminal so a crashed or test-abandoned job can't
# leak a slot.
_active_jobs: Dict[str, Tuple[str, str]] = {}
_TERMINAL_STATUSES = frozenset({
    JobStatus.COMPLETED.value,
    JobStatus.FAILED.value,
    JobStatus.CANCELLED.value,
})

# If a pending/running job has no live worker thread for this long,
# treat it as interrupted (e.g., server restart).
ORPHANED_JOB_GRACE_MINUTES = 5
JOB_HEARTBEAT_INTERVAL_SECONDS = 30


def _utcnow() -> datetime:
    """Return current UTC time as timezone-aware datetime."""
    return datetime.now(timezone.utc)


def _utcnow_iso() -> str:
    """Return current UTC timestamp in ISO-8601 with Z suffix."""
    return _utcnow().isoformat().replace('+00:00', 'Z')


class JobService:
    """Service for managing background jobs"""

    @staticmethod
    def _get_jobs_dir(project_key: str) -> Path:
        """Get the jobs directory for a project"""
        project_dir = get_project_dir(project_key)
        jobs_dir = project_dir / 'jobs'
        return jobs_dir

    @staticmethod
    def _get_job_path(project_key: str, job_id: str) -> Path:
        """Get the path to a specific job file"""
        validate_job_id(job_id)
        return JobService._get_jobs_dir(project_key) / f'{job_id}.json'

    @staticmethod
    def _save_job(project_key: str, job_data: Dict[str, Any]) -> None:
        """Save job data atomically to avoid partial/corrupt writes."""
        job_path = JobService._get_job_path(project_key, job_data['job_id'])
        job_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(job_data, indent=2, default=str)
        with _job_io_lock:
            fd, tmp_path = tempfile.mkstemp(
                prefix=f".{job_data['job_id']}.",
                suffix=".tmp",
                dir=str(job_path.parent),
            )
            try:
                with os.fdopen(fd, 'w') as f:
                    f.write(payload)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_path, job_path)
            finally:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)

    @staticmethod
    def _load_job(project_key: str, job_id: str) -> Optional[Dict[str, Any]]:
        """Load job data from file"""
        job_path = JobService._get_job_path(project_key, job_id)
        if not job_path.exists():
            return None
        try:
            with _job_io_lock:
                with open(job_path, 'r') as f:
                    return json.load(f)
        except (json.JSONDecodeError, IOError) as e:
            logger.error(f"Failed to load job {job_id}: {e}")
            return None

    @staticmethod
    def _parse_job_time(value: Optional[str]) -> Optional[datetime]:
        if not value:
            return None
        try:
            dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if dt.tzinfo is None:
                return dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except Exception:
            return None

    @staticmethod
    def _is_orphaned(job_data: Dict[str, Any], grace_minutes: int = ORPHANED_JOB_GRACE_MINUTES) -> bool:
        """Return True if active job has no live worker thread and is old enough."""
        status = job_data.get('status')
        if status not in (JobStatus.PENDING.value, JobStatus.RUNNING.value):
            return False
        if status == JobStatus.PENDING.value and job_data.get('config', {}).get('_durable_queue'):
            from backend_api.services.durable_queue import is_queued
            if is_queued(job_data['job_id']):
                return False

        job_id = job_data.get('job_id', '')
        thread = _running_jobs.get(job_id)
        if thread is not None and thread.is_alive():
            return False

        ref_time = (
            JobService._parse_job_time(job_data.get('updated_at')) or
            JobService._parse_job_time(job_data.get('started_at')) or
            JobService._parse_job_time(job_data.get('created_at'))
        )
        if not ref_time:
            return True

        return _utcnow() - ref_time > timedelta(minutes=max(1, grace_minutes))

    @staticmethod
    def _mark_orphaned_if_needed(project_key: str, job_data: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not job_data:
            return None
        if not JobService._is_orphaned(job_data):
            return job_data

        job_id = job_data.get('job_id', 'unknown')
        logger.warning(f"Marking orphaned job {job_id} as failed")
        updated = JobService.update_job_status(
            project_key,
            job_id,
            JobStatus.FAILED,
            progress={'message': 'Job interrupted (likely server restart/outage).'},
            error='Job interrupted before completion.',
        )
        return updated or job_data

    @staticmethod
    def create_job(
        project_key: str,
        job_type: JobType,
        config: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Create a new job.
        
        Args:
            project_key: Project identifier
            job_type: Type of job (e.g., TWEET_COLLECTION)
            config: Job configuration
        
        Returns:
            Job data dict with job_id
        """
        job_id = f"job_{_utcnow().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        
        job_data = {
            'job_id': job_id,
            'project_key': project_key,
            'actor_id': config.get('_actor_id') or config.get('actor_id') or 'service:system',
            'actor_name': config.get('_actor_name') or config.get('actor_name') or 'System',
            'type': job_type.value,
            'status': JobStatus.PENDING.value,
            'config': config,
            'progress': {
                'current': 0,
                'total': config.get('max_results', 0),
                'message': 'Job created, waiting to start...'
            },
            'result': None,
            'error': None,
            'created_at': _utcnow_iso(),
            'updated_at': _utcnow_iso(),
            'started_at': None,
            'completed_at': None,
            'cancel_requested': False,
            'worker_pid': None,
            'worker_host': None,
            'heartbeat_at': None,
        }
        
        JobService._save_job(project_key, job_data)
        logger.info(f"Created job {job_id} for project {project_key}")

        return job_data

    @staticmethod
    def _prune_active_jobs() -> int:
        """Drop finished/missing jobs from the global active set and return the
        live count. Caller must hold _job_create_lock. A pure status read (no
        orphan-marking side effects); an entry whose file is gone or whose status
        is terminal frees its slot, so a crashed or test-abandoned job can't pin
        the global cap forever."""
        for job_id, (project_key, _jtype) in list(_active_jobs.items()):
            thread = _running_jobs.get(job_id)
            if thread is not None and thread.is_alive():
                # Cancellation is a request, not proof the worker has stopped.
                # It may still be processing an HTTP response or finalizing.
                continue
            try:
                job = JobService._load_job(project_key, job_id)
            except Exception:
                job = None
            if job is None or job.get('status') in _TERMINAL_STATUSES:
                _active_jobs.pop(job_id, None)
        return len(_active_jobs)

    @staticmethod
    def create_job_if_none_active(
        project_key: str,
        job_type: JobType,
        config: Dict[str, Any],
        *,
        max_concurrent_for_type: Optional[int] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """Atomically create a job iff no active (pending/running) job of the
        same type exists for the project.

        Returns (job, None) when a job was created, or (None, active_job) when
        one is already running. The check and the create run under
        _job_create_lock so two concurrent requests can't both observe
        "no active jobs" and start duplicate collections — the TOCTOU that a
        bare get_active_jobs()-then-create_job() sequence allowed.

        Raises JobCapacityError when the global concurrent-job cap
        (MAX_CONCURRENT_JOBS) is already reached, so a burst of projects/users
        can't saturate the single worker at once.

        ``max_concurrent_for_type`` adds a stricter GLOBAL cap on jobs of this
        type (e.g. 1 for CPU/memory-heavy radar renders), independent of the
        per-project guard.
        """
        from backend_api.services.tweet_storage import file_lock

        # Share the project lock with deletion so the active-job check and
        # creation cannot race a project removal.
        project_dir = get_project_dir(project_key)
        with collection_start_lock, file_lock(project_dir), _job_create_lock:
            if not (project_dir / 'manifest.json').is_file():
                raise FileNotFoundError('Project not found')
            if job_type == JobType.TWEET_COLLECTION:
                from backend_api.routes.streaming import _get_session
                session = _get_session(project_key)
                if session is not None and (session.is_running or not session._finalized_event.is_set()):
                    return None, {'job_id': session.session_id, 'status': 'running', 'type': job_type.value}
            active = JobService.get_active_jobs(project_key, job_type)
            if active:
                return None, active[0]
            from backend_api.services.durable_queue import count_queued, QUEUE_LIMIT
            if count_queued() >= QUEUE_LIMIT:
                raise JobCapacityError('The pending job queue is full. Cancel pending work or retry later.')
            config = {**config, '_durable_queue': True, '_queue_type_limit': max_concurrent_for_type}
            job = JobService.create_job(project_key, job_type, config)
            return job, None

    @staticmethod
    def update_job_status(
        project_key: str,
        job_id: str,
        status: JobStatus,
        progress: Optional[Dict[str, Any]] = None,
        result: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Update job status and optionally progress/result.

        The entire load-check-mutate-save cycle is performed under
        _job_io_lock to prevent TOCTOU races between concurrent threads
        (e.g. heartbeat vs cancellation handler).

        Args:
            project_key: Project identifier
            job_id: Job ID
            status: New status
            progress: Progress update dict
            result: Result data (for completed jobs)
            error: Error message (for failed jobs)

        Returns:
            Updated job data or None if not found
        """
        with _job_io_lock:
            job_path = JobService._get_job_path(project_key, job_id)
            if not job_path.exists():
                logger.warning(f"Job {job_id} not found for update")
                return None
            try:
                with open(job_path, 'r') as f:
                    job_data = json.load(f)
            except (json.JSONDecodeError, IOError) as e:
                logger.error(f"Failed to load job {job_id}: {e}")
                return None

            current_status = job_data.get('status')
            terminal_statuses = {
                JobStatus.COMPLETED.value,
                JobStatus.FAILED.value,
                JobStatus.CANCELLED.value,
            }
            if current_status in terminal_statuses and status.value != current_status:
                logger.debug(
                    f"Ignoring stale job status transition for {job_id}: "
                    f"{current_status} -> {status.value}"
                )
                return job_data

            job_data['status'] = status.value

            if status == JobStatus.RUNNING and not job_data.get('started_at'):
                job_data['started_at'] = _utcnow_iso()
                job_data['worker_pid'] = os.getpid()
                job_data['worker_host'] = socket.gethostname()

            if status in [JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED]:
                job_data['completed_at'] = _utcnow_iso()
                if status == JobStatus.CANCELLED:
                    job_data['cancel_requested'] = True
                # Keep the slot until a live worker exits. In particular, a
                # cancellation must not permit another heavy render/collection
                # to start while the previous one is still unwinding.
                thread = _running_jobs.get(job_id)
                if thread is None or not thread.is_alive():
                    _active_jobs.pop(job_id, None)
            job_data['updated_at'] = _utcnow_iso()
            if status == JobStatus.RUNNING:
                job_data['heartbeat_at'] = job_data['updated_at']

            if progress:
                job_data['progress'] = {**job_data.get('progress', {}), **progress}

            if result:
                job_data['result'] = result

            if error:
                job_data['error'] = error

            # Atomic write while still holding the lock
            payload = json.dumps(job_data, indent=2, default=str)
            fd, tmp_path = tempfile.mkstemp(
                prefix=f".{job_data['job_id']}.",
                suffix=".tmp",
                dir=str(job_path.parent),
            )
            try:
                with os.fdopen(fd, 'w') as f:
                    f.write(payload)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_path, job_path)
            finally:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)

            return job_data

    @staticmethod
    def _heartbeat_job(project_key: str, job_id: str) -> None:
        """
        Refresh updated_at for active jobs so liveness survives multi-worker setups.
        """
        job_data = JobService._load_job(project_key, job_id)
        if not job_data:
            return

        if job_data.get('status') not in (JobStatus.PENDING.value, JobStatus.RUNNING.value):
            return

        JobService.update_job_status(project_key, job_id, JobStatus.RUNNING)

    @staticmethod
    def get_job(project_key: str, job_id: str) -> Optional[Dict[str, Any]]:
        """Get job by ID"""
        job_data = JobService._load_job(project_key, job_id)
        job_data = JobService._mark_orphaned_if_needed(project_key, job_data)
        if job_data is not None:
            worker = _running_jobs.get(job_id)
            job_data['worker_active'] = bool(worker and worker.is_alive())
        return job_data

    @staticmethod
    @contextmanager
    def inline_job(project_key: str, job_id: str):
        """Track synchronous collection work with the same guards as jobs."""
        from backend_api.services.tweet_storage import file_lock
        project_dir = get_project_dir(project_key)
        with collection_start_lock, file_lock(project_dir):
            if not (project_dir / 'manifest.json').is_file():
                raise FileNotFoundError('Project not found')
            job = JobService._load_job(project_key, job_id)
            if not job or job.get('status') in _TERMINAL_STATUSES:
                raise ValueError('Collection was cancelled before it started')
            with _job_create_lock:
                if JobService._prune_active_jobs() >= MAX_CONCURRENT_JOBS:
                    JobService.update_job_status(project_key, job_id, JobStatus.FAILED, error='Use the asynchronous route to queue work while the server is busy')
                    raise JobCapacityError('Server busy. Use the asynchronous collection route to queue this request.')
                actor_jobs = sum((JobService._load_job(key, identifier) or {}).get('actor_id') == job['actor_id']
                                 for identifier, (key, _) in list(_active_jobs.items()))
                if actor_jobs >= MAX_CONCURRENT_JOBS_PER_ACTOR:
                    JobService.update_job_status(project_key, job_id, JobStatus.FAILED, error='Your active job allowance is full; use asynchronous collection to queue work')
                    raise JobCapacityError('Your active job allowance is full. Use the asynchronous collection route to queue this request.')
                _active_jobs[job_id] = (project_key, job['type'])
            _running_jobs[job_id] = threading.current_thread()
            _job_cancel_flags.setdefault(job_id, False)
            JobService.update_job_status(project_key, job_id, JobStatus.RUNNING)
        try:
            yield
            JobService.update_job_status(project_key, job_id, JobStatus.COMPLETED)
        except Exception as exc:
            JobService.update_job_status(project_key, job_id, JobStatus.FAILED, error=str(exc))
            raise
        finally:
            _running_jobs.pop(job_id, None)
            _job_cancel_flags.pop(job_id, None)
            _active_jobs.pop(job_id, None)

    @staticmethod
    def list_jobs(
        project_key: str,
        job_type: Optional[JobType] = None,
        status: Optional[JobStatus] = None,
        limit: Optional[int] = 50
    ) -> List[Dict[str, Any]]:
        """
        List jobs for a project, optionally filtered by type/status.
        
        Args:
            project_key: Project identifier
            job_type: Filter by job type
            status: Filter by status
            limit: Maximum number of jobs to return
        
        Returns:
            List of job data dicts, sorted by created_at descending
        """
        jobs_dir = JobService._get_jobs_dir(project_key)
        jobs = []
        
        for job_file in jobs_dir.glob('job_*.json'):
            try:
                with open(job_file, 'r') as f:
                    job_data = json.load(f)
                
                # Apply filters
                if job_type and job_data.get('type') != job_type.value:
                    continue
                if status and job_data.get('status') != status.value:
                    continue
                
                worker = _running_jobs.get(job_data.get('job_id'))
                job_data['worker_active'] = bool(worker and worker.is_alive())
                jobs.append(job_data)
            except (json.JSONDecodeError, IOError) as e:
                logger.warning(f"Failed to load job file {job_file}: {e}")
                continue
        
        # Sort by created_at descending
        jobs.sort(key=lambda j: j.get('created_at', ''), reverse=True)
        
        return jobs if limit is None else jobs[:limit]

    @staticmethod
    def get_active_jobs(project_key: str, job_type: Optional[JobType] = None) -> List[Dict[str, Any]]:
        """Get all active (pending or running) jobs for a project"""
        # A long-running job may be older than many short jobs of other types.
        # Do not limit the scan used by concurrency and deletion guards.
        all_jobs = JobService.list_jobs(project_key, job_type, limit=None)
        active_jobs = []
        for job_data in all_jobs:
            thread = _running_jobs.get(job_data.get('job_id'))
            if thread is not None and thread.is_alive():
                active_jobs.append(job_data)
                continue
            if job_data.get('status') not in [JobStatus.PENDING.value, JobStatus.RUNNING.value]:
                continue
            refreshed = JobService._mark_orphaned_if_needed(project_key, job_data)
            if refreshed and refreshed.get('status') in [JobStatus.PENDING.value, JobStatus.RUNNING.value]:
                active_jobs.append(refreshed)
        return active_jobs

    @staticmethod
    def cancel_job(project_key: str, job_id: str) -> Dict[str, Any]:
        """
        Cancel a running or pending job.
        
        Returns:
            Updated job data
        """
        job_data = JobService._load_job(project_key, job_id)
        if not job_data:
            raise Exception(f"Job {job_id} not found")
        
        if job_data['status'] not in [JobStatus.PENDING.value, JobStatus.RUNNING.value]:
            raise Exception(f"Cannot cancel job with status {job_data['status']}")
        
        # Set cancel flag for running threads
        _job_cancel_flags[job_id] = True
        from backend_api.services.durable_queue import cancel
        cancel(job_id)
        
        # Update status
        return JobService.update_job_status(
            project_key, job_id, JobStatus.CANCELLED,
            progress={'message': 'Job cancelled by user'}
        )

    @staticmethod
    def is_cancelled(job_id: str, project_key: Optional[str] = None) -> bool:
        """Check if a job has been cancelled (memory and persisted status)."""
        if _job_cancel_flags.get(job_id, False):
            return True

        if project_key:
            job_data = JobService._load_job(project_key, job_id)
            if job_data and (
                job_data.get('status') == JobStatus.CANCELLED.value
                or bool(job_data.get('cancel_requested'))
            ):
                return True

        return False

    @staticmethod
    def run_in_background(
        project_key: str, job_id: str, target: Callable, args: tuple = (), kwargs: dict = None
    ) -> None:
        from backend_api.services.durable_queue import enqueue
        try:
            enqueue(project_key, job_id, target, args, kwargs or {})
        except Exception as exc:
            JobService.update_job_status(project_key, job_id, JobStatus.FAILED,
                                         error='Could not queue work: ' + str(exc))
            raise

    @staticmethod
    def _run_immediate(
        project_key: str,
        job_id: str,
        target: Callable,
        args: tuple = (),
        kwargs: dict = None
    ) -> None:
        """
        Run a function in a background thread.
        
        Args:
            project_key: Project identifier
            job_id: Job ID to track
            target: Function to run
            args: Positional arguments for target
            kwargs: Keyword arguments for target
        """
        kwargs = kwargs or {}
        
        def wrapper():
            heartbeat_stop = threading.Event()
            heartbeat_thread: Optional[threading.Thread] = None
            try:
                if JobService.is_cancelled(job_id, project_key=project_key):
                    return
                # Update to running
                JobService.update_job_status(
                    project_key, job_id, JobStatus.RUNNING,
                    progress={'message': 'Job started'}
                )

                def heartbeat_loop():
                    while not heartbeat_stop.wait(JOB_HEARTBEAT_INTERVAL_SECONDS):
                        try:
                            JobService._heartbeat_job(project_key, job_id)
                        except Exception as e:
                            logger.debug(f"Job heartbeat failed for {job_id}: {e}")

                heartbeat_thread = threading.Thread(target=heartbeat_loop, daemon=True)
                heartbeat_thread.start()
                
                if JobService.is_cancelled(job_id, project_key=project_key):
                    return
                # Run the actual function
                result = target(*args, **kwargs)
                
                # Check if cancelled during execution
                if JobService.is_cancelled(job_id, project_key=project_key):
                    return
                
                # Update to completed
                failed = isinstance(result, dict) and result.get('success') is False
                JobService.update_job_status(
                    project_key, job_id, JobStatus.FAILED if failed else JobStatus.COMPLETED,
                    progress={'message': 'Job failed' if failed else 'Job completed successfully'},
                    result=result,
                    error=result.get('error', 'Operation failed') if failed else None,
                )
                
            except Exception as e:
                logger.error(f"Job {job_id} failed: {e}")
                JobService.update_job_status(
                    project_key, job_id, JobStatus.FAILED,
                    progress={'message': f'Job failed: {str(e)}'},
                    error=str(e)
                )
            finally:
                heartbeat_stop.set()
                if heartbeat_thread is not None:
                    heartbeat_thread.join(timeout=1.0)
                # Clean up
                _running_jobs.pop(job_id, None)
                _job_cancel_flags.pop(job_id, None)
                _active_jobs.pop(job_id, None)  # release global-cap slot (idempotent)
        
        # A pending job can be cancelled between creation and launch. Serialize
        # launch with project deletion, and never recreate a deleted project's
        # jobs directory while checking whether it may still run.
        from backend_api.services.tweet_storage import file_lock
        project_dir = get_project_dir(project_key)
        with file_lock(project_dir):
            if not (project_dir / 'manifest.json').is_file():
                raise FileNotFoundError('Project not found')
            job = JobService._load_job(project_key, job_id)
            if job is None:
                raise FileNotFoundError('Job not found')
            if job.get('status') in _TERMINAL_STATUSES or job.get('cancel_requested') or _job_cancel_flags.get(job_id):
                logger.info('Not launching cancelled or finished job %s', job_id)
                return
            existing = _running_jobs.get(job_id)
            if existing is not None and existing.is_alive():
                return
            thread = threading.Thread(target=wrapper, daemon=True)
            _running_jobs[job_id] = thread
            # A concurrent cancel must survive registration/start.
            _job_cancel_flags.setdefault(job_id, False)
            thread.start()
        
        logger.info(f"Started background job {job_id}")

    @staticmethod
    def cleanup_old_jobs(project_key: str, days_old: int = 7) -> int:
        """
        Remove job files older than specified days.
        
        Returns:
            Number of jobs cleaned up
        """
        jobs_dir = JobService._get_jobs_dir(project_key)
        cutoff = _utcnow() - timedelta(days=days_old)
        cleaned = 0
        
        for job_file in jobs_dir.glob('job_*.json'):
            try:
                with open(job_file, 'r') as f:
                    job_data = json.load(f)
                
                created_at = job_data.get('created_at', '')
                if created_at:
                    created_date = datetime.fromisoformat(created_at.replace('Z', '+00:00'))
                    if created_date.tzinfo is None:
                        created_date = created_date.replace(tzinfo=timezone.utc)
                    else:
                        created_date = created_date.astimezone(timezone.utc)
                    if created_date < cutoff:
                        job_file.unlink()
                        cleaned += 1
                        logger.info(f"Cleaned up old job file: {job_file}")
            except Exception as e:
                logger.warning(f"Failed to process job file {job_file} for cleanup: {e}")
        
        return cleaned
