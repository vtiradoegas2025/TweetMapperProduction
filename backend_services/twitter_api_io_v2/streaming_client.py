"""
WebSocket streaming client for twitterapi.io real-time tweet monitoring.

Connects to the twitterapi.io WebSocket endpoint and dispatches normalized
tweets to an `on_tweet` callback supplied by the owner. Distribution to
SSE subscribers (or any other downstream consumer) is the callback's job.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional

import requests
import websocket

from .client import _normalize_tweet

logger = logging.getLogger(__name__)


def _env_float(name: str, default: float, minimum: float, maximum: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(maximum, value))


WEBSOCKET_URL = "wss://ws.twitterapi.io/twitter/tweet/websocket"
FILTER_RULE_BASE_URL = "https://api.twitterapi.io/oapi/tweet_filter"
PING_INTERVAL_SECONDS = 40
PING_TIMEOUT_SECONDS = 30
RECONNECT_DELAY_MIN_SECONDS = 90
MAX_RECONNECT_ATTEMPTS = 5
FILTER_RULE_MAX_CHARS = 255
FILTER_RULE_API_TIMEOUT_SECONDS = _env_float(
    "STREAMING_RULE_API_TIMEOUT_SECONDS", 10.0, 1.0, 60.0
)
FILTER_RULE_INTERVAL_SECONDS = _env_float(
    "STREAMING_RULE_INTERVAL_SECONDS", 1.0, 0.1, 86400.0
)


@dataclass
class StreamingClient:
    """
    Connects to twitterapi.io WebSocket and streams matching tweets.

    Usage:
        client = StreamingClient(
            api_key="...",
            query="#tornado OR #hail",
            on_tweet=handle_tweet,
        )
        client.start()   # non-blocking; runs in background thread
        ...
        client.stop()     # graceful shutdown
    """

    api_key: str
    query: str
    on_tweet: Optional[Callable[[Dict[str, Any]], None]] = None
    on_error: Optional[Callable[[Exception], None]] = None
    on_connected: Optional[Callable[[], None]] = None
    on_disconnected: Optional[Callable[[], None]] = None
    # Fires exactly once after the background connection loop exits for any
    # reason (graceful stop, max reconnects exceeded, fatal error). Lets
    # owners persist or finalize state without having to call stop() themselves.
    on_terminated: Optional[Callable[[], None]] = None
    usage_context: Optional[Dict[str, Any]] = None

    # Internal state (not constructor args)
    _ws: Optional[websocket.WebSocketApp] = field(default=None, init=False, repr=False)
    _thread: Optional[threading.Thread] = field(default=None, init=False, repr=False)
    _running: bool = field(default=False, init=False, repr=False)
    _connected: bool = field(default=False, init=False, repr=False)
    _reconnect_count: int = field(default=0, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _tweet_count: int = field(default=0, init=False, repr=False)
    _last_error: Optional[str] = field(default=None, init=False, repr=False)
    _rule_id: Optional[str] = field(default=None, init=False, repr=False)
    _owned_rule_tag: Optional[str] = field(default=None, init=False, repr=False)
    _rule_cleanup_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _stop_requested: bool = field(default=False, init=False, repr=False)
    _rule_creation_attempted: bool = field(default=False, init=False, repr=False)
    _rule_tag: str = field(
        default_factory=lambda: f"tweetmapper_{uuid.uuid4().hex[:20]}",
        init=False,
        repr=False,
    )

    def start(self) -> None:
        """Start the WebSocket connection in a background thread."""
        with self._lock:
            if self._stop_requested:
                return
            if self._running:
                logger.warning("StreamingClient.start() called but already running")
                return
            self._running = True

        self._thread = threading.Thread(
            target=self._connection_loop,
            name="twitterapiio-ws-stream",
            daemon=True,
        )
        self._thread.start()
        logger.info("Streaming client started for query: %s", self.query)

    def stop(self, timeout: float = 15) -> None:
        """Gracefully stop the streaming connection."""
        with self._lock:
            self._stop_requested = True
            self._running = False
        deadline=time.monotonic()+max(0,timeout)

        if self._ws:
            try:
                self._ws.close()
            except Exception:
                pass

        # Close/delete immediately, even if the socket's run loop is stuck.
        # Its finally block also calls this idempotent, serialized cleanup.
        self._delete_rule()
        if self._thread and self._thread is not threading.current_thread() and self._thread.is_alive():
            self._thread.join(timeout=max(0,deadline-time.monotonic()))

        logger.info(
            "Streaming client stopped. Total tweets received: %d", self._tweet_count
        )

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def tweet_count(self) -> int:
        return self._tweet_count

    @property
    def last_error(self) -> Optional[str]:
        return self._last_error

    # -- internal ---------------------------------------------------------

    def _connection_loop(self) -> None:
        """Main loop: connect, handle messages, reconnect on failure."""
        try:
            try:
                self._register_and_activate_rule()
            except Exception as exc:
                self._last_error = str(exc)
                self._running = False
                logger.error("WebSocket filter-rule setup failed: %s", exc)
                if self.on_error:
                    self.on_error(exc)
                return

            while self._running and self._reconnect_count < MAX_RECONNECT_ATTEMPTS:
                try:
                    self._connect()
                except Exception as exc:
                    self._last_error = str(exc)
                    logger.error("WebSocket connection error: %s", exc)
                    if self.on_error:
                        self.on_error(exc)

                if not self._running:
                    break

                delay = RECONNECT_DELAY_MIN_SECONDS * max(1, self._reconnect_count)
                self._reconnect_count += 1
                logger.info(
                    "Reconnecting in %ds (attempt %d/%d)",
                    delay,
                    self._reconnect_count,
                    MAX_RECONNECT_ATTEMPTS,
                )
                # Sleep in small chunks so stop() is responsive
                slept = 0.0
                while slept < delay and self._running:
                    time.sleep(min(5.0, delay - slept))
                    slept += 5.0

            if self._reconnect_count >= MAX_RECONNECT_ATTEMPTS and self._running:
                msg = f"Max reconnect attempts ({MAX_RECONNECT_ATTEMPTS}) exceeded"
                logger.error(msg)
                self._last_error = msg
                if self.on_error:
                    self.on_error(RuntimeError(msg))
                self._running = False
        finally:
            self._delete_rule()
            # Always notify owners that the connection loop is done so they
            # can finalize persisted state. Fires regardless of how we exit:
            # graceful stop(), max reconnects exceeded, or unexpected error.
            if self.on_terminated:
                try:
                    self.on_terminated()
                except Exception as exc:
                    logger.warning("on_terminated callback error: %s", exc)

    def _connect(self) -> None:
        """Establish one documented WebSocket connection and block until close.

        Query filtering is configured through the account-level rule API before
        this method runs. The WebSocket endpoint itself takes no query string.
        """
        logger.info("Connecting to WebSocket: %s", WEBSOCKET_URL)

        self._ws = websocket.WebSocketApp(
            WEBSOCKET_URL,
            header={"x-api-key": self.api_key},
            on_open=self._on_open,
            on_message=self._on_message,
            on_error=self._on_ws_error,
            on_close=self._on_close,
        )

        # run_forever blocks until the connection is closed
        self._ws.run_forever(
            ping_interval=PING_INTERVAL_SECONDS,
            ping_timeout=PING_TIMEOUT_SECONDS,
        )

    def _on_open(self, ws: websocket.WebSocketApp) -> None:
        logger.info("WebSocket connected to twitterapi.io")
        self._connected = True
        self._reconnect_count = 0
        self._last_error = None
        if self.on_connected:
            self.on_connected()

    def _on_message(self, ws: websocket.WebSocketApp, raw_message: str) -> None:
        try:
            data = json.loads(raw_message)
        except json.JSONDecodeError:
            logger.warning("Non-JSON message from WebSocket (len=%d)", len(raw_message))
            return

        msg_type = str(data.get("event_type") or data.get("type") or "").lower()

        if msg_type == "connected":
            logger.info("Stream subscription confirmed by server")
            return

        if msg_type in ("ping", "pong", "heartbeat"):
            return

        # Filter-rule matches arrive as event_type="tweet" with a batch in
        # tweets[]. The fast_tweet lane and older payloads carry one tweet.
        tweet_payloads = []
        if msg_type == "tweet" and isinstance(data.get("tweets"), list):
            tweet_payloads = [t for t in data["tweets"] if isinstance(t, dict)]
        elif isinstance(data.get("tweet"), dict):
            tweet_payloads = [data["tweet"]]
        elif isinstance(data.get("data"), dict):
            tweet_payloads = [data["data"]]
        elif msg_type in ("tweet", "fast_tweet") and data.get("id"):
            tweet_payloads = [data]
        else:
            logger.debug("Unrecognized WebSocket message type: %s", msg_type or "none")
            return

        if self.usage_context is not None and tweet_payloads:
            from backend_api.services.usage_service import record_stream_rows
            try:
                record_stream_rows(self.usage_context, len(tweet_payloads))
            except Exception as exc:
                self._last_error = 'Stream accounting failed; collector stopped for review'
                logger.error('%s: %s', self._last_error, type(exc).__name__)
                with self._lock:
                    self._running = False
                ws.close()
                if self.on_error:
                    self.on_error(RuntimeError(self._last_error))
                return
        for tweet_payload in tweet_payloads:
            normalized = _normalize_tweet(tweet_payload)
            if not normalized.get("id"):
                continue

            self._tweet_count += 1

            if self.on_tweet:
                try:
                    self.on_tweet(normalized)
                except Exception as exc:
                    logger.warning("on_tweet callback error: %s", exc)

    def _rule_request(self, method: str, endpoint: str, payload: Dict[str, Any], *, cleanup=False) -> Dict[str, Any]:
        url = f"{FILTER_RULE_BASE_URL}/{endpoint}"
        from backend_api.services import usage_service as usage
        cleanup = cleanup or 'delete' in endpoint.lower()
        reservation = None
        if self.usage_context is not None:
            try:
                reservation = usage.reserve(self.usage_context, kind='stream_rule_cleanup' if cleanup else 'stream_rule', enforce_budget=not cleanup)
            except Exception:
                if not cleanup:
                    raise
                logger.warning('Accounting unavailable during provider rule cleanup; proceeding with cleanup')
        if self._stop_requested and not cleanup:
            if reservation:
                usage.complete(reservation,state='cancelled_before_send')
            raise RuntimeError('Streaming stopped before provider rule request')
        if endpoint=='add_rule':
            self._rule_creation_attempted=True
        try:
            response = requests.request(
                method, url, **({'json':payload} if method.upper()!='GET' else {}),
                headers={"X-API-Key": self.api_key, "Content-Type": "application/json"},
                timeout=min(FILTER_RULE_API_TIMEOUT_SECONDS,5) if cleanup else FILTER_RULE_API_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            if reservation:
                usage.complete(reservation, state='uncertain', detail=type(exc).__name__)
            raise
        try:
            body = response.json()
        except ValueError:
            body = {}
        if endpoint == 'add_rule' and body.get('rule_id'):
            # Keep cleanup possible even if committing the response ledger
            # fails after the provider has created the temporary rule.
            self._rule_id = str(body['rule_id'])
            if self._owned_rule_tag:
                from backend_api.services.stream_rule_service import record_id
                record_id(self._owned_rule_tag,self._rule_id)
        if reservation:
            try:
                usage.complete(reservation, state='completed' if response.status_code < 400 else 'provider_error', detail=f'HTTP {response.status_code}')
            except Exception:
                if not cleanup:
                    raise
                logger.warning('Could not finalize cleanup accounting; provider cleanup response retained')

        if cleanup and response.status_code==404:
            return {'status':'success','already_absent':True}
        if endpoint=='add_rule' and 400<=response.status_code<500 and self._owned_rule_tag and not self._rule_id:
            from backend_api.services.stream_rule_service import deleted
            deleted(self._owned_rule_tag)
        if response.status_code in (401, 403):
            raise RuntimeError(
                f"Twitter API filter-rule access denied ({response.status_code}). "
                "The API key may not have WebSocket/filter-rule permissions."
            )
        if not response.ok:
            detail = body.get("message") or body.get("msg") or response.text[:200]
            raise RuntimeError(
                f"Twitter API filter-rule request failed ({response.status_code}): {detail}"
            )
        if body.get("status") == "error":
            detail = body.get("message") or body.get("msg") or "unknown error"
            raise RuntimeError(f"Twitter API filter-rule request failed: {detail}")
        return body

    def _register_and_activate_rule(self) -> None:
        query = str(self.query or "").strip()
        if not query:
            raise RuntimeError("Cannot start WebSocket streaming without a filter query.")
        if len(query) > FILTER_RULE_MAX_CHARS:
            raise RuntimeError(
                f"WebSocket filter query exceeds the provider's {FILTER_RULE_MAX_CHARS}-character limit."
            )
        if self._stop_requested:
            raise RuntimeError('Streaming was stopped before rule registration')
        from backend_api.services import stream_rule_service as owned
        self._owned_rule_tag=owned.prepare(self.api_key,self.usage_context)
        self._rule_tag=self._owned_rule_tag
        self._rule_creation_attempted=False

        rule_payload = {
            "tag": self._rule_tag,
            "value": query,
            "interval_seconds": FILTER_RULE_INTERVAL_SECONDS,
        }
        try:
            added = self._rule_request("POST", "add_rule", rule_payload)
        except Exception as exc:
            if self._rule_id:
                self._delete_rule()
            else:
                try:
                    if self._rule_creation_attempted:
                        owned.cleanup_pending(self._owned_rule_tag,type(exc).__name__)
                    else:
                        owned.deleted(self._owned_rule_tag)
                except Exception:
                    logger.error('Could not finalize local rule-creation ownership state')
            raise
        rule_id = str(added.get("rule_id") or "").strip()
        if not rule_id:
            owned.cleanup_pending(self._owned_rule_tag,'Provider did not return the created rule ID')
            raise RuntimeError("Twitter API did not return a rule_id for the WebSocket filter.")
        self._rule_id = rule_id

        try:
            if self._stop_requested:
                raise RuntimeError('Streaming was stopped before rule activation')
            self._rule_request(
                "POST",
                "update_rule",
                {
                    "rule_id": rule_id,
                    **rule_payload,
                    "is_effect": 1,
                },
            )
        except Exception:
            self._delete_rule()
            raise

        logger.info("Activated temporary WebSocket filter rule %s", rule_id)

    def _delete_rule(self) -> bool:
        with self._rule_cleanup_lock:
            rule_id=self._rule_id
            if not rule_id:
                return True
            from backend_api.services import stream_rule_service as owned
            if self._owned_rule_tag:
                try:
                    owned.cleanup_pending(self._owned_rule_tag)
                except Exception:
                    logger.warning('Could not persist pending rule cleanup; attempting provider cleanup anyway')
            try:
                self._rule_request('DELETE','delete_rule',{'rule_id':rule_id})
                self._rule_id=None
                if self._owned_rule_tag:
                    owned.deleted(self._owned_rule_tag)
                logger.info('Deleted temporary WebSocket filter rule %s',rule_id)
                return True
            except Exception as exc:
                if self._owned_rule_tag:
                    try:
                        owned.cleanup_pending(self._owned_rule_tag,type(exc).__name__)
                    except Exception:
                        pass
                logger.error('Could not delete owned WebSocket filter rule %s; recovery/manual reconciliation required: %s',rule_id,type(exc).__name__)
                return False

    def _on_ws_error(self, ws: websocket.WebSocketApp, error: Exception) -> None:
        self._last_error = str(error)
        logger.error("WebSocket error: %s", error)
        self._connected = False
        if self.on_error:
            self.on_error(error)

    def _on_close(
        self,
        ws: websocket.WebSocketApp,
        close_status_code: Optional[int],
        close_msg: Optional[str],
    ) -> None:
        logger.info("WebSocket closed: code=%s msg=%s", close_status_code, close_msg)
        self._connected = False
        if self.on_disconnected:
            self.on_disconnected()
