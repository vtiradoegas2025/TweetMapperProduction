"""
Post-event radar lookup (WCT-analog) API routes.

Renders archived NEXRAD Level II loops for a project's domain + event window into
immutable snapshots and serves the frames to the map. The render runs as a
background job (like tweet collection / DAT sync) polled via
/jobs/<project_key>/<job_id>, and is globally capped (radar is CPU/memory-heavy).

Endpoints (prefix /api/radar):
    GET  /<project_key>/sites                       candidate WSR-88D sites for the domain
    POST /<project_key>/render                      start a background render job
    GET  /<project_key>                             active loop manifest (+ ?loop_id=)
    GET  /<project_key>/loops                        loop history
    POST /<project_key>/loops/<loop_id>/activate     set the active loop
    GET  /<project_key>/asset/<loop_id>/<path:asset> serve a frame/legend PNG
"""
from __future__ import annotations

import logging
import math
import hashlib
from datetime import datetime, timezone

from flask import Blueprint, request, jsonify, send_file, Response

from backend_api.extensions import limiter
from backend_api.services.job_service import (
    JobCapacityError,
    JobService,
    JobStatus,
    JobType,
)
from backend_api.services.control_store import require_project_write, ControlError
from backend_api.services.radar_service import (
    CANDIDATE_LIMIT,
    MAX_CONCURRENT_RADAR_JOBS,
    MAX_RADAR_FRAMES,
    RadarRenderError,
    RadarService,
)
from backend_api.utils.domain_bounds import resolve_project_domain_bounds
from backend_api.utils.domain_revision import domain_signature
from backend_api.utils.error_handler import handle_api_error
from backend_services.nexrad import candidate_icaos, is_known_site

logger = logging.getLogger(__name__)

bp = Blueprint("radar", __name__)


def _parse_iso(value):
    """Validate an optional ISO-8601 date/datetime; return (ok, normalized, dt)."""
    if value is None or value == "":
        return True, None, None
    if not isinstance(value, str):
        return False, None, None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False, None, None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return True, value, dt


def _parse_window(start_value, end_value):
    ok_start, start, start_dt = _parse_iso(start_value)
    ok_end, end, end_dt = _parse_iso(end_value)
    if not ok_start or not ok_end:
        return None, None, "start/end must be ISO-8601 date or datetime strings"
    if start_dt and end_dt and start_dt > end_dt:
        return None, None, "start must be before or equal to end"
    return start, end, None


def _background_render(project_key, job_id, *, site, start, end, fields, tilt, max_frames, quality='preview', created_by=None, expected_domain_signature=None, render_request=None, request_fingerprint=None):
    """Job target: render the loop, honoring cancellation + progress."""
    def progress(p):
        JobService.update_job_status(project_key, job_id, JobStatus.RUNNING, progress=p)

    if expected_domain_signature is not None and domain_signature(project_key) != expected_domain_signature:
        raise RadarRenderError('The project domain/event window changed while radar was queued. Start a new request.')

    return RadarService.render_loop(
        project_key,
        site=site,
        start=start,
        end=end,
        fields=fields,
        tilt=tilt,
        max_frames=max_frames,
        quality=quality,
        set_active=False,
        created_by=created_by,
        render_request=render_request,
        request_fingerprint=request_fingerprint,
        cancel_check=lambda: JobService.is_cancelled(job_id, project_key=project_key),
        progress=progress,
    )


@bp.route("/<project_key>/sites", methods=["GET"])
@limiter.limit("60 per minute")
def radar_sites(project_key: str):
    """Nearest WSR-88D sites to the domain, annotated with archive availability
    for the event window (so the UI only offers sites that can produce a loop)."""
    try:
        start, end, error = _parse_window(request.args.get("start") or None, request.args.get("end") or None)
        if error:
            return jsonify({"success": False, "error": error}), 400
        result = RadarService.candidate_sites(project_key, start=start, end=end)
        return jsonify({"success": True, **result})
    except RadarRenderError as e:
        return jsonify({"success": False, "error": str(e)}), 400
    except Exception as e:
        response, status = handle_api_error(e, "list radar sites")
        return jsonify(response), status


