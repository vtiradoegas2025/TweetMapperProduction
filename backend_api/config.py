"""
Configuration management for backend API
"""
import os
import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    """Parse an int env var, clamp to a floor, and fall back on a bad value."""
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


class Config:
    """Application configuration"""
    # Flask settings
    _default_secret = 'dev-secret-key-change-in-production'
    SECRET_KEY = os.getenv('FLASK_SECRET_KEY', _default_secret)
    
    # Secret validation happens at app startup after optional AWS bootstrap.
    DEBUG = os.getenv('FLASK_DEBUG', 'False').lower() == 'true'
    
    # CORS settings
    CORS_ORIGINS = os.getenv('CORS_ORIGINS', 'http://localhost:3000').split(',')
    
    # Project storage
    PROJECTS_DIR = os.getenv('TWEETMAPPER_PROJECTS_DIR')
    if not PROJECTS_DIR:
        # Default to data/projects in project root
        project_root = Path(__file__).resolve().parents[1]
        PROJECTS_DIR = str(project_root / 'data' / 'projects')
        # Ensure the directory exists
        Path(PROJECTS_DIR).mkdir(parents=True, exist_ok=True)
    
    # API settings
    API_PREFIX = '/api'

    # Number of trusted reverse proxies in front of the app (nginx locally,
    # Traefik on EC2 — both one hop). Drives ProxyFix so request.remote_addr
    # (and the rate limiter's key) reflects the real client IP from
    # X-Forwarded-For instead of the proxy's IP — otherwise every user behind
    # the proxy shares one rate-limit bucket. Set to 0 only if the app is
    # exposed directly with no proxy.
    try:
        TRUSTED_PROXY_COUNT = max(0, int(os.getenv('TRUSTED_PROXY_COUNT', '1')))
    except ValueError:
        TRUSTED_PROXY_COUNT = 1

    # Post-event radar viewer (NEXRAD Level II loops). Gates the /api/radar
    # blueprint. The render path pulls the heavy radar stack (pyart/matplotlib),
    # imported lazily only inside the render job; turn this off on deployments
    # that don't want the feature (or its image-size cost).
    RADAR_ENABLED = os.getenv('RADAR_ENABLED', 'true').lower() in ('1', 'true', 'yes', 'on')

    # Audit logging
    AUDIT_LOG_ENABLED = os.getenv('AUDIT_LOG_ENABLED', 'true').lower() in ('1', 'true', 'yes', 'on')
    try:
        AUDIT_LOG_RETENTION_DAYS = max(1, int(os.getenv('AUDIT_LOG_RETENTION_DAYS', '30')))
    except ValueError:
        AUDIT_LOG_RETENTION_DAYS = 30
    try:
        AUDIT_LOG_MAX_BYTES_PER_PROJECT = max(1024, int(os.getenv('AUDIT_LOG_MAX_BYTES_PER_PROJECT', str(50 * 1024 * 1024))))
    except ValueError:
        AUDIT_LOG_MAX_BYTES_PER_PROJECT = 50 * 1024 * 1024
    
    # Near-real-time polling tunables (seconds / counts). Used when realtime
    # collection automatically falls back to polling because the twitterapi.io
    # WebSocket is unavailable. Clients may override per-collection; these are
    # the defaults.
    try:
        REALTIME_POLL_INTERVAL_SECONDS = max(10, int(os.getenv('REALTIME_POLL_INTERVAL_SECONDS', '45')))
    except ValueError:
        REALTIME_POLL_INTERVAL_SECONDS = 45
    try:
        REALTIME_POLL_WINDOW_SECONDS = max(30, int(os.getenv('REALTIME_POLL_WINDOW_SECONDS', '180')))
    except ValueError:
        REALTIME_POLL_WINDOW_SECONDS = 180
    try:
        REALTIME_POLL_MAX_LIFETIME_SECONDS = max(60, int(os.getenv('REALTIME_POLL_MAX_LIFETIME_SECONDS', '1800')))
    except ValueError:
        REALTIME_POLL_MAX_LIFETIME_SECONDS = 1800
    try:
        REALTIME_POLL_MAX_RESULTS_PER_POLL = max(10, int(os.getenv('REALTIME_POLL_MAX_RESULTS_PER_POLL', '100')))
    except ValueError:
        REALTIME_POLL_MAX_RESULTS_PER_POLL = 100

    # Collection safety caps — server-side ceilings enforced in
    # routes/tweets._validate_collection_config so one collaborator (or a
    # fat-fingered run) can't exhaust the shared twitterapi.io quota, the job
    # thread pool, or worker memory. Every knob that drives pagination, rate,
    # window, or query size is bounded here regardless of what the client sends.
    MAX_TWEET_RESULTS = _env_int('MAX_TWEET_RESULTS', 5000, minimum=1)
    MAX_SEARCHES_PER_MINUTE = _env_int('MAX_SEARCHES_PER_MINUTE', 60, minimum=1)
    MAX_ARCHIVE_WINDOW_DAYS = _env_int('MAX_ARCHIVE_WINDOW_DAYS', 31, minimum=1)
    MAX_HOURS_BACK = _env_int('MAX_HOURS_BACK', 31 * 24, minimum=1)
    MAX_RAW_QUERY_CHARS = _env_int('MAX_RAW_QUERY_CHARS', 2048, minimum=16)
    MAX_QUERY_TERMS = _env_int('MAX_QUERY_TERMS', 100, minimum=1)
    MAX_QUERY_TERM_CHARS = _env_int('MAX_QUERY_TERM_CHARS', 128, minimum=1)

    # File upload settings
    MAX_CONTENT_LENGTH = 100 * 1024 * 1024  # 100MB max file size
    UPLOAD_FOLDER = os.getenv('UPLOAD_FOLDER', '/tmp/tweetmapper_uploads')

