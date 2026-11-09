"""
Jobs API routes
Endpoints for managing and monitoring background jobs.
"""
from flask import Blueprint, request, jsonify
from backend_api.services.job_service import JobService, JobStatus, JobType
from backend_api.extensions import limiter
from backend_api.utils.error_handler import handle_api_error
import logging

logger = logging.getLogger(__name__)

bp = Blueprint('jobs', __name__)


def _normalize_domain_bounds(bounds):
    """Return normalized bounds or None when invalid/incomplete."""
    if not isinstance(bounds, dict):
        return None
    required_keys = ('west', 'east', 'south', 'north')
    out = {}
    try:
        for key in required_keys:
            if bounds.get(key) is None:
                return None
            out[key] = float(bounds.get(key))
    except (TypeError, ValueError):
        return None

    if out['south'] < -90 or out['south'] > 90:
        return None
    if out['north'] < -90 or out['north'] > 90:
        return None
    if out['west'] < -180 or out['west'] > 180:
        return None
    if out['east'] < -180 or out['east'] > 180:
        return None
    if out['south'] > out['north'] or out['west'] > out['east']:
        return None

    return out


@bp.route('/<project_key>', methods=['GET'])
@limiter.limit("60 per minute")
def list_jobs(project_key: str):
    """
    List jobs for a project.
    
    Query params:
        - type: Filter by job type (e.g., 'tweet_collection')
        - status: Filter by status (pending, running, completed, failed, cancelled)
        - limit: Max number of jobs to return (default 50)
    """
    try:
        job_type = request.args.get('type')
        status = request.args.get('status')
        try:
            limit = max(1, min(int(request.args.get('limit', 50)), 500))
        except (TypeError, ValueError):
            return jsonify({
                'success': False,
                'error': 'limit must be an integer between 1 and 500'
            }), 400
        
        # Convert string to enum if provided
        job_type_enum = None
        if job_type:
            try:
                job_type_enum = JobType(job_type)
            except ValueError:
                pass
        
        status_enum = None
        if status:
            try:
                status_enum = JobStatus(status)
            except ValueError:
                pass
        
        jobs = JobService.list_jobs(project_key, job_type_enum, status_enum, limit)
        
        return jsonify({
            'success': True,
            'jobs': jobs,
            'count': len(jobs)
        })
        
    except Exception as e:
        response, status = handle_api_error(e, "list jobs")
        return jsonify(response), status


@bp.route('/<project_key>/active', methods=['GET'])
@limiter.limit("120 per minute")  # Higher limit for polling
def get_active_jobs(project_key: str):
    """
    Get all active (pending or running) jobs for a project.
    Used for resuming polling after browser refresh.
    
    Query params:
        - type: Filter by job type (e.g., 'tweet_collection')
    """
    try:
        job_type = request.args.get('type')
        
        job_type_enum = None
        if job_type:
            try:
                job_type_enum = JobType(job_type)
            except ValueError:
                pass
        
        jobs = JobService.get_active_jobs(project_key, job_type_enum)
        
        return jsonify({
            'success': True,
            'jobs': jobs,
            'count': len(jobs)
        })
        
    except Exception as e:
        response, status = handle_api_error(e, "get active jobs")
        return jsonify(response), status


@bp.route('/<project_key>/<job_id>', methods=['GET'])
@limiter.limit("120 per minute")  # Higher limit for polling
def get_job_status(project_key: str, job_id: str):
    """
    Get status of a specific job.
    Used for polling during job execution.
    """
    try:
        job = JobService.get_job(project_key, job_id)
        
        if not job:
            return jsonify({
                'success': False,
                'error': f'Job {job_id} not found'
            }), 404
        
        return jsonify({
            'success': True,
            'job': job
        })
        
    except Exception as e:
        response, status = handle_api_error(e, "get job status")
        return jsonify(response), status


