"""
Streaming routes for real-time tweet collection via twitterapi.io WebSocket.

Provides:
  POST /streaming/<project_key>/start  — Start a streaming session
  POST /streaming/<project_key>/stop   — Stop a streaming session
  GET  /streaming/<project_key>/status — Get streaming session status
  GET  /streaming/<project_key>/events — SSE endpoint for live tweet delivery
"""
from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from flask import Blueprint, Response, jsonify, request, stream_with_context

from backend_api.extensions import limiter
from backend_api.services.tweet_storage import TweetStorage, MAX_TWEETS_PER_COLLECTION
from backend_api.services.job_service import JobService, JobType, collection_start_lock
from backend_api.utils.domain_bounds import resolve_project_domain_bounds, resolve_project_domain_geometry
from backend_api.utils.error_handler import handle_api_error
from backend_api.utils.project_config import get_project_dir
from backend_api.utils.tweet_time_window import parse_tweet_time, tweet_in_time_window
from backend_services.twitter_api_io_v2.streaming_client import StreamingClient
from backend_services.twitter_api_io_v2.domain_collector_v2 import (
    _compile_query,
    apply_collection_filters,
)

logger = logging.getLogger(__name__)

bp = Blueprint("streaming", __name__)

# How long POST /start waits for the WebSocket handshake to actually succeed
# before reporting failure. Returning the real result (instead of success the
# moment the background thread starts) lets the frontend fall back to polling.
STREAM_CONNECT_TIMEOUT_SECONDS = float(os.getenv("STREAMING_CONNECT_TIMEOUT_SECONDS", "8"))

# -------------------------------------------------------------------
# Session registry — one active streaming session per project
# -------------------------------------------------------------------

_sessions: Dict[str, "_StreamingSession"] = {}
_sessions_lock = threading.Lock()

# Per-project locks that serialize concurrent POST /start for the SAME project,
# so two requests can't both pass the existing-session check and orphan a
# started WebSocket (only one would end up registered in _sessions). Distinct
# projects use distinct locks and never block each other.
_start_locks: Dict[str, threading.Lock] = {}
_start_locks_guard = threading.Lock()
# twitterapi.io permits exactly one active WebSocket per API key. Serialize
# starts across ALL projects so two projects cannot race into two sockets with
# the shared deployment key (the second would be rejected with close code 1008).
_global_start_lock = threading.Lock()


def _get_start_lock(project_key: str) -> threading.Lock:
    with _start_locks_guard:
        lock = _start_locks.get(project_key)
        if lock is None:
            lock = threading.Lock()
            _start_locks[project_key] = lock
        return lock


# Upper bound on undelivered events buffered per SSE subscriber. A stalled/slow
# client (closed laptop, frozen tab) would otherwise grow its mailbox without
# limit on a high-volume stream. deque(maxlen=...) drops the OLDEST pending
# event on overflow — the right policy for a live feed — and makes popleft()
# O(1) instead of list.pop(0)'s O(n).
SSE_MAILBOX_MAXLEN = int(os.getenv("STREAMING_SSE_MAILBOX_MAXLEN", "2000"))

# Upper bound on concurrent SSE subscribers per streaming session. Each SSE
# connection holds one of the worker's 8 threads for its whole lifetime, so an
# unbounded fan-out (many tabs/devices, or an EventSource reconnect storm) could
# starve the thread pool. Beyond this cap the events endpoint returns an error
# event and closes instead of attaching another long-lived reader.
def _subscriber_capacity() -> int:
    """Reserve request threads for API calls, including stop and health.

    With fewer than five gthread threads, disable long-lived SSE readers.
    The polling collection fallback remains available in that deployment.
    """
    def _integer(name: str, default: int) -> int:
        try:
            return int(os.getenv(name, str(default)))
        except ValueError:
            return default

    threads = _integer('GUNICORN_THREADS', 16)
    requested = max(0, _integer('STREAMING_MAX_SUBSCRIBERS_PER_SESSION', 10))
    return min(requested, max(0, threads - 4))


MAX_SUBSCRIBERS_PER_SESSION = _subscriber_capacity()


class StreamingSubscriberLimitError(Exception):
    """Raised by _StreamingSession.subscribe() when the per-session subscriber
    cap is reached; the SSE route maps it to a short error stream."""

# -------------------------------------------------------------------
# Lifecycle tuning — overridable via env vars for tests / ops
# -------------------------------------------------------------------
#
# Why these limits exist: an SSE client can disconnect without ever
# calling /stop (closed laptop, network drop, browser crash). Without
# a watchdog the WebSocket session would keep consuming twitterapi.io
# quota indefinitely until the process restarts. The watchdog reaps
# sessions that have lost all subscribers for IDLE_TIMEOUT seconds
# OR exceeded MAX_LIFETIME seconds of wall clock time.

