"""
Main Flask application for TweetMapper API
"""
import logging
import time
import uuid
from datetime import timedelta
from typing import Any, Dict, Optional, Tuple

from flask import Flask, g, jsonify, request
from flask_cors import CORS
from werkzeug.middleware.proxy_fix import ProxyFix

from backend_api.config import Config
from backend_api.extensions import limiter
from backend_api.services.audit_log_service import AuditLogService
from backend_api.utils.project_config import SecurityError, get_project_dir

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

_DOWNLOAD_ACTION_ENDPOINTS = {
    'export.export_project_tweets',
    'export.export_project_domain',
    'export.export_project_bundle',
    'export.export_project_logs',
    'export.export_project_damage',
    'export.export_project_radar',
}
_SENSITIVE_QUERY_FRAGMENTS = ('password', 'secret', 'token', 'authorization', 'api_key')


def _safe_text(value: Any, max_len: int = 240) -> str:
    text = str(value or '').strip()
    if len(text) > max_len:
        return text[:max_len] + '...'
    return text


def _sanitize_query_params() -> Dict[str, Any]:
    sanitized: Dict[str, Any] = {}
    for key in list(request.args.keys())[:20]:
        key_l = key.lower()
        if any(fragment in key_l for fragment in _SENSITIVE_QUERY_FRAGMENTS):
            continue
        values = request.args.getlist(key)
        if not values:
            continue
        if len(values) == 1:
            sanitized[key] = _safe_text(values[0], max_len=120)
        else:
            sanitized[key] = [_safe_text(v, max_len=120) for v in values[:10]]
    return sanitized


def _extract_project_key(response) -> Tuple[Optional[str], str]:
    """Resolve project key from path/query/form/body/response in that order."""
    view_args = request.view_args or {}
    if isinstance(view_args.get('project_key'), str) and view_args.get('project_key'):
        return view_args['project_key'], 'path'

    query_project_key = request.args.get('project_key')
    if isinstance(query_project_key, str) and query_project_key:
        return query_project_key, 'query'

    form_project_key = request.form.get('project_key')
    if isinstance(form_project_key, str) and form_project_key:
        return form_project_key, 'form'

    json_data = request.get_json(silent=True)
    if isinstance(json_data, dict):
        direct_project_key = json_data.get('project_key')
        if isinstance(direct_project_key, str) and direct_project_key:
            return direct_project_key, 'body'

        config_obj = json_data.get('config')
        if isinstance(config_obj, dict):
            config_project_key = config_obj.get('project_key')
            if isinstance(config_project_key, str) and config_project_key:
                return config_project_key, 'body.config'

    # Project creation has no request project_key; resolve from response payload.
    if request.endpoint == 'projects.create_project':
        try:
            payload = response.get_json(silent=True) or {}
            project = payload.get('project', {}) if isinstance(payload, dict) else {}
            response_project_key = project.get('key') if isinstance(project, dict) else None
            if isinstance(response_project_key, str) and response_project_key:
                return response_project_key, 'response'
        except Exception:
            pass

    return None, 'unknown'


def _should_log_action(endpoint: str, method: str, status_code: int) -> bool:
    if status_code >= 400:
        return False
    if method in {'POST', 'PUT', 'DELETE'}:
        return True
    if method == 'GET' and endpoint in _DOWNLOAD_ACTION_ENDPOINTS:
        return True
    return False


def _extract_actor() -> str:
    # Use the same stable analyst identity as ownership and API rate limits.
    from backend_api.services.control_store import current_actor
    return current_actor().id


def _build_event_details(response, project_source: str) -> Dict[str, Any]:
    details: Dict[str, Any] = {
        'project_source': project_source,
    }

    query_params = _sanitize_query_params()
    if query_params:
        details['query_params'] = query_params

    if request.content_length is not None:
        details['request_bytes'] = int(request.content_length)

    response_size = response.calculate_content_length()
    if response_size is not None:
        details['response_bytes'] = int(response_size)

    if response.mimetype:
        details['response_mime'] = response.mimetype

    if request.endpoint == 'export.export_project_logs':
        details['download_format'] = _safe_text(request.args.get('format', 'zip'), max_len=12).lower()
        details['errors_only'] = request.args.get('errors_only', 'false').lower() in ('1', 'true', 'yes', 'on')

    if response.status_code >= 400:
        payload = response.get_json(silent=True)
        if isinstance(payload, dict):
            error_text = payload.get('error') or payload.get('message')
            if error_text:
                details['error'] = _safe_text(error_text)

    return details


def _validate_startup_config():
    """Validate critical environment variables at startup to fail fast."""
    import os
    warnings = []

    api_key = os.getenv('TWITTERAPIIO_KEY', '')
    if not api_key:
        warnings.append(
            "TWITTERAPIIO_KEY is not set. Tweet collection will fail. "
            "Set it in your .env file."
        )
    elif api_key in ('replace-with-twitterapiio-key', 'your-api-key-here'):
        warnings.append(
            "TWITTERAPIIO_KEY is still set to the placeholder value. "
            "Replace it with your actual twitterapi.io API key in .env."
        )

    for w in warnings:
        logger.warning(f"STARTUP CONFIG: {w}")

    return warnings