@bp.route('/<project_key>/<job_id>/preview', methods=['GET'])
@limiter.limit("120 per minute")  # Higher limit for polling
def get_job_preview(project_key: str, job_id: str):
    """
    Get filtered tweet preview for an active tweet collection job.

    Query params:
      - limit: max tweets to return (default 500, max 2000)

    Notes:
      - Only available while job status is pending/running.
      - Applies the same filtering pipeline as final collection output.
      - Uses canonical domain bounds stored in the job config; invalid/missing
        bounds return 400 (preview unavailable).
      - Intended for realtime polling; final source of truth is persisted
        collection data after job completion.
    """
    try:
        try:
            limit = max(1, min(int(request.args.get('limit', 500)), 2000))
        except (TypeError, ValueError):
            return jsonify({
                'success': False,
                'error': 'limit must be an integer between 1 and 2000'
            }), 400

        job = JobService.get_job(project_key, job_id)
        if not job:
            return jsonify({
                'success': False,
                'error': f'Job {job_id} not found'
            }), 404

        if job.get('type') != JobType.TWEET_COLLECTION.value:
            return jsonify({
                'success': False,
                'error': 'Preview is only available for tweet collection jobs'
            }), 400

        status = job.get('status')
        if status not in (JobStatus.PENDING.value, JobStatus.RUNNING.value):
            return jsonify({
                'success': False,
                'error': 'Preview is only available for active jobs',
                'status': status
            }), 409

        from backend_api.services.tweet_storage import TweetStorage
        from backend_services.twitter_api_io_v2.domain_collector_v2 import apply_collection_filters
        from backend_api.utils.domain_bounds import resolve_project_domain_geometry

        raw_tweets = TweetStorage.get_in_progress_tweets(project_key, job_id)
        config = job.get('config') if isinstance(job.get('config'), dict) else {}
        normalized_bounds = _normalize_domain_bounds(config.get('domain_bounds'))
        if not normalized_bounds:
            return jsonify({
                'success': False,
                'error': 'Preview requires valid domain_bounds in job config'
            }), 400
        # The persisted job config serializes domain_geometry with default=str
        # (see JobService._save_job), so config['domain_geometry'] here is a WKT
        # *string*, not a Shapely object. Passing it through would make
        # _within_domain fail and silently degrade to bounding-box-only
        # filtering, letting tweets inside the bbox but outside the actual
        # polygon appear in the live preview (and thus on the map). Re-resolve
        # the authoritative geometry from the project instead. It may be None
        # for point/line domains, in which case bbox is correctly all we have.
        domain_geometry = resolve_project_domain_geometry(project_key)
        config = {
            **config,
            'domain_bounds': normalized_bounds,
            'domain_geometry': domain_geometry,
        }
        filtered_tweets, counts = apply_collection_filters(raw_tweets, config, dedupe=True)
        preview_tweets = filtered_tweets[:limit]

        return jsonify({
            'success': True,
            'job_id': job_id,
            'status': status,
            'tweets': preview_tweets,
            'counts': {
                **counts,
                'preview': len(preview_tweets),
                'preview_limit': limit,
            }
        })

    except Exception as e:
        response, status = handle_api_error(e, "get job preview")
        return jsonify(response), status


@bp.route('/<project_key>/<job_id>/cancel', methods=['POST'])
@limiter.limit("20 per minute")
def cancel_job(project_key: str, job_id: str):
    """Cancel a running or pending job."""
    try:
        from backend_api.services.control_store import authorize_job_cancel
        existing = JobService.get_job(project_key, job_id)
        if not existing:
            return jsonify(success=False, error='Job not found'), 404
        authorize_job_cancel(existing)
        job = JobService.cancel_job(project_key, job_id)
        
        return jsonify({
            'success': True,
            'job': job,
            'message': f'Job {job_id} cancelled'
        })
        
    except Exception as e:
        response, status = handle_api_error(e, "cancel job")
        return jsonify(response), status


@bp.route('/<project_key>/cleanup', methods=['POST'])
@limiter.limit("5 per minute")
def cleanup_old_jobs(project_key: str):
    """
    Clean up old completed/failed/cancelled jobs.
    
    Request body:
        - days_old: Jobs older than this many days will be removed (default 7)
    """
    try:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({
                'success': False,
                'error': 'Invalid JSON payload'
            }), 400

        try:
            days_old = max(1, int(data.get('days_old', 7)))
        except (TypeError, ValueError):
            return jsonify({
                'success': False,
                'error': 'days_old must be a positive integer'
            }), 400
        
        cleaned = JobService.cleanup_old_jobs(project_key, days_old)
        
        return jsonify({
            'success': True,
            'cleaned_count': cleaned,
            'message': f'Cleaned up {cleaned} old jobs'
        })
        
    except Exception as e:
        response, status = handle_api_error(e, "cleanup jobs")
        return jsonify(response), status
