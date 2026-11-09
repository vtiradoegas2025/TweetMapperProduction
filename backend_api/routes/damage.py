"""
Damage Assessment Toolkit (DAT) API routes.

Ingests NOAA DAT damage for a project's executed domain into immutable
snapshots and serves them to the map. The sync runs as a background job (like
tweet collection) and is polled via /jobs/<project_key>/<job_id>.

Endpoints (prefix /api/damage):
    POST /<project_key>/sync                       start a background sync job
    GET  /<project_key>                            active snapshot (metadata + layers + attachments)
    GET  /<project_key>/status                     has new DAT data arrived? (cached)
    GET  /<project_key>/snapshots                  snapshot history
    POST /<project_key>/apply                      explicitly apply a candidate snapshot
    POST /<project_key>/snapshots/<id>/activate    legacy activation alias
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from flask import Blueprint, request, jsonify

from backend_api.extensions import limiter
from backend_api.services.damage_service import (
    DamageService,
    DamageSyncError,
    MAX_DAT_FEATURES_PER_LAYER,
)
from backend_api.services.job_service import JobCapacityError, JobService, JobType
from backend_api.services.control_store import require_project_write, ControlError
from backend_api.utils.domain_bounds import resolve_project_domain_bounds
from backend_api.utils.domain_revision import domain_signature
from backend_api.utils.error_handler import handle_api_error, user_facing_damage_error

logger = logging.getLogger(__name__)

bp = Blueprint('damage', __name__)


def _parse_iso(value):
    """Validate an optional ISO-8601 date/datetime; return (ok, normalized, dt)."""
    if value is None or value == '':
        return True, None, None
    if not isinstance(value, str):
        return False, None, None
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return False, None, None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return True, value, dt


def _background_sync(project_key: str, job_id: str, *, start, end, max_features, created_by=None, expected_domain_signature=None):
    """Job target: run the sync, honoring cancellation. Its return value becomes
    the job result (per JobService.run_in_background)."""
    try:
        if expected_domain_signature is not None and domain_signature(project_key) != expected_domain_signature:
            raise DamageSyncError('The project domain/event window changed while DAT sync was queued. Start a new request.')
        return DamageService.sync(
            project_key,
            start=start,
            end=end,
            max_features=max_features,
            created_by=created_by,
            set_active=False,
            cancel_check=lambda: JobService.is_cancelled(job_id, project_key=project_key),
        )
    except DamageSyncError:
        raise
    except Exception as exc:
        logger.exception("DAT background sync failed for %s", project_key)
        raise DamageSyncError(user_facing_damage_error(str(exc))) from exc


@bp.route('/<project_key>/sync', methods=['POST'])
@limiter.limit("10 per minute")  # polite to NOAA + one sync at a time per project
def sync_damage(project_key: str):
    """Start a background DAT sync for the project's domain + stormdate window.

    Request body (all optional):
        - start, end: ISO-8601 bounds for the stormdate window
        - max_features: per-layer cap (<= MAX_DAT_FEATURES_PER_LAYER)
    """
    try:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({'success': False, 'error': 'Invalid JSON payload'}), 400

        ok_start, start, start_dt = _parse_iso(data.get('start'))
        ok_end, end, end_dt = _parse_iso(data.get('end'))
        if not ok_start or not ok_end:
            return jsonify({
                'success': False,
                'error': 'start/end must be ISO-8601 date or datetime strings'
            }), 400
        if start_dt and end_dt and start_dt > end_dt:
            return jsonify({
                'success': False,
                'error': 'start must be before or equal to end'
            }), 400

        max_features = MAX_DAT_FEATURES_PER_LAYER
        if data.get('max_features') is not None:
            try:
                max_features = max(1, min(int(data['max_features']), MAX_DAT_FEATURES_PER_LAYER))
            except (TypeError, ValueError):
                return jsonify({
                    'success': False,
                    'error': f'max_features must be an integer 1..{MAX_DAT_FEATURES_PER_LAYER}'
                }), 400

        # Domain is server-authoritative. Reject early (clean 400) rather than
        # letting the background job fail when there's nothing to scope to.
        accepted_domain = domain_signature(project_key)
        if not resolve_project_domain_bounds(project_key, require_executed=True):
            return jsonify({
                'success': False,
                'error': 'This project has no executed domain. Execute a domain before syncing DAT.'
            }), 400

        # One sync per project: atomic check-and-create (mirrors tweet collection).
        config = {'start': start, 'end': end, 'max_features': max_features}
        from backend_api.services.identity_service import current_actor
        actor = current_actor()
        config.update(_actor_id=actor['id'], _actor_name=actor['name'])
        config['domain_signature'] = accepted_domain
        job, active_job = JobService.create_job_if_none_active(
            project_key, JobType.DAMAGE_SYNC, config
        )
        if active_job:
            return jsonify({
                'success': False,
                'error': 'A DAT sync is already running for this project',
                'active_job_id': active_job['job_id']
            }), 409

        job_id = job['job_id']
        JobService.run_in_background(
            project_key=project_key,
            job_id=job_id,
            target=_background_sync,
            args=(project_key, job_id),
            kwargs={'start': start, 'end': end, 'max_features': max_features, 'created_by': actor, 'expected_domain_signature': accepted_domain},
        )

        return jsonify({
            'success': True,
            'job_id': job_id,
            'message': 'DAT sync started. Poll /jobs/{project_key}/{job_id} for status.'
        }), 202

    except JobCapacityError as e:
        return jsonify({'success': False, 'error': str(e)}), 503
    except Exception as e:
        response, status = handle_api_error(e, "start DAT sync")
        return jsonify(response), status


@bp.route('/<project_key>', methods=['GET'])
@limiter.limit("120 per minute")
def get_damage(project_key: str):
    """Return a snapshot (active by default, or ?snapshot_id=...): metadata +
    the three layer FeatureCollections + attachments. snapshot is null when the
    project has never synced."""
    try:
        snapshot_id = request.args.get('snapshot_id') or None
        snapshot = DamageService.read_snapshot(project_key, snapshot_id)
        return jsonify({'success': True, 'snapshot': snapshot})
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        response, status = handle_api_error(e, "get DAT data")
        return jsonify(response), status


@bp.route('/<project_key>/status', methods=['GET'])
@limiter.limit("120 per minute")  # polled by the freshness loop
def get_damage_status(project_key: str):
    """Has new DAT data arrived since the active snapshot? Cached per project."""
    try:
        snapshot_id = request.args.get('snapshot_id') or None
        return jsonify({
            'success': True,
            'status': DamageService.status(project_key, snapshot_id=snapshot_id),
        })
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        response, status = handle_api_error(e, "get DAT status")
        return jsonify(response), status


@bp.route('/<project_key>/snapshots', methods=['GET'])
@limiter.limit("120 per minute")
def list_damage_snapshots(project_key: str):
    """Snapshot history (id, created_at, counts) + the active id."""
    try:
        snapshots = DamageService.list_snapshots(project_key)
        return jsonify({
            'success': True,
            'snapshots': snapshots,
            'active_snapshot_id': DamageService.get_active_snapshot_id(project_key),
            'count': len(snapshots),
        })
    except Exception as e:
        response, status = handle_api_error(e, "list DAT snapshots")
        return jsonify(response), status


@bp.route('/<project_key>/apply', methods=['POST'])
@limiter.limit("30 per minute")
def apply_damage_snapshot(project_key: str):
    """Explicitly promote a completed sync and return frozen data plus its diff."""
    try:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({'success': False, 'error': 'Invalid JSON payload'}), 400
        snapshot_id = data.get('snapshot_id')
        from_snapshot_id = data.get('from_snapshot_id') or None
        if not isinstance(snapshot_id, str) or not snapshot_id:
            return jsonify({'success': False, 'error': 'snapshot_id is required'}), 400
        if DamageService.read_snapshot(project_key, snapshot_id) is None:
            return jsonify({'success': False, 'error': f'Snapshot {snapshot_id} not found'}), 404
        with require_project_write(project_key, resource='dat_active', payload={'snapshot_id': snapshot_id}):
            applied = DamageService.apply_snapshot(project_key, snapshot_id, from_snapshot_id=from_snapshot_id)
        return jsonify({'success': True, 'active_snapshot_id': snapshot_id, **applied})
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except FileNotFoundError as e:
        return jsonify({'success': False, 'error': str(e)}), 404
    except ControlError:
        raise
    except Exception as e:
        response, status = handle_api_error(e, "apply DAT snapshot")
        return jsonify(response), status


@bp.route('/<project_key>/snapshots/<snapshot_id>/activate', methods=['POST'])
@limiter.limit("30 per minute")
def activate_damage_snapshot(project_key: str, snapshot_id: str):
    """Make a specific snapshot the active one (e.g. pin/compare)."""
    try:
        if DamageService.read_snapshot(project_key, snapshot_id) is None:
            return jsonify({'success': False, 'error': f'Snapshot {snapshot_id} not found'}), 404
        with require_project_write(project_key, resource='dat_active', payload={'snapshot_id': snapshot_id}):
            DamageService.set_active_snapshot(project_key, snapshot_id)
        return jsonify({'success': True, 'active_snapshot_id': snapshot_id})
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        if isinstance(e, ControlError):
            raise
        response, status = handle_api_error(e, "activate DAT snapshot")
        return jsonify(response), status


@bp.route('/<project_key>/diff', methods=['GET'])
@limiter.limit('60 per minute')
def diff_damage_snapshots(project_key):
    try:
        after = request.args.get('to_snapshot_id')
        if not after:
            return jsonify({'success': False, 'error': 'to_snapshot_id is required'}), 400
        diff = DamageService.diff_snapshots(project_key, request.args.get('from_snapshot_id') or None, after)
        return jsonify({'success': True, 'diff': diff})
    except Exception as exc:
        response, status = handle_api_error(exc, 'compare DAT snapshots')
        return jsonify(response), status