DEFAULT_IDLE_TIMEOUT_SECONDS = float(
    os.getenv("STREAMING_IDLE_TIMEOUT_SECONDS", "600")
)  # 10 min
DEFAULT_MAX_LIFETIME_SECONDS = float(
    os.getenv("STREAMING_MAX_LIFETIME_SECONDS", "86400")
)  # 24 h
DEFAULT_WATCHDOG_INTERVAL_SECONDS = float(
    os.getenv("STREAMING_WATCHDOG_INTERVAL_SECONDS", "60")
)  # poll every minute


class _StreamingSession:
    """
    Manages a single streaming session for a project.

    Owns the WebSocket client, distributes tweets to SSE subscribers, and
    persists every received tweet to an in-progress collection so streamed
    tweets are preserved across browser refreshes and queryable later via
    the same /tweets/<project>/collections endpoints used by polling.
    """

    def __init__(
        self,
        project_key: str,
        query: str,
        filter_config: Dict[str, Any],
        storage_config: Dict[str, Any],
        api_key: str,
    ):
        self.project_key = project_key
        self.query = query
        self.filter_config = filter_config
        # Frozen copy of the originating user config used to write metadata
        # for the saved collection. Kept separate from filter_config so the
        # filter pipeline keeps its narrow shape while the collection record
        # carries the full request context (mode, query terms, etc.).
        self.storage_config = storage_config
        self._selected_start = parse_tweet_time(storage_config.get('start_time'))
        self._selected_end = parse_tweet_time(storage_config.get('end_time'))
        self._dropped_outside_time = 0
        self.created_at = datetime.now(timezone.utc).isoformat()
        self.session_id = f"stream_{uuid.uuid4().hex[:12]}"
        self.collection_id: Optional[str] = None
        self.tweets_received: int = 0
        self.tweets_filtered: int = 0
        self.error: Optional[str] = None
        self._stopped = False
        self._deadline_timer = None
        self._seen_ids = set()
        self._raw_limit = min(MAX_TWEETS_PER_COLLECTION, max(1, int(storage_config.get("max_results", MAX_TWEETS_PER_COLLECTION))))

        # WebSocket handshake signaling. Set when the socket either connects
        # (_connection_ok=True) or fails/terminates before connecting. Lets
        # POST /start wait for the REAL result and report failure on a dead
        # socket so the frontend can fall back to polling instead of being told
        # the stream started when it didn't.
        self._connection_event = threading.Event()
        self._connection_ok = False

        # Lifecycle tracking for the watchdog. monotonic times are used so
        # they're immune to wall-clock jumps. The session starts in "idle
        # grace" state immediately so a session that never receives a
        # subscriber will still be reaped after IDLE_TIMEOUT seconds.
        self._created_monotonic: float = time.monotonic()
        self._idle_grace_started_at: Optional[float] = self._created_monotonic
        self._reap_reason: Optional[str] = None

        # Subscribers: each SSE connection gets its own list that we append to
        self._subscriber_lock = threading.Lock()
        self._subscribers: list = []

        # Persistence state. The filtered list is held in memory because
        # finalize_incremental_collection takes filtered tweets as an argument
        # (raw tweets are read from the in-progress raw.jsonl on disk).
        self._filtered_tweets: List[Dict[str, Any]] = []
        # Log the in-memory filtered cap only once per session.
        self._filtered_cap_reached = False
        self._finalize_lock = threading.Lock()
        self._finalized = False
        self._finalized_event = threading.Event()
        self._persistence_enabled = False
        try:
            TweetStorage.start_incremental_collection(
                project_key=project_key,
                job_id=self.session_id,
                config=self.storage_config,
            )
            self._persistence_enabled = True
            logger.info(
                "Streaming persistence initialized [%s] session_id=%s",
                project_key,
                self.session_id,
            )
        except Exception as exc:
            logger.error(
                "Failed to initialize streaming persistence for %s: %s. "
                "Streaming refused because tweets cannot be saved.",
                project_key,
                exc,
            )
            raise RuntimeError("Cannot initialize streaming collection storage") from exc

        self._client = StreamingClient(
            api_key=api_key,
            query=query,
            on_tweet=self._handle_tweet,
            on_error=self._handle_error,
            on_connected=self._handle_connected,
            on_disconnected=self._handle_disconnected,
            on_terminated=self._handle_client_terminated,
        )
        from backend_api.services.usage_service import context_from_config
        self._client.usage_context = context_from_config(self.storage_config)

    def start(self) -> None:
        self._client.start()
        if self.storage_config.get('end_time'):
            end = datetime.fromisoformat(self.storage_config['end_time'].replace('Z', '+00:00'))
            end = end.replace(tzinfo=timezone.utc) if end.tzinfo is None else end
            def stop_at_deadline():
                self._reap_reason = 'end_time reached'
                self.stop()
            self._deadline_timer = threading.Timer(max(0, (end - datetime.now(timezone.utc)).total_seconds()), stop_at_deadline)
            self._deadline_timer.daemon = True
            self._deadline_timer.start()

    def stop(self) -> None:
        self._stopped = True
        self._connection_event.set()
        if self._deadline_timer is not None:
            self._deadline_timer.cancel()
        # Stopping the client triggers on_terminated from the connection
        # thread, which calls _finalize. We also call _finalize() directly
        # below as a safety net (it's idempotent) for the case where the
        # client thread never started or the join times out.
        self._client.stop()
        self._finalize()
        self._finalized_event.wait()
        # Signal all subscribers that the stream is done
        with self._subscriber_lock:
            for sub in self._subscribers:
                sub.append(None)  # sentinel

    @property
    def is_connected(self) -> bool:
        return self._client.is_connected

    @property
    def is_running(self) -> bool:
        return self._client.is_running and not self._stopped

    def wait_for_connection(self, timeout: float) -> bool:
        """Block up to `timeout` seconds for the WebSocket handshake result.

        Returns True only if the socket actually connected; False if it failed,
        terminated, or never connected in time. POST /start uses this to report
        the real connection result so the frontend can fall back to polling.
        """
        self._connection_event.wait(timeout)
        return self._connection_ok and self.is_connected

    def subscribe(self) -> deque:
        """
        Register a new SSE subscriber.
        Returns a bounded deque that will have tweet dicts appended to it.
        Append None to signal end-of-stream. The deque is bounded
        (SSE_MAILBOX_MAXLEN); on overflow the oldest pending event is dropped.
        """
        mailbox: deque = deque(maxlen=SSE_MAILBOX_MAXLEN)
        with self._finalize_lock, self._subscriber_lock:
            if len(self._subscribers) >= MAX_SUBSCRIBERS_PER_SESSION:
                raise StreamingSubscriberLimitError(
                    f"Too many concurrent subscribers (max {MAX_SUBSCRIBERS_PER_SESSION})"
                )
            mailbox.extend(self._filtered_tweets[-SSE_MAILBOX_MAXLEN:])
            self._subscribers.append(mailbox)
            # A new subscriber clears any pending idle grace period.
            self._idle_grace_started_at = None
        return mailbox

    def unsubscribe(self, mailbox: deque) -> None:
        with self._subscriber_lock:
            # Remove by identity, not equality: two empty mailboxes compare
            # equal, so list.remove()/== could drop the wrong subscriber.
            self._subscribers = [s for s in self._subscribers if s is not mailbox]
            # Last subscriber gone — start the idle grace period. The
            # watchdog will reap us after IDLE_TIMEOUT seconds unless a
            # new subscriber attaches and clears the timer.
            if not self._subscribers:
                self._idle_grace_started_at = time.monotonic()

    def should_reap(
        self,
        now: float,
        idle_timeout: float,
        max_lifetime: float,
    ) -> Optional[str]:
        """
        Decide whether the watchdog should reap this session.

        Returns a human-readable reason string when reap is warranted, or
        None when the session should keep running. Pure function of the
        passed-in clock value so it's deterministic and easy to test.
        """
        if self.storage_config.get("end_time"):
            end = datetime.fromisoformat(self.storage_config["end_time"].replace("Z", "+00:00"))
            end = end.replace(tzinfo=timezone.utc) if end.tzinfo is None else end
            if datetime.now(timezone.utc) >= end:
                return "end_time reached"
        if self._stopped:
            return "stopped"

        if now - self._created_monotonic >= max_lifetime:
            return f"max_lifetime exceeded ({max_lifetime:.0f}s)"

        with self._subscriber_lock:
            has_subscribers = bool(self._subscribers)
            grace_started = self._idle_grace_started_at

        if not has_subscribers and grace_started is not None:
            if now - grace_started >= idle_timeout:
                return f"idle timeout ({idle_timeout:.0f}s without subscribers)"

        return None

    def status(self) -> Dict[str, Any]:
        return {
            "project_key": self.project_key,
            "actor_id": self.storage_config.get('_actor_id'),
            "actor_name": self.storage_config.get('_actor_name'),
            "session_id": self.session_id,
            "query": self.query,
            "is_connected": self.is_connected,
            "is_running": self.is_running,
            "tweets_received": self.tweets_received,
            "tweets_filtered": self.tweets_filtered,
            "dropped_outside_time_window": self._dropped_outside_time,
            "created_at": self.created_at,
            "error": self.error,
            "collection_id": self.collection_id,
            "persistence_enabled": self._persistence_enabled,
            "is_finalizing": (self._stopped or self._finalized) and not self._finalized_event.is_set(),
            # Set when the watchdog reaped this session. Lets the SSE
            # final-status event and the /status endpoint distinguish
            # "user clicked stop" from "abandoned by client and reaped".
            "reap_reason": self._reap_reason,
        }

    # -- internal callbacks -----------------------------------------------

    def _handle_tweet(self, tweet: Dict[str, Any]) -> None:
        stop = False
        # Serialize acceptance with finalization so a persisted raw row and its
        # filtered counterpart always describe the same immutable snapshot.
        with self._finalize_lock:
            if self._finalized or self._stopped:
                return
            if not tweet_in_time_window(tweet, self._selected_start, self._selected_end):
                self._dropped_outside_time += 1
                return
            tid = tweet.get('id')
            if tid and tid in self._seen_ids:
                return
            if self.tweets_received >= self._raw_limit:
                stop = True
            else:
                try:
                    saved = TweetStorage.append_tweets_incremental(self.project_key, self.session_id, [tweet])
                    if saved <= self.tweets_received:
                        raise RuntimeError('Streaming storage did not accept the tweet')
                except Exception as exc:
                    self.error = f'Streaming persistence failed: {exc}'
                    stop = True
                else:
                    self.tweets_received += 1
                    if tid:
                        self._seen_ids.add(tid)
                    filtered, _ = apply_collection_filters([tweet], self.filter_config, dedupe=False)
                    if filtered:
                        self._filtered_tweets.append(filtered[0])
                        self.tweets_filtered += 1
                        with self._subscriber_lock:
                            for subscriber in self._subscribers:
                                subscriber.append(filtered[0])
                    stop = self.tweets_received >= self._raw_limit
            if stop:
                self._stopped = True
                self._reap_reason = 'persistence error' if self.error else 'max_results reached'
        if stop:
            # stop() joins the WebSocket thread; never call it on that same
            # callback thread. Finalization completes before the SSE stop event.
            threading.Thread(target=self.stop, daemon=True, name='stream-limit-stop').start()

    def _handle_error(self, exc: Exception) -> None:
        self.error = str(exc)
        # Unblock a pending /start handshake wait so it can report failure.
        # Only matters before we ever connected — after connect, transient
        # errors are handled by the client's reconnect logic, not by failing
        # the already-reported handshake.
        if not self._connection_ok:
            self._connection_event.set()
        logger.error("Streaming session error [%s]: %s", self.project_key, exc)

    def _handle_connected(self) -> None:
        self.error = None
        self._connection_ok = True
        self._connection_event.set()
        logger.info("Streaming session connected [%s]", self.project_key)

    def _handle_disconnected(self) -> None:
        logger.info("Streaming session disconnected [%s]", self.project_key)

    def _handle_client_terminated(self) -> None:
        """
        Called from the connection thread once the WebSocket loop exits for
        any reason (graceful stop, max-reconnects exceeded, fatal error).
        Finalizes the persisted collection and signals SSE subscribers that
        the stream is over so they can disconnect cleanly.
        """
        # Unblock any pending /start handshake wait (e.g. the socket died
        # before it ever connected).
        self._stopped = True
        self._connection_event.set()
        self._finalize()
        with self._subscriber_lock:
            for sub in self._subscribers:
                sub.append(None)

    def _finalize(self) -> None:
        """
        Promote the in-progress collection to a permanent one. Idempotent —
        safe to call from both the connection thread (via on_terminated) and
        the request thread (via stop()). Stores the resulting collection_id
        on the session so it can be returned in status responses and the
        SSE end-of-stream event.
        """
        with self._finalize_lock:
            if self._finalized:
                return
            self._finalized = True
            # Snapshot the filtered tweets under the SAME lock _handle_tweet
            # takes before appending, so no in-flight tweet is lost or added
            # mid-copy. After this, _handle_tweet sees _finalized and drops
            # late tweets.
            filtered_snapshot = list(self._filtered_tweets)

        try:
            if not self._persistence_enabled:
                return

            # Empty session — drop the in-progress dir instead of creating an
            # empty collection that pollutes the project's collection list.
            if self.tweets_received == 0:
                try:
                    TweetStorage.cleanup_in_progress(self.project_key, self.session_id)
                    logger.info(
                        "Streaming session %s discarded (no tweets received)",
                        self.session_id,
                    )
                except Exception as exc:
                    logger.warning(
                        "Failed to clean up empty streaming session %s: %s",
                        self.session_id,
                        exc,
                    )
                return

            try:
                self.collection_id = TweetStorage.finalize_incremental_collection(
                    project_key=self.project_key,
                    job_id=self.session_id,
                    filtered_tweets=filtered_snapshot,
                    config=self.storage_config,
                    # Don't steal the active-collection pointer from under the user.
                    # A streaming session can finalize in the BACKGROUND (watchdog
                    # reap, socket death) long after the user moved on to another
                    # collection. The frontend explicitly activates the streamed
                    # collection in the foreground stop flow
                    # (refreshCollectionsAndActivate), and save_collection still
                    # activates this one if nothing else is active yet.
                    set_active=False,
                )
                logger.info(
                    "Streaming session %s finalized as collection %s "
                    "(%d received / %d filtered)",
                    self.session_id,
                    self.collection_id,
                    self.tweets_received,
                    self.tweets_filtered,
                )
            except Exception as exc:
                self.error = f"Failed to save streaming collection: {exc}"
                logger.error(
                    "Failed to finalize streaming session %s: %s. "
                    "In-progress data left on disk for manual recovery.",
                    self.session_id,
                    exc,
                )

        finally:
            self._finalized_event.set()


