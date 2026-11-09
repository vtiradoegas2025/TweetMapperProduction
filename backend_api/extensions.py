"""
Flask extensions for TweetMapper API

Separates extension initialization from app.py to avoid circular imports.
"""
import logging
import os
import re
import threading
import time
from functools import wraps
from typing import Any, Callable, Dict, List, Optional, Tuple

from flask import current_app, request
from werkzeug.exceptions import TooManyRequests
logger = logging.getLogger(__name__)


def analyst_rate_key():
    """Keep teammates behind one proxy/NAT in independent request buckets."""
    if request.path.startswith('/api/'):
        from backend_api.services.control_store import current_actor
        return current_actor().id
    return request.remote_addr or 'unknown'

try:
    from flask_limiter import Limiter
    from flask_limiter.util import get_remote_address
except ImportError:
    Limiter = None
    get_remote_address = None


class _FallbackLimiter:
    """
    In-memory fallback limiter used when flask-limiter is unavailable.

    Supports simple limits in either form: "N per second|minute|hour|day"
    or the slash shorthand "N/second|minute|hour|day". Both styles are used
    across the route decorators (e.g. "60 per minute" and "5/minute"), so the
    fallback must accept both or it silently drops limits on those routes.
    """

    _LIMIT_PATTERN = re.compile(
        r"^\s*(\d+)\s*(?:per|/)\s*(second|minute|hour|day)s?\s*$",
        re.IGNORECASE,
    )
    _WINDOW_SECONDS = {
        "second": 1,
        "minute": 60,
        "hour": 3600,
        "day": 86400,
    }

    def __init__(self, default_limits: Optional[List[str]] = None):
        self._lock = threading.Lock()
        # bucket key: (client_key, scope, max_requests, window_seconds)
        # bucket value: (window_start_ts, count)
        self._buckets: Dict[Tuple[str, str, int, int], Tuple[float, int]] = {}
        self._default_limits = []

        for raw_limit in default_limits or []:
            parsed = self._parse_limit(raw_limit)
            if parsed:
                self._default_limits.append(parsed)
            else:
                logger.warning(f"Ignoring invalid default rate limit: {raw_limit}")

    def init_app(self, app: Any) -> None:
        app.logger.warning(
            "flask-limiter not installed; using built-in in-memory rate limiter fallback. "
            "Install flask-limiter for production-grade, shared storage rate limiting."
        )

        if not self._default_limits:
            return

        @app.before_request
        def _apply_default_limits() -> None:
            if app.config.get("TESTING"):
                return
            if request.method == "OPTIONS":
                return

            endpoint = request.endpoint or "unknown"
            view_func = app.view_functions.get(endpoint)
            if view_func is not None and getattr(view_func, "_rate_limit_exempt", False):
                return

            for max_requests, window_seconds, label in self._default_limits:
                self._consume_limit(
                    max_requests=max_requests,
                    window_seconds=window_seconds,
                    label=label,
                    scope=f"default:{endpoint}",
                )

    def _parse_limit(self, raw_limit: Any) -> Optional[Tuple[int, int, str]]:
        if not isinstance(raw_limit, str):
            return None

        match = self._LIMIT_PATTERN.match(raw_limit)
        if not match:
            return None

        max_requests = int(match.group(1))
        unit = match.group(2).lower()
        window_seconds = self._WINDOW_SECONDS[unit]
        label = f"{max_requests} per {unit}"
        return max_requests, window_seconds, label

    def _client_key(self) -> str:
        return analyst_rate_key()

    def _prune_old_buckets(self, now_ts: float) -> None:
        # Keep memory bounded if many unique keys hit the API.
        if len(self._buckets) < 10000:
            return

        cutoff = now_ts - (2 * self._WINDOW_SECONDS["day"])
        self._buckets = {
            key: value for key, value in self._buckets.items()
            if value[0] >= cutoff
        }

    def _consume_limit(self, max_requests: int, window_seconds: int, label: str, scope: str) -> None:
        now_ts = time.time()
        bucket_key = (self._client_key(), scope, max_requests, window_seconds)

        with self._lock:
            window_start_ts, count = self._buckets.get(bucket_key, (now_ts, 0))

            if now_ts - window_start_ts >= window_seconds:
                window_start_ts = now_ts
                count = 0

            if count >= max_requests:
                retry_after = max(1, int(window_seconds - (now_ts - window_start_ts)))
                raise TooManyRequests(
                    description=(
                        f"Rate limit exceeded ({label}). "
                        f"Retry after {retry_after} seconds."
                    )
                )

            self._buckets[bucket_key] = (window_start_ts, count + 1)
            self._prune_old_buckets(now_ts)

    def limit(self, *args: Any, **kwargs: Any) -> Callable:
        raw_limit = args[0] if args else kwargs.get("limit_value")
        parsed_limit = self._parse_limit(raw_limit)

        def decorator(func: Callable) -> Callable:
            if not parsed_limit:
                logger.warning(
                    f"Invalid rate limit '{raw_limit}' on {getattr(func, '__name__', 'unknown')}; "
                    "skipping fallback limiter enforcement for this route."
                )
                return func

            max_requests, window_seconds, label = parsed_limit

            @wraps(func)
            def wrapped(*f_args: Any, **f_kwargs: Any):
                if current_app.config.get("TESTING"):
                    return func(*f_args, **f_kwargs)
                if request.method != "OPTIONS" and not getattr(func, "_rate_limit_exempt", False):
                    endpoint = request.endpoint or getattr(func, "__name__", "unknown")
                    self._consume_limit(
                        max_requests=max_requests,
                        window_seconds=window_seconds,
                        label=label,
                        scope=f"route:{endpoint}",
                    )
                return func(*f_args, **f_kwargs)

            return wrapped

        return decorator

    @property
    def exempt(self) -> Callable:
        def decorator(func: Callable) -> Callable:
            setattr(func, "_rate_limit_exempt", True)
            return func
        return decorator


# Global default limits applied to any endpoint WITHOUT an explicit
# @limiter.limit decorator. API requests are keyed by the stable analyst
# identity so people behind the same gateway have separate allowances.
# Tunable via env. Quota-sensitive collection
# routes keep their own tighter explicit limits (e.g. 10/min).
_DEFAULT_RATE_LIMITS = [
    os.getenv("RATELIMIT_DEFAULT_PER_DAY", "20000 per day"),
    os.getenv("RATELIMIT_DEFAULT_PER_HOUR", "2000 per hour"),
]

if Limiter is not None and get_remote_address is not None:
    # Initialize rate limiter (attached to app in create_app)
    limiter = Limiter(
        key_func=analyst_rate_key,
        default_limits=_DEFAULT_RATE_LIMITS,
        storage_uri="memory://",
    )
else:
    logger.warning("flask-limiter import failed; using in-memory fallback limiter.")
    limiter = _FallbackLimiter(default_limits=_DEFAULT_RATE_LIMITS)