@bp.route("/<project_key>/render", methods=["POST"])
@limiter.limit("10 per minute")  # polite to S3 + heavy render
def render_radar(project_key: str):
    """Start a background NEXRAD Level II loop render for the domain + window.

    Body (all optional): site, start, end (ISO-8601), fields[], tilt, max_frames.
    """
    try:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({"success": False, "error": "Invalid JSON payload"}), 400

        site = data.get("site") or None
        start, end, error = _parse_window(data.get("start"), data.get("end"))
        if error:
            return jsonify({"success": False, "error": error}), 400
        fields = data.get("fields") if isinstance(data.get("fields"), list) else None
        tilt = data.get("tilt", 0.5)
        quality = data.get('quality', 'preview')
        if quality not in ('preview', 'analysis', 'maximum'):
            return jsonify({'success': False, 'error': 'quality must be preview, analysis or maximum'}), 400
        try:
            if isinstance(tilt, bool):
                raise ValueError()
            tilt = float(tilt)
            if not math.isfinite(tilt) or not 0 <= tilt <= 20:
                raise ValueError()
        except (TypeError, ValueError, OverflowError):
            return jsonify({'success': False, 'error': 'tilt must be a finite number between 0 and 20 degrees'}), 400

        # Fail fast (clean 400) rather than spawning a doomed job: the domain is
        # server-authoritative, and a client-named site must be a candidate for it
        # (cheap check — no network). render_loop re-validates (defense in depth).
        accepted_domain = domain_signature(project_key)
        bounds = resolve_project_domain_bounds(project_key, require_executed=True)
        if not bounds:
            return jsonify({
                "success": False,
                "error": "This project has no executed domain. Execute a domain before radar.",
            }), 400
        # Validate the effective saved/client dates before admitting a job.
        # This is local-only and cannot trigger an archive/provider query.
        RadarService._resolve_window(project_key, start, end)
        if site:
            site = str(site).upper()
            if not is_known_site(site) or site not in candidate_icaos(bounds, limit=CANDIDATE_LIMIT):
                return jsonify({
                    "success": False,
                    "error": f"Radar site {site} is not a candidate for this domain.",
                }), 400
        max_frames = MAX_RADAR_FRAMES
        if data.get("max_frames") is not None:
            try:
                value = data['max_frames']
                if isinstance(value, bool) or int(value) != float(value) or not 1 <= int(value) <= MAX_RADAR_FRAMES:
                    raise ValueError()
                max_frames = int(value)
            except (TypeError, ValueError, OverflowError):
                return jsonify({"success": False, "error": f"max_frames must be 1..{MAX_RADAR_FRAMES}"}), 400

        render_args = {"site": site, "start": start, "end": end, "fields": fields, "tilt": tilt, "max_frames": max_frames, 'quality': quality}
        force_refresh = data.get('force_refresh', False)
        if not isinstance(force_refresh, bool):
            return jsonify(success=False, error='force_refresh must be a boolean'), 400
        from backend_api.services.identity_service import current_actor
        from backend_api.services import radar_render_cache as cache
        actor = current_actor()
        with cache.request_lock(project_key):
            try:
                render_request = cache.build_render_request(project_key, **render_args)
            except (ValueError, TypeError, OverflowError) as error:
                raise RadarRenderError(str(error)) from error
            if render_request['identity']['domain_signature'] != accepted_domain:
                raise RadarRenderError('The shared domain changed. Reload before loading radar.')
            saved = cache.find_reusable_loop(project_key, render_request, force_refresh=force_refresh)
            if saved:
                return jsonify(success=True, cache_hit=True, loop_id=saved['loop_id'],
                               message='Loaded the saved radar render. No archive download or render was started.'), 200
            matching = cache.find_matching_active_job(render_request, JobService.get_active_jobs(project_key, JobType.RADAR_RENDER))
            if matching:
                return jsonify(success=True, reused_job=True, job_id=matching['job_id'],
                               message='This radar request is already queued or rendering.'), 202
            provenance = {'render_request': render_request['identity'], 'request_fingerprint': render_request['fingerprint'],
                          'render_version': cache.RENDER_VERSION}
            config = {**render_args, **provenance, '_actor_id': actor['id'], '_actor_name': actor['name'], 'domain_signature': accepted_domain}
            job, active_job = JobService.create_job_if_none_active(
                project_key,
                JobType.RADAR_RENDER,
                config,
                max_concurrent_for_type=MAX_CONCURRENT_RADAR_JOBS,
            )
        if active_job:
            return jsonify({
                "success": False,
                "error": "A radar render is already running for this project",
                "active_job_id": active_job["job_id"],
            }), 409

        job_id = job["job_id"]
        JobService.run_in_background(
            project_key=project_key,
            job_id=job_id,
            target=_background_render,
            args=(project_key, job_id),
            kwargs={**render_args, 'created_by': actor, 'expected_domain_signature': accepted_domain,
                    'render_request': render_request['identity'], 'request_fingerprint': render_request['fingerprint']},
        )
        return jsonify({
            "success": True,
            "job_id": job_id,
            "message": "Radar render started. Poll /jobs/{project_key}/{job_id} for status.",
        }), 202

    except JobCapacityError as e:
        return jsonify({"success": False, "error": str(e)}), 503
    except RadarRenderError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        response, status = handle_api_error(e, "start radar render")
        return jsonify(response), status


@bp.route("/<project_key>", methods=["GET"])
@limiter.limit("120 per minute")
def get_radar(project_key: str):
    """Active loop manifest (or ?loop_id=...). manifest is null when none rendered."""
    try:
        loop_id = request.args.get("loop_id") or None
        manifest = RadarService.read_loop(project_key, loop_id, include_display=True)
        return jsonify({"success": True, "loop": manifest})
    except ValueError as e:
        return jsonify({"success": False, "error": str(e)}), 400
    except Exception as e:
        response, status = handle_api_error(e, "get radar loop")
        return jsonify(response), status