def _get_session(project_key: str) -> Optional[_StreamingSession]:
    with _sessions_lock:
        return _sessions.get(project_key)


def _remove_session(project_key: str, expected=None) -> Optional[_StreamingSession]:
    with _sessions_lock:
        if expected is not None and _sessions.get(project_key) is not expected:
            return None
        return _sessions.pop(project_key, None)


# -------------------------------------------------------------------
# Streaming watchdog — reaps stale sessions
# -------------------------------------------------------------------

class _StreamingWatchdog:
    """
    Background reaper for streaming sessions whose clients have gone away
    without calling /stop. Without this, an SSE client that drops (closed
    laptop, killed browser, network blip) leaves the WebSocket session
    consuming twitterapi.io quota until the process restarts.

    Two reap conditions:
      - idle_timeout: no SSE subscribers attached for this many seconds
      - max_lifetime: total wall-clock seconds since session creation

    The watchdog runs as a daemon thread and is started lazily on the
    first session creation, so test runs that never touch streaming
    don't pay any threading cost.
    """

    def __init__(
        self,
        idle_timeout: float = DEFAULT_IDLE_TIMEOUT_SECONDS,
        max_lifetime: float = DEFAULT_MAX_LIFETIME_SECONDS,
        interval: float = DEFAULT_WATCHDOG_INTERVAL_SECONDS,
    ):
        self.idle_timeout = idle_timeout
        self.max_lifetime = max_lifetime
        self.interval = interval
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()

    def start(self) -> None:
        """Start the background reaper thread. Idempotent."""
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run,
                name="streaming-watchdog",
                daemon=True,
            )
            self._thread.start()
            logger.info(
                "Streaming watchdog started (idle=%ss, max_lifetime=%ss, interval=%ss)",
                self.idle_timeout,
                self.max_lifetime,
                self.interval,
            )

    def stop(self) -> None:
        """Signal the reaper thread to exit. Used by tests; rarely by app."""
        self._stop_event.set()
        with self._lock:
            thread = self._thread
            self._thread = None
        if thread and thread.is_alive():
            thread.join(timeout=5)

    def _run(self) -> None:
        # First sleep, then reap, so the watchdog doesn't immediately
        # nuke a freshly-created session before its SSE client connects.
        while not self._stop_event.wait(self.interval):
            try:
                self.reap_once()
            except Exception as exc:  # noqa: BLE001 - log everything
                logger.error("Streaming watchdog reap cycle failed: %s", exc)

    def reap_once(self) -> List[str]:
        """
        Run a single reap cycle. Returns the list of session_ids that
        were reaped. Exposed publicly so tests can drive the watchdog
        without waiting for the background interval.
        """
        now = time.monotonic()

        # Snapshot under the lock; reap outside the lock so session.stop()
        # (which may join a WebSocket thread for up to 15s) can't deadlock
        # /start or /stop requests waiting on _sessions_lock.
        doomed: List[tuple] = []
        with _sessions_lock:
            for project_key, session in list(_sessions.items()):
                reason = session.should_reap(
                    now=now,
                    idle_timeout=self.idle_timeout,
                    max_lifetime=self.max_lifetime,
                )
                if reason:
                    doomed.append((project_key, session, reason))

        reaped_ids: List[str] = []
        for project_key, session, reason in doomed:
            logger.info(
                "Watchdog reaping streaming session %s for project %s: %s",
                session.session_id,
                project_key,
                reason,
            )
            session._reap_reason = reason
            try:
                session.stop()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Failed to stop reaped session %s: %s",
                    session.session_id,
                    exc,
                )
            _remove_session(project_key, expected=session)
            reaped_ids.append(session.session_id)

        return reaped_ids