def create_app():
    """Create and configure Flask application"""
    from backend_api.services.runtime_secrets import load_runtime_secrets, session_configuration
    from backend_api.utils.identity_settings import identity_settings
    identity = identity_settings()
    secrets_metadata = load_runtime_secrets(require_flask=not identity.gateway_only)
    app = Flask(__name__)
    app.config.from_object(Config)
    app.config.update(GATEWAY_ONLY=identity.gateway_only, IDENTITY_HEADER=identity.header,
                      IDENTITY_MODE=identity.mode, SECRETS_PROVIDER=secrets_metadata['provider'])

    # Honor X-Forwarded-* from the trusted reverse proxy (nginx / Traefik) so
    # request.remote_addr is the REAL client IP. Without this, every external
    # user appears as the proxy's IP and shares a single rate-limit bucket —
    # i.e. a handful of concurrent users would 429 each other. Count is
    # configurable (TRUSTED_PROXY_COUNT); 0 disables it for a no-proxy setup.
    _proxy_hops = app.config.get('TRUSTED_PROXY_COUNT', 1)
    if _proxy_hops:
        app.wsgi_app = ProxyFix(
            app.wsgi_app, x_for=_proxy_hops, x_proto=_proxy_hops, x_host=_proxy_hops
        )

    # Browser identities use signed cookies. Strict gateway mode never opens
    # a browser identity, and deliberately has no Flask signing key at all.
    app.config.update(session_configuration(gateway_only=identity.gateway_only,
                                            debug=app.config.get('DEBUG', False)))
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax',
                      PERMANENT_SESSION_LIFETIME=timedelta(days=90))

    # Validate critical config at startup (fail-fast)
    startup_warnings = _validate_startup_config()
    app.config['STARTUP_WARNINGS'] = startup_warnings

    # Enable CORS for React frontend
    CORS(app, origins=app.config['CORS_ORIGINS'], supports_credentials=True,
         expose_headers=['ETag', 'X-Project-Revision'])

    from backend_api.services.control_store import ControlError, current_actor

    @app.errorhandler(ControlError)
    def control_error(error):
        return jsonify(success=False, error=str(error), **error.details), error.status
    
    # Initialize rate limiter
    limiter.init_app(app)
    
    # Custom error handler for rate limit exceeded
    @app.errorhandler(429)
    def ratelimit_handler(e):
        logger.warning(f"Rate limit exceeded: {e.description}")
        return jsonify({
            'success': False,
            'error': 'Rate limit exceeded',
            'message': str(e.description)
        }), 429

    @app.before_request
    def _set_request_context():
        g.request_id = request.headers.get('X-Request-ID') or uuid.uuid4().hex
        g.request_start = time.perf_counter()
        if request.path.startswith('/api/') and request.method != 'OPTIONS':
            current_actor()

    @app.after_request
    def _audit_request(response):
        if getattr(g, 'project_revision', None) is not None:
            response.headers['X-Project-Revision'] = str(g.project_revision)
        try:
            request_id = getattr(g, 'request_id', '')
            if request_id:
                response.headers['X-Request-ID'] = request_id

            if not app.config.get('AUDIT_LOG_ENABLED', True):
                return response

            endpoint = request.endpoint or 'unknown'
            method = request.method.upper()
            status_code = int(response.status_code)
            # GET 404s are normal "resource doesn't exist yet" responses
            # (e.g. domain not uploaded), not operational errors.
            is_benign_not_found = status_code == 404 and method == 'GET'
            should_log_error = status_code >= 400 and not is_benign_not_found
            should_log_action = _should_log_action(endpoint, method, status_code)

            if not should_log_error and not should_log_action:
                return response

            project_key, project_source = _extract_project_key(response)
            if not project_key:
                return response

            try:
                project_dir = get_project_dir(project_key)
            except SecurityError:
                return response

            # Don't recreate deleted project directories just to store logs.
            if not project_dir.exists():
                return response

            started = getattr(g, 'request_start', None)
            duration_ms = 0
            if isinstance(started, (float, int)):
                duration_ms = max(0, int((time.perf_counter() - started) * 1000))

            is_error = should_log_error
            event_type = 'error' if is_error else 'action'
            status_message = (
                f"{method} {request.path} failed with status {status_code}"
                if is_error
                else f"{method} {request.path} completed with status {status_code}"
            )

            event = {
                'request_id': request_id,
                'event_type': event_type,
                'operation': endpoint,
                'http_method': method,
                'path': request.path,
                'status_code': status_code,
                'duration_ms': duration_ms,
                'actor': _extract_actor(),
                'message': status_message,
                'details': _build_event_details(response, project_source),
            }
            AuditLogService.record_event(
                project_key=project_key,
                event=event,
                retention_days=app.config.get('AUDIT_LOG_RETENTION_DAYS', 30),
                max_total_bytes=app.config.get('AUDIT_LOG_MAX_BYTES_PER_PROJECT', 50 * 1024 * 1024),
            )
        except Exception as exc:
            logger.debug(f"Audit logging skipped due to internal error: {exc}")
        return response
    
    # Import and register blueprints (after limiter is initialized)
    from backend_api.routes import projects, domains, tweets, maps, export, jobs, streaming, damage, radar, warnings, team, automation, operations

    app.register_blueprint(team.bp, url_prefix=f'{app.config["API_PREFIX"]}/team')
    app.register_blueprint(automation.bp, url_prefix=f'{app.config["API_PREFIX"]}/automation')
    app.register_blueprint(operations.bp, url_prefix=f'{app.config["API_PREFIX"]}/operations')

    app.register_blueprint(projects.bp, url_prefix=f'{app.config["API_PREFIX"]}/projects')
    app.register_blueprint(domains.bp, url_prefix=f'{app.config["API_PREFIX"]}/domains')
    app.register_blueprint(tweets.bp, url_prefix=f'{app.config["API_PREFIX"]}/tweets')
    app.register_blueprint(maps.bp, url_prefix=f'{app.config["API_PREFIX"]}/maps')
    app.register_blueprint(export.bp, url_prefix=f'{app.config["API_PREFIX"]}/export')
    app.register_blueprint(jobs.bp, url_prefix=f'{app.config["API_PREFIX"]}/jobs')
    app.register_blueprint(streaming.bp, url_prefix=f'{app.config["API_PREFIX"]}/streaming')
    app.register_blueprint(damage.bp, url_prefix=f'{app.config["API_PREFIX"]}/damage')
    app.register_blueprint(warnings.bp, url_prefix=f'{app.config["API_PREFIX"]}/warnings')
    if app.config.get('RADAR_ENABLED', True):
        app.register_blueprint(radar.bp, url_prefix=f'{app.config["API_PREFIX"]}/radar')
    
    # Health check endpoint (no rate limit)
    @app.route('/health')
    @limiter.exempt
    def health():
        import os
        response = {'success': True, 'status': 'ok', 'service': 'tweetmapper-api',
                    'secrets_provider': app.config['SECRETS_PROVIDER'], 'identity_mode': app.config['IDENTITY_MODE']}
        # Include config warnings so operators can diagnose issues
        warnings = app.config.get('STARTUP_WARNINGS', [])
        if warnings:
            response['warnings'] = warnings
            response['status'] = 'degraded'
        # Include twitter API key status (without revealing the key)
        api_key = os.getenv('TWITTERAPIIO_KEY', '')
        response['twitter_api_configured'] = bool(api_key and api_key not in (
            'replace-with-twitterapiio-key', 'your-api-key-here', ''
        ))
        return response
    
    # Reap orphaned in-progress collections left by a previous process that
    # crashed or was killed mid-collection. At startup nothing is collecting
    # yet, so any tweets/in_progress/<job_id> dir is orphaned by definition —
    # preserve its raw evidence and mark it interrupted for owner recovery. Skipped
    # under TESTING so the test app fixture doesn't touch real data.
    if not app.config.get('TESTING'):
        try:
            from backend_api.services.project_service import ProjectService
            from backend_api.services.tweet_storage import TweetStorage
            from backend_api.services.damage_service import DamageService
            from backend_api.services.radar_service import RadarService
            total_reaped = 0
            total_tmp = 0
            total_dat = 0
            total_radar = 0
            for _proj in ProjectService.list_projects():
                _key = _proj.get('key')
                if _key:
                    total_reaped += TweetStorage.reap_in_progress(_key)
                    total_tmp += TweetStorage.reap_stale_temp_files(_key)
                    total_dat += DamageService.reap_stale_snapshots(_key)
                    total_radar += RadarService.reap_stale_loops(_key)
            if total_reaped or total_tmp or total_dat or total_radar:
                logger.info(
                    f"Startup: preserved {total_reaped} interrupted in-progress collection(s), "
                    f"{total_tmp} stale temp file(s), {total_dat} stale DAT snapshot(s), "
                    f"{total_radar} stale radar loop(s)"
                )
        except Exception as e:
            logger.warning(f"Startup in-progress reap failed: {e}")

    from backend_api.services import durable_queue, automation_service
    # Reconcile interrupted automated runs before a restored pending worker
    # could attempt to resume against their previous process state.
    automation_service.start_coordinator(app)
    durable_queue.start(app)
    logger.info("Flask application created successfully with rate limiting")
    return app

if __name__ == '__main__':
    app = create_app()
    app.run(host='127.0.0.1', port=5000, debug=app.config['DEBUG'])
