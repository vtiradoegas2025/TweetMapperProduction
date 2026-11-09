"""
Project-scoped audit logging service.

Stores one JSON object per line (JSONL) in per-project files under:
    {project_dir}/logs/audit_YYYYMMDD.jsonl
"""
from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

from backend_api.utils.project_config import get_project_dir

logger = logging.getLogger(__name__)


class AuditLogService:
    """Append/read/export project audit logs with retention policies."""

    LOG_FILE_PREFIX = "audit_"
    LOG_FILE_SUFFIX = ".jsonl"
    LOCK_FILE_NAME = ".audit_lock"

    DEFAULT_RETENTION_DAYS = 30
    DEFAULT_MAX_TOTAL_BYTES = 50 * 1024 * 1024  # 50MB

    _FORBIDDEN_DETAIL_KEYS = {
        "text",
        "tweets",
        "raw_tweets",
        "filtered_tweets",
        "geojson",
        "domain_geojson",
        "media",
        "image_data",
        "payload",
        "request_body",
        "response_body",
    }
    _SENSITIVE_KEY_FRAGMENTS = ("password", "secret", "token", "authorization", "api_key")

    @staticmethod
    def _utcnow() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _utcnow_iso() -> str:
        return AuditLogService._utcnow().isoformat().replace("+00:00", "Z")

    @staticmethod
    def parse_timestamp(value: Optional[str]) -> Optional[datetime]:
        """Parse ISO timestamp (supports trailing Z). Returns UTC-aware datetime."""
        if not value:
            return None
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except Exception:
            return None
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    @staticmethod
    def _normalize_timestamp(value: Optional[str]) -> str:
        dt = AuditLogService.parse_timestamp(value)
        if not dt:
            dt = AuditLogService._utcnow()
        return dt.isoformat().replace("+00:00", "Z")

    @staticmethod
    def _coerce_int(value: Any, default: int, minimum: int) -> int:
        try:
            coerced = int(value)
        except Exception:
            return default
        return max(minimum, coerced)

    @staticmethod
    def _get_logs_dir(project_key: str, create: bool = True) -> Path:
        project_dir = get_project_dir(project_key)
        logs_dir = project_dir / "logs"
        if create:
            logs_dir.mkdir(parents=True, exist_ok=True)
        return logs_dir

    @staticmethod
    def _list_log_files(logs_dir: Path) -> List[Path]:
        if not logs_dir.exists():
            return []
        files = [
            p for p in logs_dir.iterdir()
            if p.is_file()
            and p.name.startswith(AuditLogService.LOG_FILE_PREFIX)
            and p.name.endswith(AuditLogService.LOG_FILE_SUFFIX)
        ]
        return sorted(files, key=lambda p: p.name)

    @staticmethod
    def _extract_log_date(path: Path) -> Optional[datetime]:
        stem = path.stem  # audit_YYYYMMDD
        if not stem.startswith(AuditLogService.LOG_FILE_PREFIX):
            return None
        raw = stem[len(AuditLogService.LOG_FILE_PREFIX):]
        try:
            return datetime.strptime(raw, "%Y%m%d").replace(tzinfo=timezone.utc)
        except Exception:
            return None

    @staticmethod
    def _current_log_file(logs_dir: Path) -> Path:
        return logs_dir / f"{AuditLogService.LOG_FILE_PREFIX}{AuditLogService._utcnow().strftime('%Y%m%d')}{AuditLogService.LOG_FILE_SUFFIX}"

    @staticmethod
    def _sanitize_primitive(value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return value
        if isinstance(value, str):
            value = value.strip()
            if len(value) > 240:
                return value[:240] + "..."
            return value
        return str(value)[:240]

    @staticmethod
    def _sanitize_details(details: Any, depth: int = 0) -> Dict[str, Any]:
        if not isinstance(details, dict) or depth > 2:
            return {}

        sanitized: Dict[str, Any] = {}
        for raw_key, raw_value in details.items():
            key = str(raw_key)
            key_l = key.lower()
            if key_l in AuditLogService._FORBIDDEN_DETAIL_KEYS:
                continue
            if any(fragment in key_l for fragment in AuditLogService._SENSITIVE_KEY_FRAGMENTS):
                continue

            if isinstance(raw_value, dict):
                nested = AuditLogService._sanitize_details(raw_value, depth=depth + 1)
                if nested:
                    sanitized[key] = nested
                continue

            if isinstance(raw_value, list):
                # Keep only short primitive lists; otherwise store count metadata.
                if len(raw_value) <= 20 and all(not isinstance(v, (dict, list)) for v in raw_value):
                    sanitized[key] = [AuditLogService._sanitize_primitive(v) for v in raw_value]
                else:
                    sanitized[f"{key}_count"] = len(raw_value)
                continue

            sanitized[key] = AuditLogService._sanitize_primitive(raw_value)

        return sanitized

    @staticmethod
    def _normalize_event(project_key: str, event: Dict[str, Any]) -> Dict[str, Any]:
        status_code = 0
        try:
            status_code = int(event.get("status_code") or 0)
        except Exception:
            status_code = 0

        duration_ms = 0
        try:
            duration_ms = int(event.get("duration_ms") or 0)
        except Exception:
            duration_ms = 0

        normalized_event_type = "error" if event.get("event_type") == "error" else "action"
        details = AuditLogService._sanitize_details(event.get("details", {}))

        return {
            "timestamp": AuditLogService._normalize_timestamp(event.get("timestamp")),
            "event_id": str(event.get("event_id") or uuid.uuid4().hex),
            "request_id": str(event.get("request_id") or ""),
            "project_key": str(project_key),
            "event_type": normalized_event_type,
            "operation": str(event.get("operation") or "unknown"),
            "http_method": str(event.get("http_method") or ""),
            "path": str(event.get("path") or ""),
            "status_code": status_code,
            "duration_ms": max(0, duration_ms),
            "actor": str(event.get("actor") or "unknown"),
            "message": AuditLogService._sanitize_primitive(event.get("message") or ""),
            "details": details,
        }

    @staticmethod
    def _apply_retention_locked(logs_dir: Path, retention_days: int, max_total_bytes: int) -> None:
        retention_days = AuditLogService._coerce_int(
            retention_days,
            AuditLogService.DEFAULT_RETENTION_DAYS,
            minimum=1,
        )
        max_total_bytes = AuditLogService._coerce_int(
            max_total_bytes,
            AuditLogService.DEFAULT_MAX_TOTAL_BYTES,
            minimum=1024,
        )

        now = AuditLogService._utcnow()
        cutoff = now - timedelta(days=retention_days)

        # Time-based pruning first.
        for path in list(AuditLogService._list_log_files(logs_dir)):
            try:
                file_date = AuditLogService._extract_log_date(path)
                if file_date and file_date < cutoff:
                    path.unlink(missing_ok=True)
            except Exception as exc:
                logger.warning(f"Failed to prune old audit log file {path.name}: {exc}")

        # Size-based pruning next.
        tracked: List[Tuple[Path, int, float]] = []
        total_size = 0
        for path in AuditLogService._list_log_files(logs_dir):
            try:
                stat = path.stat()
            except Exception:
                continue
            tracked.append((path, stat.st_size, stat.st_mtime))
            total_size += stat.st_size

        if total_size <= max_total_bytes:
            return

        # Oldest files first, while preserving at least one file.
        tracked.sort(key=lambda item: (item[2], item[0].name))
        while total_size > max_total_bytes and len(tracked) > 1:
            path, size, _ = tracked.pop(0)
            try:
                path.unlink(missing_ok=True)
                total_size -= size
            except Exception as exc:
                logger.warning(f"Failed to prune audit log file {path.name}: {exc}")

    @staticmethod
    def record_event(
        project_key: str,
        event: Dict[str, Any],
        retention_days: int = DEFAULT_RETENTION_DAYS,
        max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    ) -> None:
        """Append one event to current project log file and enforce retention."""
        if not project_key or not isinstance(event, dict):
            return

        logs_dir = AuditLogService._get_logs_dir(project_key, create=True)
        log_file = AuditLogService._current_log_file(logs_dir)
        lock_file_path = logs_dir / AuditLogService.LOCK_FILE_NAME
        normalized = AuditLogService._normalize_event(project_key, event)
        line = json.dumps(normalized, ensure_ascii=False, separators=(",", ":")) + "\n"

        try:
            # timed_flock gives the audit lock a non-blocking 30s deadline
            # instead of a bare blocking flock that could hang a worker thread.
            from backend_api.services.tweet_storage import timed_flock
            with timed_flock(lock_file_path):
                with open(log_file, "a", encoding="utf-8") as out:
                    out.write(line)
                    out.flush()
                    os.fsync(out.fileno())
                AuditLogService._apply_retention_locked(logs_dir, retention_days, max_total_bytes)
        except Exception as exc:
            logger.warning(f"Failed to record audit event for {project_key}: {exc}")

    @staticmethod
    def _iter_file_events(
        path: Path,
        since_dt: Optional[datetime],
        until_dt: Optional[datetime],
        errors_only: bool,
    ) -> Iterator[Dict[str, Any]]:
        try:
            with open(path, "r", encoding="utf-8") as f:
                for raw_line in f:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except Exception:
                        continue
                    if not isinstance(event, dict):
                        continue

                    timestamp = AuditLogService.parse_timestamp(event.get("timestamp"))
                    if since_dt and (timestamp is None or timestamp < since_dt):
                        continue
                    if until_dt and (timestamp is None or timestamp > until_dt):
                        continue
                    if errors_only and event.get("event_type") != "error":
                        continue
                    yield event
        except FileNotFoundError:
            return
        except Exception as exc:
            logger.warning(f"Failed to read audit log file {path.name}: {exc}")

    @staticmethod
    def iter_events(
        project_key: str,
        since: Optional[str] = None,
        until: Optional[str] = None,
        errors_only: bool = False,
    ) -> Iterator[Dict[str, Any]]:
        logs_dir = AuditLogService._get_logs_dir(project_key, create=False)
        since_dt = AuditLogService.parse_timestamp(since)
        until_dt = AuditLogService.parse_timestamp(until)
        for path in AuditLogService._list_log_files(logs_dir):
            yield from AuditLogService._iter_file_events(path, since_dt, until_dt, errors_only)

    @staticmethod
    def read_events(
        project_key: str,
        since: Optional[str] = None,
        until: Optional[str] = None,
        errors_only: bool = False,
    ) -> List[Dict[str, Any]]:
        return list(AuditLogService.iter_events(project_key, since=since, until=until, errors_only=errors_only))

    @staticmethod
    def serialize_events_jsonl(events: Iterable[Dict[str, Any]]) -> str:
        lines = []
        for event in events:
            if not isinstance(event, dict):
                continue
            lines.append(json.dumps(event, ensure_ascii=False, separators=(",", ":")))
        return "\n".join(lines) + ("\n" if lines else "")

    @staticmethod
    def list_log_files(project_key: str) -> List[Path]:
        logs_dir = AuditLogService._get_logs_dir(project_key, create=False)
        return AuditLogService._list_log_files(logs_dir)

    @staticmethod
    def build_summary(
        project_key: str,
        since: Optional[str] = None,
        until: Optional[str] = None,
        errors_only: bool = False,
        retention_days: int = DEFAULT_RETENTION_DAYS,
        max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    ) -> Dict[str, Any]:
        total = 0
        actions = 0
        errors = 0
        by_operation: Dict[str, int] = {}
        by_status: Dict[str, int] = {}
        first_ts: Optional[datetime] = None
        last_ts: Optional[datetime] = None

        for event in AuditLogService.iter_events(project_key, since=since, until=until, errors_only=errors_only):
            total += 1
            event_type = str(event.get("event_type") or "action")
            if event_type == "error":
                errors += 1
            else:
                actions += 1

            operation = str(event.get("operation") or "unknown")
            by_operation[operation] = by_operation.get(operation, 0) + 1

            status_code = str(event.get("status_code") or "0")
            by_status[status_code] = by_status.get(status_code, 0) + 1

            ts = AuditLogService.parse_timestamp(event.get("timestamp"))
            if ts:
                if first_ts is None or ts < first_ts:
                    first_ts = ts
                if last_ts is None or ts > last_ts:
                    last_ts = ts

        retention_days = AuditLogService._coerce_int(
            retention_days,
            AuditLogService.DEFAULT_RETENTION_DAYS,
            minimum=1,
        )
        max_total_bytes = AuditLogService._coerce_int(
            max_total_bytes,
            AuditLogService.DEFAULT_MAX_TOTAL_BYTES,
            minimum=1024,
        )

        since_dt = AuditLogService.parse_timestamp(since)
        until_dt = AuditLogService.parse_timestamp(until)

        return {
            "project_key": project_key,
            "generated_at": AuditLogService._utcnow_iso(),
            "window": {
                "from": (since_dt or first_ts).isoformat().replace("+00:00", "Z") if (since_dt or first_ts) else None,
                "to": (until_dt or last_ts).isoformat().replace("+00:00", "Z") if (until_dt or last_ts) else None,
            },
            "counts": {
                "total": total,
                "actions": actions,
                "errors": errors,
            },
            "by_operation": dict(sorted(by_operation.items(), key=lambda item: item[0])),
            "by_status": dict(sorted(by_status.items(), key=lambda item: item[0])),
            "retention": {
                "max_days": retention_days,
                "max_total_bytes": max_total_bytes,
            },
        }