# Module-level singleton. Started lazily on first session creation so
# importing this module (e.g., during tests that don't touch streaming)
# doesn't spin up a background thread.
_watchdog = _StreamingWatchdog()


# -------------------------------------------------------------------
# Routes
# -------------------------------------------------------------------


@bp.route("/<project_key>/start", methods=["POST"])
@limiter.limit("5/minute")
def start_stream(project_key: str):
    """
    Start a real-time streaming session for a project.

    Expects JSON body with the same collection config shape used by
    /tweets/collect, including query params and filter settings.
    """
    start_lock = None
    start_lock_acquired = False
    global_start_lock_acquired = False
    collection_lock_acquired = False
    try:
        from backend_api.services.streaming_lifecycle import shutting_down
        if shutting_down():
            return jsonify(success=False,error='The service is shutting down; no new stream will be started'),503
        from backend_api.utils.execution_pause import execution_paused
        if execution_paused():
            return jsonify(success=False,error='Provider execution is paused for storage reconciliation'),503
        # Sanitize the project key and verify the project actually exists on
        # disk. Without the .exists() check, get_project_dir() only validates
        # the *shape* of the key — a typo'd or deleted project key would
        # silently spin up a streaming session that consumes twitterapi.io
        # quota, accumulates tweets in memory, and then fails when
        # persistence tries to write into a non-existent directory.
        project_dir = get_project_dir(project_key)
        if not project_dir.exists():
            return jsonify({
                "success": False,
                "error": "Project not found",
            }), 404

        # Serialize concurrent /start for the SAME project. Non-blocking: a
        # duplicate start (double-click, two tabs) gets a clear 409 instead of
        # racing past the existing-session check below and orphaning a started
        # WebSocket that ends up unregistered (unstoppable, watchdog-invisible).
        start_lock = _get_start_lock(project_key)
        if not start_lock.acquire(blocking=False):
            return jsonify({
                "success": False,
                "error": "A streaming session is already starting for this project.",
            }), 409
        start_lock_acquired = True

        if not _global_start_lock.acquire(blocking=False):
            return jsonify({
                "success": False,
                "error": "Another streaming session is currently starting. Try again shortly.",
            }), 409
        global_start_lock_acquired = True

        # Check for existing session
        existing = _get_session(project_key)
        if existing and existing.is_running:
            return jsonify({
                "success": False,
                "error": "A streaming session is already active for this project.",
                "session": existing.status(),
            }), 409

        # The provider allows one socket per API key, not one per project.
        # Enforce that account-global constraint before registering a billable
        # filter rule or opening a second connection.
        with _sessions_lock:
            active_other = next(
                (
                    session for key, session in _sessions.items()
                    if key != project_key and session.is_running
                ),
                None,
            )
        if active_other:
            return jsonify({
                "success": False,
                "error": (
                    "Live streaming is already active for another project. "
                    "The configured API key supports one WebSocket at a time."
                ),
                "active_project_key": active_other.project_key,
            }), 409

        # Parse config
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return jsonify({"success": False, "error": "Invalid JSON payload"}), 400
        config = body.get("config") or body
        if not isinstance(config, dict):
            return jsonify({"success": False, "error": "config is required"}), 400

        from backend_api.routes.tweets import _validate_collection_config
        error, config = _validate_collection_config({**config, 'project_key': project_key, 'mode': 'realtime'})
        if error:
            return jsonify({'success': False, 'error': error}), 400

        # Build query from config (reuses existing query builder)
        query, _query_mode = _compile_query(config)
        if not query:
            return jsonify({
                "success": False,
                "error": "No search query could be compiled from the provided config.",
            }), 400

        # Constrain the complete rule, including raw OR groups. Local guards
        # preserve exact subsecond boundaries if the provider rounds seconds.
        lower = parse_tweet_time(config.get('start_time'))
        upper = parse_tweet_time(config.get('end_time'))
        if lower is not None or upper is not None:
            query = f'({query})'
            if lower is not None:
                query += f' since_time:{math.floor(lower.timestamp())}'
            if upper is not None:
                query += f' until_time:{math.ceil(upper.timestamp())}'

        # API key
        api_key = os.getenv("TWITTERAPIIO_KEY", "")
        if not api_key or api_key in ("replace-with-twitterapiio-key", "your-api-key-here"):
            return jsonify({
                "success": False,
                "error": "TWITTERAPIIO_KEY is not configured. Cannot start streaming.",
            }), 503
        from backend_api.services.stream_rule_service import pending
        if pending(api_key):
            return jsonify(success=False,error='Owned provider-rule cleanup is pending; resolve it before starting another stream',code='provider_cleanup_pending'),423

        # Resolve domain bounds from the stored executed domain rather than
        # trusting the client payload. Reject the
        # request when no executed domain exists so the user gets an
        # actionable error instead of a silently empty stream — empty
        # bounds in apply_collection_filters fail-close and would drop
        # every geotagged tweet without explanation.
        canonical_bounds = config["domain_bounds"]
        if not canonical_bounds:
            return jsonify({
                "success": False,
                "error": (
                    "A valid executed domain with geospatial features is "
                    "required to start a streaming session."
                ),
            }), 400

        # Guided preset mode always requires media — text-only tweets have
        # no value for damage/tornado mapping.
        guided_media = True if config.get("guided_presets") else None

        # Build filter config for the session (same shape as collection filters)
        filter_config = {
            "domain_bounds": canonical_bounds,
            "blocked_users": config.get("blocked_users") or [],
            "min_likes": int(config.get("min_likes", 0)),
            "verified_only": bool(config.get("verified_only", False)),
            "media_required": guided_media or bool(config.get("media_required", False)),
            "severe_weather_only": bool(config.get("severe_weather_only", False)),
            "severe_terms": config.get("severe_terms") or [],
        }

        # Precise point-in-polygon geometry for the domain.
        domain_geometry = config.get("domain_geometry")
        if domain_geometry is not None:
            filter_config["domain_geometry"] = domain_geometry

        # Build a JSON-safe config snapshot for the saved collection's
        # metadata.json. Drop callables (none expected, but match the
        # polling path) and inject derived fields so the saved collection
        # is self-describing.
        storage_config: Dict[str, Any] = {
            k: v for k, v in config.items() if not callable(v) and k != "domain_geometry"
        }
        storage_config["project_key"] = project_key
        storage_config["query_used"] = query
        # Overwrite any client-supplied bounds with the server-resolved
        # canonical bounds so the saved collection's metadata.json reflects
        # what the filter pipeline actually used.
        storage_config["domain_bounds"] = canonical_bounds
        # Mark this collection as originating from the streaming pipeline
        # so it's distinguishable from polling-based realtime collections
        # in the UI / metadata.
        storage_config["collection_source"] = "streaming"
        storage_config.setdefault("mode", "realtime")

        collection_start_lock.acquire()
        collection_lock_acquired = True
        if shutting_down():
            return jsonify(success=False,error='The service is shutting down'),503
        active_jobs = JobService.get_active_jobs(project_key, JobType.TWEET_COLLECTION)
        if active_jobs:
            return jsonify({'success': False, 'error': 'A collection is already running for this project',
                            'active_job_id': active_jobs[0]['job_id']}), 409
        if not (project_dir / 'manifest.json').is_file():
            return jsonify({'success': False, 'error': 'Project not found'}), 404

        # Create and start session
        session = _StreamingSession(
            project_key=project_key,
            query=query,
            filter_config=filter_config,
            storage_config=storage_config,
            api_key=api_key,
        )

        # Clean up any stale session
        old = _remove_session(project_key)
        if old:
            old.stop()

        with _sessions_lock:
            _sessions[project_key] = session

        collection_start_lock.release()
        collection_lock_acquired = False
        session.start()

        # Wait for the WebSocket handshake to actually succeed before reporting
        # success. Without this, /start returns success the moment the
        # background thread starts — so a key without streaming entitlement is
        # told the stream began and only fails later. Reporting the real result
        # lets the frontend fall back to near-real-time polling immediately.
        if not session.wait_for_connection(STREAM_CONNECT_TIMEOUT_SECONDS):
            err = session.error or "WebSocket connection could not be established"
            logger.warning(
                "Streaming handshake failed for project '%s': %s", project_key, err
            )
            # Stop the doomed session in the background so /start returns
            # promptly (client.stop() can block on a thread join).
            def stop_failed_session():
                session.stop()
                _remove_session(project_key, expected=session)
            threading.Thread(target=stop_failed_session, name="stream-failed-stop", daemon=True).start()
            return jsonify({
                "success": False,
                "error": f"Live streaming is unavailable ({err}).",
                "streaming_available": False,
            }), 503

        # Lazy-start the watchdog the first time anyone creates a session
        # so background reaping is active for the rest of the process
        # lifetime. start() is idempotent — safe on every call.
        _watchdog.start()

        return jsonify({
            "success": True,
            "message": f"Streaming session started for project '{project_key}'.",
            "session": session.status(),
        }), 200

    except Exception as e:
        response, status = handle_api_error(e, "start streaming session")
        return jsonify(response), status
    finally:
        if collection_lock_acquired:
            collection_start_lock.release()
        if global_start_lock_acquired:
            _global_start_lock.release()
        if start_lock_acquired and start_lock is not None:
            start_lock.release()