@bp.route("/<project_key>/loops", methods=["GET"])
@limiter.limit("120 per minute")
def list_radar_loops(project_key: str):
    """Loop history (id, created_at, site, frame_count) + the active id."""
    try:
        loops = RadarService.list_loops(project_key)
        return jsonify({
            "success": True,
            "loops": loops,
            "active_loop_id": RadarService.get_active_loop_id(project_key),
            "count": len(loops),
        })
    except Exception as e:
        response, status = handle_api_error(e, "list radar loops")
        return jsonify(response), status


@bp.route("/<project_key>/loops/<loop_id>/activate", methods=["POST"])
@limiter.limit("30 per minute")
def activate_radar_loop(project_key: str, loop_id: str):
    """Make a specific loop the active one (pin/compare)."""
    try:
        if RadarService.read_loop(project_key, loop_id) is None:
            return jsonify({"success": False, "error": f"Loop {loop_id} not found"}), 404
        with require_project_write(project_key, resource='radar_active', payload={'loop_id': loop_id}):
            RadarService.set_active_loop(project_key, loop_id)
        return jsonify({"success": True, "active_loop_id": loop_id})
    except ValueError as e:
        return jsonify({"success": False, "error": str(e)}), 400
    except ControlError:
        raise
    except Exception as e:
        response, status = handle_api_error(e, "activate radar loop")
        return jsonify(response), status


@bp.route("/<project_key>/asset/<loop_id>/<path:asset>", methods=["GET"])
@limiter.limit("1200 per minute")  # many small frame PNGs during playback
def radar_asset(project_key: str, loop_id: str, asset: str):
    """Serve a frame/legend PNG for a loop (traversal-guarded). Frames are
    immutable, so they're cacheable for a long time."""
    try:
        path = RadarService.asset_path(project_key, loop_id, asset)
        if not path:
            return jsonify({"success": False, "error": "Radar asset not found"}), 404
        resp = send_file(str(path), mimetype="image/png", conditional=True)
        resp.headers["Cache-Control"] = "public, max-age=86400, immutable"
        return resp
    except ValueError as e:
        return jsonify({"success": False, "error": str(e)}), 400
    except Exception as e:
        response, status = handle_api_error(e, "get radar asset")
        return jsonify(response), status


@bp.route('/<project_key>/display/<loop_id>/<int:frame>/<field>', methods=['GET', 'POST'])
@limiter.limit('600 per minute')
def prepare_radar_display(project_key, loop_id, frame, field):
    """Prepare an idempotent display-only tile cache without blocking HTTP."""
    from backend_api.services.radar_display_tiles import DisplayTileError, prepare
    try:
        result, status = prepare(project_key, loop_id, frame, field)
        response = jsonify({'success': True, **result})
        response.status_code = status
        response.headers['Cache-Control'] = 'no-store'
        if status == 202:
            response.headers['Retry-After'] = '1'
        return response
    except FileNotFoundError:
        return jsonify({'success': False, 'error': 'Project or radar loop not found'}), 404
    except DisplayTileError as error:
        response = jsonify({'success': False, 'error': str(error), 'retryable': error.retryable})
        response.status_code = error.status
        if error.status == 503 and error.retryable:
            response.headers['Retry-After'] = '2'
        return response
    except ValueError:
        return jsonify({'success': False, 'error': 'Invalid radar display selection'}), 400
    except Exception as error:
        response, status = handle_api_error(error, 'prepare radar display')
        return jsonify(response), status


@bp.route('/<project_key>/tile/<loop_id>/<int:frame>/<field>/<int:zoom>/<int:x>/<int:y>.png', methods=['GET'])
@limiter.limit('6000 per minute')
def radar_display_tile(project_key, loop_id, frame, field, zoom, x, y):
    """Read a persisted immutable 512px tile, never generate one inline."""
    from backend_api.services.radar_display_tiles import DisplayTileError, VERSION, tile
    try:
        if request.args.get('v', VERSION) != VERSION:
            return jsonify({'success': False, 'error': 'Radar display renderer changed; reload this loop'}), 409
        floor = request.args.get('min_dbz', '0')
        if floor not in ('0', '10', '15', '20'):
            return jsonify({'success': False, 'error': 'min_dbz must be 0, 10, 15 or 20'}), 400
        data = tile(project_key, loop_id, frame, field, zoom, x, y, min_dbz=int(floor))
        response = Response(data, mimetype='image/png')
        response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
        response.set_etag(hashlib.sha256(data).hexdigest())
        return response.make_conditional(request)
    except FileNotFoundError:
        return jsonify({'success': False, 'error': 'Project or radar loop not found'}), 404
    except DisplayTileError as error:
        return jsonify({'success': False, 'error': str(error), 'retryable': error.retryable}), error.status
    except ValueError:
        return jsonify({'success': False, 'error': 'Invalid radar display selection'}), 400
    except Exception as error:
        response, status = handle_api_error(error, 'read radar display tile')
        return jsonify(response), status