@bp.route("/<project_key>/stop", methods=["POST"])
@limiter.limit("10/minute")
def stop_stream(project_key: str):
    """Stop an active streaming session."""
    try:
        session = _get_session(project_key)
        if not session:
            return jsonify({
                "success": False,
                "error": "No active streaming session for this project.",
            }), 404

        from backend_api.services.control_store import authorize_job_cancel
        authorize_job_cancel({'project_key': project_key, 'actor_id': session.storage_config.get('_actor_id')})
        session.stop()
        _remove_session(project_key, expected=session)

        return jsonify({
            "success": True,
            "message": "Streaming session stopped.",
            "session": session.status(),
        }), 200

    except Exception as e:
        response, status = handle_api_error(e, "stop streaming session")
        return jsonify(response), status


@bp.route("/<project_key>/status", methods=["GET"])
@limiter.limit("30/minute")
def stream_status(project_key: str):
    """Get status of the active streaming session for a project."""
    try:
        session = _get_session(project_key)
        if not session:
            return jsonify({
                "success": True,
                "active": False,
                "session": None,
            }), 200

        status = session.status()
        return jsonify({
            "success": True,
            "active": status['is_running'] or status.get('is_finalizing', False),
            "session": status,
        }), 200

    except Exception as e:
        response, status = handle_api_error(e, "get streaming status")
        return jsonify(response), status


@bp.route("/<project_key>/events", methods=["GET"])
@limiter.exempt  # SSE connections are long-lived; rate limiting per-connect is wrong
def stream_events(project_key: str):
    """
    Server-Sent Events endpoint for live tweet delivery.

    The client connects with EventSource and receives tweets as they
    arrive from the twitterapi.io WebSocket. Each event is a JSON-encoded
    normalized tweet dict.

    Event types:
      - "tweet"     : a filtered tweet
      - "status"    : session status update (connected, disconnected, error)
      - "heartbeat" : keep-alive (every 30s)
    """
    session = _get_session(project_key)
    if not session or (not session.is_running and not session.status().get('is_finalizing', False)):
        # Return a short SSE stream with an error event and then close
        def error_stream():
            payload = json.dumps({"error": "No active streaming session", "project_key": project_key})
            yield f"event: error\ndata: {payload}\n\n"
        return Response(
            error_stream(),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    try:
        mailbox = session.subscribe()
    except StreamingSubscriberLimitError as exc:
        # Exception target names are cleared when Python leaves the except
        # block. Materialize the text before returning the lazy generator.
        error_message = str(exc)

        def limit_stream():
            payload = json.dumps({"error": error_message, "project_key": project_key})
            yield f"event: error\ndata: {payload}\n\n"
        return Response(
            limit_stream(),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    def event_stream():
        """Generator that yields SSE-formatted events."""

        def _stopped_payload() -> str:
            return json.dumps({
                "status": "stopped",
                "collection_id": session.collection_id,
                "tweets_received": session.tweets_received,
                "tweets_filtered": session.tweets_filtered,
            })

        try:
            # Send initial status
            status_payload = json.dumps(session.status())
            yield f"event: status\ndata: {status_payload}\n\n"

            last_heartbeat = time.time()
            heartbeat_interval = 30  # seconds

            while session.is_running:
                # Check for new tweets in our mailbox
                if mailbox:
                    item = mailbox.popleft()
                    if item is None:
                        # End-of-stream sentinel — collection_id is now set
                        # if persistence succeeded.
                        yield f"event: status\ndata: {_stopped_payload()}\n\n"
                        break
                    tweet_json = json.dumps(item, default=str)
                    yield f"event: tweet\ndata: {tweet_json}\n\n"
                    last_heartbeat = time.time()
                else:
                    # No tweets waiting — check if we need a heartbeat
                    now = time.time()
                    if now - last_heartbeat >= heartbeat_interval:
                        hb = json.dumps({
                            "tweets_received": session.tweets_received,
                            "tweets_filtered": session.tweets_filtered,
                            "is_connected": session.is_connected,
                        })
                        yield f"event: heartbeat\ndata: {hb}\n\n"
                        last_heartbeat = now

                    # Brief sleep to avoid busy-waiting
                    time.sleep(0.25)

            # A socket close/limit can precede the disk finalization. Deliver
            # the final collection id only after that save has finished.
            session._finalized_event.wait()

            # Loop exited because the session is no longer running (e.g. the
            # WebSocket hit max-reconnects without an explicit stop). Push a
            # final stopped event so the client gets the collection_id and
            # can refresh its collection list.
            yield f"event: status\ndata: {_stopped_payload()}\n\n"

        except GeneratorExit:
            pass
        finally:
            session.unsubscribe(mailbox)

    return Response(
        stream_with_context(event_stream()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
