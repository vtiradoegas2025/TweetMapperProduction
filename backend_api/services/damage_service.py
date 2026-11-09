"""
Damage Assessment Toolkit (DAT) service.

Ingests NOAA DAT damage features (points/lines/polygons) for a project's
executed domain and event window into immutable, provenance-stamped snapshots
under ``data/projects/{key}/damage/``.

Mirrors the storage idioms of TweetStorage (``atomic_json_write``, ``file_lock``,
index self-heal, opt-in retention, startup reaper) and the fail-closed domain clip of
``map_service`` / ``domain_collector_v2._within_domain``.

Documented ingestion decisions (see ``docs/DATPLAN_AUDIT.md``):
- window on ``stormdate`` (the only date field common to all three layers);
- freshness via the monotonic ``objectid`` watermark (extractChanges/edit_time
  are not usable), supplemented by object-id-set reconciliation;
- whole-GeoJSON-FeatureCollection storage (domain-scoped events are low-thousands).

Storage layout::

    data/projects/{key}/damage/
      snapshots/dat_{ts}_{hex}/{points,lines,polygons}.geojson
                              /attachments.json
                              /metadata.json
      index.json   # {"snapshots": [...], "active_snapshot_id": ...}
"""
from __future__ import annotations

import hashlib
import json
import logging
from backend_api.utils.artifact_retention import retention_guard
import os
import re
import secrets
import shutil
import time
import threading
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend_api.services.tweet_storage import atomic_json_write, file_lock
from backend_api.utils.domain_bounds import resolve_project_domain
from backend_api.utils.project_config import get_project_dir
from backend_api.utils.bounded_cache import bounded_cache_put
from backend_services.dat_noaa import (
    DATClient,
    ALL_LAYERS,
    LAYER_NAMES,
    LAYER_POINTS,
    OBJECTID_FIELD,
    DEFAULT_DATE_FIELD,
    window_clause,
    combine_where,
)

logger = logging.getLogger(__name__)

# A domain-scoped event is normally low-thousands; this guards
# a pathologically huge domain. Mirrors MAX_TWEETS_PER_COLLECTION.
MAX_DAT_FEATURES_PER_LAYER = 50000
# Immutable DAT snapshots are retained by default. Operators may opt into a
# bounded retention policy, but evidence is never silently deleted out of the
# box. A value of 0 means unlimited.
MAX_DAT_SNAPSHOTS_PER_PROJECT = max(0, int(os.getenv("MAX_DAT_SNAPSHOTS_PER_PROJECT", "0")))
# /status freshness result cache TTL; concurrent clients share one upstream call.
STATUS_CACHE_TTL_SECONDS = 60
def _bounded_env(name, default, low, high):
    try:
        return max(low, min(high, int(os.getenv(name, str(default)))))
    except (ValueError, TypeError):
        return default


CONTENT_CHECK_INTERVAL_SECONDS = _bounded_env('DAT_CONTENT_CHECK_INTERVAL_SECONDS', 300, 60, 3600)
CONTENT_CHECK_MAX_FEATURES = _bounded_env('DAT_CONTENT_CHECK_MAX_FEATURES', 5000, 1, MAX_DAT_FEATURES_PER_LAYER)
ATTACHMENT_CHECK_MAX_IDS = _bounded_env('DAT_ATTACHMENT_CHECK_MAX_IDS', 1000, 1, 5000)
# Survey photos live on the points layer.
ATTACHMENT_LAYER = LAYER_POINTS

# dat_{YYYYMMDDTHHMMSS}_{6hex}
_SNAPSHOT_RE = re.compile(r"dat_\d{8}T\d{6}_[a-f0-9]{6}")


class DamageSyncError(RuntimeError):
    """Raised when a DAT sync cannot proceed (e.g. no executed domain)."""


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _epoch_ms_to_iso(value: Any) -> Optional[str]:
    """ISO-8601 (UTC, Z) for an epoch-millis date field, or None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return (
            datetime.fromtimestamp(float(value) / 1000.0, tz=timezone.utc)
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z")
        )
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _as_iso(value: Any) -> Optional[str]:
    """Best-effort ISO string for a window bound (datetime / ISO str / epoch)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _epoch_ms_to_iso(value if abs(value) > 1e12 else value * 1000)
    return str(value)


def _feature_in_domain(
    feature: Dict[str, Any], bounds: Dict[str, float], geometry: Optional[Any]
) -> bool:
    """True if a DAT feature belongs in the domain.

    Points use point-in-polygon (reusing ``_within_domain``); lines/polygons use
    polygon intersection. Fails CLOSED on any missing/unevaluable geometry,
    matching the rest of the pipeline so out-of-domain damage can never plot.
    """
    geom = feature.get("geometry")
    if not isinstance(geom, dict):
        return False
    gtype = geom.get("type") or ""

    if gtype == "Point":
        coords = geom.get("coordinates")
        if not (isinstance(coords, list) and len(coords) >= 2):
            return False
        try:
            lon, lat = float(coords[0]), float(coords[1])
        except (TypeError, ValueError):
            return False
        try:
            from backend_services.twitter_api_io_v2.domain_collector_v2 import _within_domain
        except Exception:  # pragma: no cover - import guard
            return False
        return _within_domain(lat=lat, lon=lon, bounds=bounds, domain_geometry=geometry)

    # Lines / polygons: keep only when the geometry actually meets the domain.
    # Fail CLOSED on any error / unevaluable geometry (mirrors the point path and
    # _within_domain) so an out-of-domain or malformed feature can never plot.
    try:
        from shapely.geometry import box, shape
        geom_shape = shape(geom)
        if geometry is not None:
            # Precise polygon domain: require intersection with the domain polygon.
            return bool(geometry.intersects(geom_shape))
        # No polygon geometry (point/line domain): the bbox is the only domain we
        # have, so re-check intersection with the domain bbox LOCALLY rather than
        # trusting the server-side envelope filter — defense-in-depth that fails
        # closed on a malformed feature instead of the old unconditional keep.
        return bool(
            box(bounds["west"], bounds["south"], bounds["east"], bounds["north"]).intersects(geom_shape)
        )
    except Exception:
        return False


def _normalize_feature(feature: Dict[str, Any], layer: int) -> Dict[str, Any]:
    """Add provenance + cross-layer normalized keys to a feature's properties
    (originals preserved), so the map/popups/export read common keys despite the
    three layers' divergent schemas."""
    props = feature.get("properties")
    if not isinstance(props, dict):
        props = {}
        feature["properties"] = props

    props["dat_layer"] = LAYER_NAMES.get(layer, str(layer))
    props["dat_objectid"] = props.get("objectid")
    props["dat_ingested_at"] = _utcnow_iso()

    # ISO copies of whichever epoch-millis date fields this layer carries.
    for fld in ("stormdate", "surveydate", "starttime", "endtime", "edit_time"):
        if fld in props:
            iso = _epoch_ms_to_iso(props.get(fld))
            if iso:
                props[f"{fld}_iso"] = iso

    # Cross-layer aliases (points vs lines/polygons name these differently).
    if "wfo" not in props and props.get("office") is not None:
        props["wfo"] = props.get("office")
    if "fatalities" not in props and props.get("deaths") is not None:
        props["fatalities"] = props.get("deaths")
    if "wind" not in props:
        props["wind"] = (
            props.get("windspeed") if props.get("windspeed") is not None else props.get("maxwind")
        )
    return feature


def _ef_distribution(points_fc: Dict[str, Any]) -> Dict[str, int]:
    dist: Dict[str, int] = {}
    for f in (points_fc.get("features") or []):
        ef = (f.get("properties") or {}).get("efscale") or "Unknown"
        dist[ef] = dist.get(ef, 0) + 1
    return dist


class DamageService:
    """Ingest + snapshot NOAA DAT damage for a project."""

    # Per-project freshness cache: project_key -> (monotonic_ts, result).
    _status_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
    _content_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
    _status_gate = threading.RLock()
    _status_inflight: set = set()
    _content_slots = threading.BoundedSemaphore(2)

    # --- paths ---------------------------------------------------------------
    @staticmethod
    def _damage_dir(project_key: str, *, ensure: bool = False) -> Path:
        d = get_project_dir(project_key) / "damage"
        if ensure:
            d.mkdir(parents=True, exist_ok=True)
        return d

    @staticmethod
    def _snapshots_dir(project_key: str, *, ensure: bool = False) -> Path:
        d = DamageService._damage_dir(project_key, ensure=ensure) / "snapshots"
        if ensure:
            d.mkdir(parents=True, exist_ok=True)
        return d

    @staticmethod
    def _index_path(project_key: str, *, ensure: bool = False) -> Path:
        return DamageService._damage_dir(project_key, ensure=ensure) / "index.json"

    @staticmethod
    def _sync_state_path(project_key: str, *, ensure: bool = False) -> Path:
        return DamageService._damage_dir(project_key, ensure=ensure) / "sync_state.json"

    @staticmethod
    def _validate_snapshot_id(snapshot_id: str) -> str:
        if not snapshot_id or not _SNAPSHOT_RE.fullmatch(snapshot_id):
            raise ValueError(f"Invalid snapshot_id: {snapshot_id!r}")
        return snapshot_id

    @staticmethod
    def _new_snapshot_id() -> str:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        return f"dat_{ts}_{secrets.token_hex(3)}"

    @staticmethod
    def _read_json(path: Path) -> Optional[Dict[str, Any]]:
        try:
            with open(path) as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError, UnicodeError, IOError):
            return None

    # --- index ---------------------------------------------------------------
    @staticmethod
    def _index_entry(snapshot_id: str, meta: Dict[str, Any]) -> Dict[str, Any]:
        counts = meta.get("counts") if isinstance(meta.get("counts"), dict) else {}
        return {
            "snapshot_id": snapshot_id,
            "created_at": meta.get("created_at"),
            "counts": counts,
            "total": sum(counts.values()) if counts else 0,
            "window": meta.get("window"),
            'created_by': meta.get('created_by'),
        }

    @staticmethod
    def _has_disk_snapshots(project_key: str) -> bool:
        try:
            return any(
                p.is_dir() and _SNAPSHOT_RE.fullmatch(p.name)
                for p in DamageService._snapshots_dir(project_key).iterdir()
            )
        except (OSError, FileNotFoundError):
            return False

    @staticmethod
    def _complete_snapshot_metadata(directory: Path) -> Optional[Dict[str, Any]]:
        """Admit only complete immutable snapshots when recovering an index."""
        if directory.is_symlink():
            return None
        required = ['metadata.json', 'attachments.json', 'object_ids.json', 'sync_state.json']
        required += [f'{name}.geojson' for name in LAYER_NAMES.values()]
        values = {}
        for name in required:
            path = directory / name
            if path.is_symlink() or not path.is_file():
                return None
            value = DamageService._read_json(path)
            if not isinstance(value, dict):
                return None
            values[name] = value
        for name in LAYER_NAMES.values():
            fc = values[f'{name}.geojson']
            if fc.get('type') != 'FeatureCollection' or not isinstance(fc.get('features'), list):
                return None
        metadata = values['metadata.json']
        if not metadata or metadata.get('snapshot_id', directory.name) != directory.name:
            return None
        return metadata

    @staticmethod
    def _rebuild_index(project_key: str) -> Dict[str, Any]:
        """Rebuild the index by scanning snapshots/dat_*/metadata.json."""
        sdir = DamageService._snapshots_dir(project_key)
        try:
            dirs = [p for p in sdir.iterdir() if p.is_dir() and _SNAPSHOT_RE.fullmatch(p.name)]
        except (OSError, FileNotFoundError):
            dirs = []
        snaps = []
        for directory in sorted(dirs, key=lambda x: x.name):
            metadata = DamageService._complete_snapshot_metadata(directory)
            if metadata is not None:
                snaps.append(DamageService._index_entry(directory.name, metadata))
        state = DamageService._read_json(DamageService._sync_state_path(project_key)) or {}
        active = state.get('active_snapshot_id')
        return {"snapshots": snaps, "active_snapshot_id": active if any(s['snapshot_id'] == active for s in snaps) else None}

    @staticmethod
    def _load_index(project_key: str) -> Dict[str, Any]:
        path = DamageService._index_path(project_key)
        if path.exists():
            try:
                with open(path) as f:
                    idx = json.load(f)
                if isinstance(idx, dict) and isinstance(idx.get("snapshots"), list):
                    if not idx["snapshots"] and DamageService._has_disk_snapshots(project_key):
                        logger.warning(
                            "damage index for %s empty but snapshots exist; rebuilding", project_key
                        )
                        return DamageService._rebuild_index(project_key)
                    return idx
            except (json.JSONDecodeError, IOError) as e:
                logger.warning("damage index for %s corrupt (%s); rebuilding", project_key, e)
        return DamageService._rebuild_index(project_key)

    @staticmethod
    def _save_index(project_key: str, index: Dict[str, Any]) -> None:
        atomic_json_write(DamageService._index_path(project_key, ensure=True), index)

    @staticmethod
    def _delete_snapshot_dir(project_key: str, snapshot_id: str) -> None:
        try:
            DamageService._validate_snapshot_id(snapshot_id)
        except ValueError:
            return
        d = DamageService._snapshots_dir(project_key) / snapshot_id
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)

    @staticmethod
    def _prune_snapshots(project_key: str, index: Dict[str, Any], protected=None) -> List[str]:
        """Apply an explicitly configured FIFO cap, never deleting the active one.

        The default cap is zero (unlimited), because DAT snapshots are evidence
        artifacts and must not disappear merely because another sync ran.
        """
        if MAX_DAT_SNAPSHOTS_PER_PROJECT <= 0:
            return []
        if len(index.get("snapshots", [])) <= MAX_DAT_SNAPSHOTS_PER_PROJECT:
            return []
        active = index.get("active_snapshot_id")
        protected = protected or set()
        removable = [s for s in index["snapshots"] if s.get("snapshot_id") != active and s.get('snapshot_id') not in protected]
        victims = []
        while len(index["snapshots"]) > MAX_DAT_SNAPSHOTS_PER_PROJECT and removable:
            victim = removable.pop(0).get("snapshot_id")
            index["snapshots"] = [s for s in index["snapshots"] if s.get("snapshot_id") != victim]
            victims.append(victim)
            logger.info(
                "Pruned DAT snapshot %s for %s (cap %d)",
                victim, project_key, MAX_DAT_SNAPSHOTS_PER_PROJECT,
            )
        return victims

    # --- snapshot write ------------------------------------------------------
    @staticmethod
    def _write_snapshot(
        project_key: str,
        snapshot_id: str,
        layers_fc: Dict[int, Dict[str, Any]],
        attachments: Dict[str, Any],
        metadata: Dict[str, Any],
        oid_sets: Dict[str, Any],
        bbox_oid_sets: Optional[Dict[str, Any]] = None,
        source_original: Optional[Dict[str, Any]] = None,
        bbox_content_fingerprints: Optional[Dict[str, Any]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> None:
        """Write a snapshot directory atomically: build into ``{id}.tmp`` then
        rename into place, so a crash leaves a reapable ``*.tmp`` not a partial
        snapshot. ``object_ids.json`` records the per-layer objectid set, the
        clipped export set. ``object_ids_bbox.json`` records the same bbox-only
        universe that ``status()`` compares against, preventing non-convergent
        freshness for non-rectangular domains."""
        sdir = DamageService._snapshots_dir(project_key, ensure=True)
        final = sdir / snapshot_id
        tmp = sdir / f"{snapshot_id}.tmp"
        if final.exists():
            raise DamageSyncError(f"DAT snapshot {snapshot_id} already exists; refusing to overwrite it")
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        try:
            for layer, fc in layers_fc.items():
                atomic_json_write(tmp / f"{LAYER_NAMES[layer]}.geojson", fc)
            atomic_json_write(tmp / "attachments.json", attachments)
            atomic_json_write(tmp / "object_ids.json", oid_sets)
            atomic_json_write(tmp / "object_ids_bbox.json", bbox_oid_sets or oid_sets)
            atomic_json_write(tmp / "metadata.json", metadata)
            if source_original is not None:
                atomic_json_write(tmp / 'source_original.json', source_original)
            if bbox_content_fingerprints is not None:
                atomic_json_write(tmp / 'content_fingerprints_bbox.json', bbox_content_fingerprints)
            atomic_json_write(tmp / "sync_state.json", {
                "snapshot_id": snapshot_id,
                "synced_at": metadata.get("created_at"),
                "counts": metadata.get("counts") or {},
                "total": metadata.get("total", 0),
                "truncated": metadata.get("truncated") or {},
                "watermark": metadata.get("watermark") or {},
                "window": metadata.get("window") or {},
                "source": metadata.get("source") or {},
            })
            if final.exists():
                raise DamageSyncError(f"DAT snapshot {snapshot_id} already exists; refusing to overwrite it")
            if cancel_check and cancel_check():
                raise DamageSyncError('DAT sync cancelled')
            os.replace(tmp, final)  # atomic dir swap on the same filesystem
        finally:
            if tmp.exists():
                shutil.rmtree(tmp, ignore_errors=True)

    @staticmethod
    @retention_guard
    def _register_snapshot(
        project_key: str, snapshot_id: str, metadata: Dict[str, Any], *, set_active: bool
    ) -> None:
        """Add the snapshot to the index (and maybe activate) under the project
        lock; prune to the cap. Background callers pass set_active=False so they
        don't steal the snapshot the user is viewing (mirrors save_collection)."""
        project_dir = get_project_dir(project_key)
        protected = set()
        if MAX_DAT_SNAPSHOTS_PER_PROJECT > 0:
            from backend_api.utils.artifact_retention import protected_artifact_ids
            protected = protected_artifact_ids(project_key, 'dat_snapshot',
                [s.get('snapshot_id') for s in DamageService.list_snapshots(project_key)])
        with file_lock(project_dir):
            index = DamageService._load_index(project_key)
            index["snapshots"] = [
                s for s in index.get("snapshots", []) if s.get("snapshot_id") != snapshot_id
            ]
            index["snapshots"].append(DamageService._index_entry(snapshot_id, metadata))
            if not set_active and index.get('active_snapshot_id') == snapshot_id:
                index['active_snapshot_id'] = None
            if set_active:
                index["active_snapshot_id"] = snapshot_id
            victims = DamageService._prune_snapshots(project_key, index, protected=protected)
            DamageService._save_index(project_key, index)
            atomic_json_write(DamageService._sync_state_path(project_key, ensure=True), {
                "last_snapshot_id": snapshot_id,
                "last_synced_at": metadata.get("created_at"),
                "active_snapshot_id": index.get("active_snapshot_id"),
                "counts": metadata.get("counts") or {},
                "total": metadata.get("total", 0),
                "truncated": metadata.get("truncated") or {},
                "watermark": metadata.get("watermark") or {},
                "window": metadata.get("window") or {},
            })
            for victim in victims:
                DamageService._delete_snapshot_dir(project_key, victim)

    @staticmethod
    def _resolve_event_window(
        project_key: str, start: Any, end: Any
    ) -> Tuple[Any, Any, str]:
        """Resolve the effective ``stormdate`` window for a sync.

        Client-supplied bounds narrow the project's saved event window; they can
        never expand it. For any bound the caller leaves as None, use the saved
        project event window
        (``collection_config.start_time``/``end_time`` in ``domain_selection.json``
        — the same window tweet collection uses), so a sync is scoped to the
        event rather than all of history. With neither source the window is
        unbounded and uses only the project bounding box.

        Returns ``(effective_start, effective_end, source)`` where ``source`` is
        ``"client"``, ``"collection_config"`` or ``"none"`` — recorded for
        snapshot provenance.
        """
        cc: Dict[str, Any] = {}
        try:
            from backend_api.services.domain_service import DomainService
            cc = (DomainService.get_domain(project_key) or {}).get("collection_config") or {}
        except Exception as e:  # never fail a sync over an unreadable config
            logger.warning("DAT could not read collection_config for %s: %s", project_key, e)
        cfg_start = cc.get("start_time")
        cfg_end = cc.get("end_time")

        def as_dt(value: Any) -> Optional[datetime]:
            if value is None:
                return None
            if isinstance(value, datetime):
                return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
            if isinstance(value, str):
                try:
                    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
                    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
                except ValueError:
                    return None
            return None

        start_dt, end_dt = as_dt(start), as_dt(end)
        cfg_start_dt, cfg_end_dt = as_dt(cfg_start), as_dt(cfg_end)
        if start is not None and start_dt is None:
            raise DamageSyncError("Invalid DAT start date")
        if end is not None and end_dt is None:
            raise DamageSyncError("Invalid DAT end date")
        if cfg_start is not None and cfg_start_dt is None:
            raise DamageSyncError("The project event start date is invalid")
        if cfg_end is not None and cfg_end_dt is None:
            raise DamageSyncError("The project event end date is invalid")
        eff_start_dt = max(v for v in (start_dt, cfg_start_dt) if v is not None) if (start_dt or cfg_start_dt) else None
        eff_end_dt = min(v for v in (end_dt, cfg_end_dt) if v is not None) if (end_dt or cfg_end_dt) else None
        if eff_start_dt and eff_end_dt and eff_start_dt > eff_end_dt:
            raise DamageSyncError("The requested DAT dates do not overlap this project's event window")

        eff_start: Any = eff_start_dt
        eff_end: Any = eff_end_dt
        if eff_start is None and eff_end is None:
            source = "none"
        elif cfg_start_dt is not None or cfg_end_dt is not None:
            if ((start_dt and cfg_start_dt and start_dt < cfg_start_dt)
                    or (end_dt and cfg_end_dt and end_dt > cfg_end_dt)):
                source = "client_clamped_to_collection_config"
            else:
                source = "collection_config" if start is None and end is None else "client_within_collection_config"
        elif start is not None or end is not None:
            source = "client"
        else:
            source = "collection_config"
        return eff_start, eff_end, source

    # --- public: sync --------------------------------------------------------
    @staticmethod
    def sync(
        project_key: str,
        *,
        start: Any = None,
        end: Any = None,
        max_features: int = MAX_DAT_FEATURES_PER_LAYER,
        set_active: bool = False,
        cancel_check: Optional[Callable[[], bool]] = None,
        client: Optional[DATClient] = None,
        created_by: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Pull DAT for the project's authoritative domain + stormdate window,
        clip fail-closed, normalize, and write one immutable snapshot.

        Returns a summary (snapshot id, per-layer counts, truncation, watermark).
        Raises DamageSyncError if the project has no executed domain to scope to.
        """
        get_project_dir(project_key)  # path-safety (raises SecurityError on bad key)

        bounds, geometry = resolve_project_domain(project_key, require_executed=True)
        if not bounds:
            raise DamageSyncError(
                "This project has no executed domain. Execute a domain before syncing DAT."
            )
        bbox = (bounds["west"], bounds["south"], bounds["east"], bounds["north"])
        # Default the window to the project's saved event window when the caller
        # gives no explicit bound, so a sync is scoped to the event rather than
        # all of history. Client bounds may only narrow it.
        start, end, window_source = DamageService._resolve_event_window(project_key, start, end)
        window = window_clause(DEFAULT_DATE_FIELD, start, end)
        where = combine_where(window)
        if window_source == "none":
            logger.info(
                "DAT sync %s: no event window resolved (bbox-only, unbounded by date)",
                project_key,
            )

        client = client or DATClient()
        layers_fc: Dict[int, Dict[str, Any]] = {}
        source_original: Dict[str, Any] = {}
        counts: Dict[str, int] = {}
        truncated: Dict[str, bool] = {}
        watermark: Dict[str, Optional[int]] = {}
        bbox_oid_sets: Dict[str, List[int]] = {}
        bbox_content_fingerprints = {}

        for layer in ALL_LAYERS:
            if cancel_check and cancel_check():
                raise DamageSyncError("DAT sync cancelled")
            fc = client.query_features(
                layer, where=where, bbox=bbox, max_features=max_features, cancel_check=cancel_check
            )
            name = LAYER_NAMES[layer]
            bbox_content_fingerprints[name] = {
                str(f['properties']['objectid']): DamageService._feature_digest(_normalize_feature(deepcopy(f), layer))
                for f in fc.get('features', [])
                if isinstance(f.get('properties'), dict) and f['properties'].get('objectid') is not None
            }
            bbox_oid_sets[name] = sorted(
                int(f["properties"]["objectid"])
                for f in fc.get("features", [])
                if isinstance(f.get("properties"), dict) and f["properties"].get("objectid") is not None
            )
            kept = [f for f in fc.get("features", []) if _feature_in_domain(f, bounds, geometry)]
            source_original[name] = {'type': 'FeatureCollection', 'features': deepcopy(kept)}
            for f in kept:
                _normalize_feature(f, layer)
            layers_fc[layer] = {"type": "FeatureCollection", "features": kept}
            counts[name] = len(kept)
            truncated[name] = bool(fc.get("truncated"))
            try:
                watermark[name] = client.max_object_id(layer, where=where, bbox=bbox)
            except Exception as e:
                logger.warning("DAT watermark failed for %s/%s: %s", project_key, name, e)
                watermark[name] = None

        # Survey photos (points layer); best-effort - never fail the sync on these.
        attachments: Dict[str, Any] = {}
        attachments_complete = True
        try:
            point_oids = [
                int(f["properties"]["objectid"])
                for f in layers_fc[LAYER_POINTS]["features"]
                if isinstance(f.get("properties"), dict) and f["properties"].get("objectid") is not None
            ]
            if point_oids:
                attachments = {
                    str(k): v for k, v in client.attachments(ATTACHMENT_LAYER, point_oids).items()
                }
        except Exception as e:
            logger.warning("DAT attachments fetch failed for %s: %s", project_key, e)
            attachments_complete = False

        if cancel_check and cancel_check():
            raise DamageSyncError("DAT sync cancelled")

        snapshot_id = DamageService._new_snapshot_id()
        created_at = _utcnow_iso()
        metadata = {
            "snapshot_id": snapshot_id,
            "created_at": created_at,
            "project_key": project_key,
            'created_by': deepcopy(created_by) if created_by else {'id': 'service:system', 'name': 'System'},
            "domain_bounds": bounds,
            "bbox": list(bbox),
            "window": {
                "field": DEFAULT_DATE_FIELD,
                "start": _as_iso(start),
                "end": _as_iso(end),
                "source": window_source,
            },
            "where": where,
            "counts": counts,
            "total": sum(counts.values()),
            "truncated": truncated,
            "watermark": watermark,
            "ef_distribution": _ef_distribution(layers_fc.get(LAYER_POINTS, {})),
            "attachment_count": sum(len(v) for v in attachments.values()),
            'attachments_complete': attachments_complete,
            'source_notice': 'NOAA DAT survey information may be preliminary and revised. Source-original fields are preserved separately.',
            'domain_geometry_wkt': getattr(geometry, 'context', geometry).wkt if geometry is not None else None,
            "source": {
                "feature_server": client.base_url,
                "layers": {LAYER_NAMES[l]: l for l in ALL_LAYERS},
            },
        }

        # Per-layer objectid set: the baseline for freshness reconciliation.
        oid_sets = {
            LAYER_NAMES[layer]: sorted(
                int(f["properties"]["objectid"])
                for f in layers_fc[layer]["features"]
                if isinstance(f.get("properties"), dict) and f["properties"].get("objectid") is not None
            )
            for layer in ALL_LAYERS
        }

        DamageService._write_snapshot(
            project_key,
            snapshot_id,
            layers_fc,
            attachments,
            metadata,
            oid_sets,
            bbox_oid_sets=bbox_oid_sets,
            source_original=source_original,
            bbox_content_fingerprints=bbox_content_fingerprints,
            cancel_check=cancel_check,
        )
        DamageService._register_snapshot(project_key, snapshot_id, metadata, set_active=set_active)
        DamageService._invalidate_status_cache(project_key)

        logger.info(
            "DAT sync %s for %s: counts=%s%s",
            snapshot_id, project_key, counts,
            (" truncated=" + str({k: v for k, v in truncated.items() if v})) if any(truncated.values()) else "",
        )
        return {
            "snapshot_id": snapshot_id,
            "created_at": created_at,
            "counts": counts,
            "total": metadata["total"],
            "truncated": truncated,
            "watermark": watermark,
            "attachment_count": metadata["attachment_count"],
            "set_active": set_active,
        }

    # --- public: read --------------------------------------------------------
    @staticmethod
    def list_snapshots(project_key: str) -> List[Dict[str, Any]]:
        get_project_dir(project_key)
        return DamageService._load_index(project_key).get("snapshots", [])

    @staticmethod
    def get_active_snapshot_id(project_key: str) -> Optional[str]:
        get_project_dir(project_key)
        return DamageService._load_index(project_key).get("active_snapshot_id")

    @staticmethod
    @retention_guard
    def set_active_snapshot(project_key: str, snapshot_id: str) -> bool:
        DamageService._validate_snapshot_id(snapshot_id)
        project_dir = get_project_dir(project_key)
        with file_lock(project_dir):
            index = DamageService._load_index(project_key)
            if not any(s.get("snapshot_id") == snapshot_id for s in index.get("snapshots", [])):
                return False
            index["active_snapshot_id"] = snapshot_id
            DamageService._save_index(project_key, index)
            state = DamageService._read_json(DamageService._sync_state_path(project_key)) or {}
            state["active_snapshot_id"] = snapshot_id
            atomic_json_write(DamageService._sync_state_path(project_key, ensure=True), state)
        DamageService._invalidate_status_cache(project_key)
        return True

    @staticmethod
    def _invalidate_status_cache(project_key: str) -> None:
        prefix = f"{project_key}:"
        for key in list(DamageService._status_cache):
            if key == project_key or key.startswith(prefix):
                DamageService._status_cache.pop(key, None)
        for key in list(DamageService._content_cache):
            if key.startswith(prefix):
                DamageService._content_cache.pop(key, None)

    @staticmethod
    def _feature_digest(feature: Dict[str, Any]) -> str:
        """Stable content digest, ignoring per-sync ingestion bookkeeping."""
        clean = json.loads(json.dumps(feature))
        props = clean.get("properties")
        if isinstance(props, dict):
            props.pop("dat_ingested_at", None)
        payload = json.dumps(clean, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @staticmethod
    def diff_snapshots(
        project_key: str,
        from_snapshot_id: Optional[str],
        to_snapshot_id: str,
    ) -> Dict[str, Any]:
        """Return object-id changes between two immutable snapshots."""
        before = DamageService.read_snapshot(project_key, from_snapshot_id) if from_snapshot_id else None
        if from_snapshot_id and before is None:
            raise FileNotFoundError(f'DAT snapshot {from_snapshot_id} not found')
        after = DamageService.read_snapshot(project_key, to_snapshot_id)
        if after is None:
            raise FileNotFoundError(f"DAT snapshot {to_snapshot_id} not found")
        layers: Dict[str, Any] = {}
        old_meta, new_meta = (before or {}).get('metadata') or {}, after.get('metadata') or {}
        warnings = []
        if before and any(old_meta.get(key) != new_meta.get(key)
                          for key in ('bbox', 'where', 'domain_geometry_wkt')):
            warnings.append('These snapshots use different domain or event-window scopes; differences may reflect selection changes rather than NOAA revisions.')
        details, remaining_details, details_truncated = {}, 200, False
        for name in LAYER_NAMES.values():
            def by_oid(snapshot: Optional[Dict[str, Any]]) -> Dict[int, Dict[str, Any]]:
                features = (((snapshot or {}).get("layers") or {}).get(name) or {}).get("features") or []
                out: Dict[int, Dict[str, Any]] = {}
                for feature in features:
                    oid = (feature.get("properties") or {}).get("objectid")
                    if oid is not None:
                        out[int(oid)] = feature
                return out

            old, new = by_oid(before), by_oid(after)
            old_ids, new_ids = set(old), set(new)
            old_complete = not bool((old_meta.get('truncated') or {}).get(name))
            new_complete = not bool((new_meta.get('truncated') or {}).get(name))
            if not old_complete or not new_complete:
                warnings.append(f'{name}: a snapshot is truncated; additions/removals hidden by its cap cannot be confirmed.')
            updated = sorted(
                oid for oid in old_ids & new_ids
                if DamageService._feature_digest(old[oid]) != DamageService._feature_digest(new[oid])
            )
            layers[name] = {
                "added": sorted(new_ids - old_ids) if old_complete else [],
                "updated": updated,
                "removed": sorted(old_ids - new_ids) if new_complete else [],
            }
            details[name] = {}
            for oid in updated:
                if remaining_details <= 0:
                    details_truncated = True
                    break
                old_props, new_props = old[oid].get('properties') or {}, new[oid].get('properties') or {}
                changed = [key for key in sorted(old_props.keys() | new_props.keys())
                           if key != 'dat_ingested_at' and old_props.get(key) != new_props.get(key)]
                details[name][str(oid)] = {
                    'changed_fields': changed,
                    'geometry_changed': old[oid].get('geometry') != new[oid].get('geometry'),
                    'properties': {key: {'before': old_props.get(key), 'after': new_props.get(key)} for key in changed},
                }
                remaining_details -= 1
        old_attachments, new_attachments = (before or {}).get('attachments') or {}, after.get('attachments') or {}
        old_photos_complete = old_meta.get('attachments_complete') is not False and not bool((old_meta.get('truncated') or {}).get('points'))
        new_photos_complete = new_meta.get('attachments_complete') is not False and not bool((new_meta.get('truncated') or {}).get('points'))
        if not old_photos_complete or not new_photos_complete:
            warnings.append('Attachment metadata is incomplete in a snapshot; unobserved photo additions/removals cannot be confirmed.')
        attachment_changes = {}
        for oid in sorted(old_attachments.keys() | new_attachments.keys()):
            old = DamageService._attachment_by_id(old_attachments.get(oid))
            new = DamageService._attachment_by_id(new_attachments.get(oid))
            changes = {'added': sorted(new.keys() - old.keys()) if old_photos_complete else [],
                       'updated': sorted(aid for aid in old.keys() & new.keys() if old[aid] != new[aid]),
                       'removed': sorted(old.keys() - new.keys()) if new_photos_complete else []}
            if any(changes.values()):
                attachment_changes[oid] = changes
        return {
            "from_snapshot_id": from_snapshot_id,
            "to_snapshot_id": to_snapshot_id,
            'complete': not warnings,
            'comparison_warnings': warnings,
            "layers": layers,
            'details': details,
            'details_truncated': details_truncated,
            'attachment_updated': sorted(int(oid) for oid in attachment_changes),
            'attachment_changes': attachment_changes,
            "counts": {
                name: {kind: len(ids) for kind, ids in changes.items()}
                for name, changes in layers.items()
            },
        }

    @staticmethod
    def apply_snapshot(
        project_key: str,
        snapshot_id: str,
        *,
        from_snapshot_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Explicitly promote a snapshot and return its frozen data plus diff."""
        diff = DamageService.diff_snapshots(project_key, from_snapshot_id or DamageService.get_active_snapshot_id(project_key), snapshot_id)
        if not DamageService.set_active_snapshot(project_key, snapshot_id):
            return None
        return {"snapshot": DamageService.read_snapshot(project_key, snapshot_id), "diff": diff}

    @staticmethod
    @retention_guard(read_kind='dat_snapshot',artifact_arg='snapshot_id',result_key='snapshot_id')
    def read_snapshot(project_key: str, snapshot_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Load a snapshot (active by default): metadata + the three layer
        FeatureCollections + attachments."""
        get_project_dir(project_key)
        if snapshot_id is None:
            snapshot_id = DamageService.get_active_snapshot_id(project_key)
        if not snapshot_id:
            return None
        DamageService._validate_snapshot_id(snapshot_id)
        sdir = DamageService._snapshots_dir(project_key) / snapshot_id
        if not sdir.is_dir():
            return None
        layers = {
            LAYER_NAMES[layer]: (
                DamageService._read_json(sdir / f"{LAYER_NAMES[layer]}.geojson")
                or {"type": "FeatureCollection", "features": []}
            )
            for layer in ALL_LAYERS
        }
        return {
            "snapshot_id": snapshot_id,
            "metadata": DamageService._read_json(sdir / "metadata.json") or {},
            "layers": layers,
            "attachments": DamageService._read_json(sdir / "attachments.json") or {},
            "sync_state": DamageService._read_json(sdir / "sync_state.json") or {},
            'source_original': DamageService._read_json(sdir / 'source_original.json'),
        }

    # --- public: freshness ---------------------------------------------------
    @staticmethod
    def _attachment_by_id(attachments):
        return {str(item.get('id')): item for item in attachments or [] if isinstance(item, dict) and item.get('id') is not None}

    @staticmethod
    def _content_status(project_key, snapshot_id, meta, client, *, snapshot=None, baseline_hashes=None):
        key = f'{project_key}:{snapshot_id}'
        now = time.monotonic()
        cached = DamageService._content_cache.get(key)
        if cached and now - cached[0] < CONTENT_CHECK_INTERVAL_SECONDS:
            return deepcopy(cached[1])
        result = {'updated_counts': {}, 'attachment_changed_counts': {}, 'total_updated': 0,
                  'total_attachment_changed': 0, 'checked_content_at': None,
                  'content_check_complete': False, 'content_check_errors': {}}
        if not DamageService._content_slots.acquire(blocking=False):
            result['checking'] = True
            result['content_check_errors']['content'] = 'DAT content checks are queued; freshness is not yet verified'
            return result
        try:
            if snapshot is None:
                from backend_api.utils.artifact_retention import artifact_retention_lock
                with artifact_retention_lock(project_key):
                    snapshot = DamageService.read_snapshot(project_key, snapshot_id) or {}
                    baseline_hashes = DamageService._read_json(DamageService._snapshots_dir(project_key) / snapshot_id / 'content_fingerprints_bbox.json') or {}
            baseline_hashes = baseline_hashes or {}
            bbox = tuple(meta.get('bbox') or ()) or None
            where = meta.get('where') or '1=1'
            for layer in ALL_LAYERS:
                name = LAYER_NAMES[layer]
                try:
                    fc = client.query_features(layer, where=where, bbox=bbox, max_features=CONTENT_CHECK_MAX_FEATURES)
                    if fc.get('truncated') or (meta.get('truncated') or {}).get(name):
                        result['content_check_errors'][name] = 'DAT content comparison is bounded/truncated; sync a complete snapshot to verify all records'
                    old_fc = ((snapshot.get('layers') or {}).get(name) or {}).get('features') or []
                    old = baseline_hashes.get(name) or {
                        str(f['properties']['objectid']): DamageService._feature_digest(_normalize_feature(deepcopy(f), layer))
                        for f in old_fc if (f.get('properties') or {}).get('objectid') is not None
                    }
                    current = {
                        str(f['properties']['objectid']): DamageService._feature_digest(_normalize_feature(deepcopy(f), layer))
                        for f in fc.get('features', []) if (f.get('properties') or {}).get('objectid') is not None
                    }
                    result['updated_counts'][name] = sum(old[oid] != current[oid] for oid in old.keys() & current.keys())
                except Exception as exc:
                    logger.warning('DAT content check failed for %s/%s: %s', project_key, name, exc)
                    result['updated_counts'][name] = 0
                    result['content_check_errors'][name] = 'NOAA DAT content comparison unavailable'
            try:
                old_attachments = snapshot.get('attachments') or {}
                if meta.get('attachments_complete') is False:
                    result['content_check_errors']['attachment_baseline'] = 'Snapshot attachment metadata was incomplete; sync again to verify the baseline'
                # Photos were saved only for polygon-clipped points. Bbox-only
                # records (including holes) are not an attachment baseline.
                saved_points = ((snapshot.get('layers') or {}).get('points') or {}).get('features') or []
                point_ids = {int(f['properties']['objectid']) for f in saved_points if (f.get('properties') or {}).get('objectid') is not None}
                point_ids.update(int(oid) for oid in old_attachments)
                if len(point_ids) > ATTACHMENT_CHECK_MAX_IDS:
                    result['content_check_errors']['attachments'] = 'DAT attachment metadata comparison reached its bounded object limit'
                selected = sorted(point_ids)[:ATTACHMENT_CHECK_MAX_IDS]
                current_attachments = client.attachments(ATTACHMENT_LAYER, selected) if selected else {}
                for oid in selected:
                    old = DamageService._attachment_by_id(old_attachments.get(str(oid), []))
                    new = DamageService._attachment_by_id(current_attachments.get(oid, current_attachments.get(str(oid), [])))
                    if old != new:
                        result['attachment_changed_counts'][str(oid)] = len(old.keys() ^ new.keys()) + sum(old[aid] != new[aid] for aid in old.keys() & new.keys())
            except Exception as exc:
                logger.warning('DAT attachment metadata comparison failed for %s: %s', project_key, exc)
                result['content_check_errors']['attachments'] = 'NOAA DAT attachment metadata comparison unavailable'
            result['total_updated'] = sum(result['updated_counts'].values())
            result['total_attachment_changed'] = sum(result['attachment_changed_counts'].values())
            result['checked_content_at'] = _utcnow_iso()
            result['content_check_complete'] = not result['content_check_errors']
            bounded_cache_put(DamageService._content_cache, key, deepcopy(result), ttl_seconds=CONTENT_CHECK_INTERVAL_SECONDS)
            return result
        finally:
            DamageService._content_slots.release()

    @staticmethod
    def status(project_key: str, *, snapshot_id=None, client=None, use_cache=True):
        if snapshot_id is not None:
            DamageService._validate_snapshot_id(snapshot_id)
        comparison = snapshot_id or DamageService.get_active_snapshot_id(project_key)
        key = f'{project_key}:{comparison or "none"}'
        with DamageService._status_gate:
            cached = DamageService._status_cache.get(key)
            if use_cache and cached and time.monotonic() - cached[0] < STATUS_CACHE_TTL_SECONDS:
                return deepcopy(cached[1])
            if key in DamageService._status_inflight:
                return {**(deepcopy(cached[1]) if cached else {'has_snapshot': bool(comparison), 'has_new': False}),
                        'checking': True, 'available': False, 'comparison_snapshot_id': comparison}
            DamageService._status_inflight.add(key)
        try:
            return DamageService._status_fetch(project_key, snapshot_id=snapshot_id, client=client, use_cache=False)
        finally:
            with DamageService._status_gate:
                DamageService._status_inflight.discard(key)

    @staticmethod
    def _status_fetch(
        project_key: str, *, snapshot_id: Optional[str] = None,
        client: Optional[DATClient] = None, use_cache: bool = True
    ) -> Dict[str, Any]:
        """Has DAT changed since the requested (or project-active) snapshot?

        Reconciles scoped object-ID sets and caches per project+snapshot for
        STATUS_CACHE_TTL_SECONDS so concurrent clients share upstream calls.
        """
        get_project_dir(project_key)
        now = time.monotonic()
        if snapshot_id is not None:
            DamageService._validate_snapshot_id(snapshot_id)
        project_active_id = DamageService.get_active_snapshot_id(project_key)
        comparison_id = snapshot_id or project_active_id
        cache_key = f"{project_key}:{comparison_id or 'none'}"
        if use_cache:
            cached = DamageService._status_cache.get(cache_key)
            if cached and (now - cached[0]) < STATUS_CACHE_TTL_SECONDS:
                return cached[1]

        active_id = comparison_id
        if not active_id:
            result = {
                "has_snapshot": False,
                "has_new": False,
                "active_snapshot_id": project_active_id,
                "comparison_snapshot_id": comparison_id,
                "available": True,
            }
            bounded_cache_put(DamageService._status_cache, cache_key, result,
                              ttl_seconds=STATUS_CACHE_TTL_SECONDS, now=now)
            return result

        # Capture all local evidence together, then release retention locks
        # before contacting NOAA. A concurrent prune cannot change the baseline
        # halfway through comparison or broaden a missing metadata query.
        from backend_api.utils.artifact_retention import artifact_retention_lock
        with artifact_retention_lock(project_key):
            snapshot = DamageService.read_snapshot(project_key, active_id)
            sdir = DamageService._snapshots_dir(project_key) / active_id
            baseline = DamageService._read_json(sdir / 'object_ids_bbox.json')
            if baseline is None:
                baseline = DamageService._read_json(sdir / 'object_ids.json')
            baseline_hashes = DamageService._read_json(sdir / 'content_fingerprints_bbox.json') or {}
        if not snapshot:
            result = {
                "has_snapshot": False,
                "has_new": False,
                "active_snapshot_id": project_active_id,
                "comparison_snapshot_id": comparison_id,
                "available": True,
            }
            bounded_cache_put(DamageService._status_cache, cache_key, result,
                              ttl_seconds=STATUS_CACHE_TTL_SECONDS, now=now)
            return result
        meta = snapshot.get('metadata') or {}
        if not meta:
            return {'has_snapshot': True, 'has_new': False, 'available': False,
                    'active_snapshot_id': project_active_id, 'comparison_snapshot_id': comparison_id,
                    'check_errors': {'snapshot': 'Snapshot metadata is unavailable; freshness cannot be verified'}}
        bbox = tuple(meta.get("bbox") or ()) or None
        where = meta.get("where") or "1=1"
        watermark = meta.get("watermark") or {}

        client = client or DATClient()
        new_counts: Dict[str, int] = {}
        removed_counts: Dict[str, int] = {}
        check_errors: Dict[str, str] = {}
        for layer in ALL_LAYERS:
            name = LAYER_NAMES[layer]
            try:
                if baseline is not None:
                    # Object-id-set reconciliation: catches inserts AND deletes
                    # because edit_time/extractChanges aren't usable. Edits that
                    # keep the same objectid can't be detected (no reliable edit
                    # signal); periodic bounded content checks below detect them.
                    base = set(baseline.get(name) or [])
                    current = set(client.object_ids(layer, where=where, bbox=bbox))
                    new_counts[name] = len(current - base)
                    removed_counts[name] = len(base - current)
                else:
                    # Pre-reconciliation snapshot: fall back to the objectid
                    # watermark (inserts only).
                    wm = watermark.get(name)
                    new_counts[name] = (
                        client.count(layer, where=combine_where(where, f"{OBJECTID_FIELD} > {int(wm)}"), bbox=bbox)
                        if wm is not None
                        else client.count(layer, where=where, bbox=bbox)
                    )
                    removed_counts[name] = 0
            except Exception as e:
                logger.warning("DAT status reconcile failed for %s/%s: %s", project_key, name, e)
                new_counts[name] = 0
                removed_counts[name] = 0
                check_errors[name] = "NOAA DAT freshness check unavailable"

        total_new = sum(new_counts.values())
        total_removed = sum(removed_counts.values())
        content = DamageService._content_status(project_key, active_id, meta, client,
                                                 snapshot=snapshot, baseline_hashes=baseline_hashes)
        result = {
            "has_snapshot": True,
            "active_snapshot_id": project_active_id,
            "comparison_snapshot_id": comparison_id,
            "last_synced_at": meta.get("created_at"),
            "has_new": (total_new + total_removed + content.get('total_updated', 0) + content.get('total_attachment_changed', 0)) > 0,
            "new_counts": new_counts,
            "removed_counts": removed_counts,
            "total_new": total_new,
            "total_removed": total_removed,
            "available": not check_errors and content.get('content_check_complete', False),
            "check_errors": {**check_errors, **content.pop('content_check_errors', {})},
            **content,
        }
        bounded_cache_put(DamageService._status_cache, cache_key, result,
                          ttl_seconds=STATUS_CACHE_TTL_SECONDS, now=now)
        return result

    # --- startup reaper ------------------------------------------------------
    @staticmethod
    def reap_stale_snapshots(project_key: str, max_age_seconds: float = 3600) -> int:
        """Recover complete unindexed evidence and reap stale partial writes."""
        try:
            entries = list(DamageService._snapshots_dir(project_key).iterdir())
        except (OSError, FileNotFoundError):
            return 0
        from backend_api.utils.artifact_retention import artifact_retention_lock
        with artifact_retention_lock(project_key), file_lock(get_project_dir(project_key)):
            index = DamageService._load_index(project_key)
            known = {entry.get('snapshot_id') for entry in index.get('snapshots', [])}
            recovered = []
            for directory in entries:
                if not directory.is_dir() or not _SNAPSHOT_RE.fullmatch(directory.name) or directory.name in known:
                    continue
                metadata = DamageService._complete_snapshot_metadata(directory)
                if metadata is not None:
                    recovered.append(DamageService._index_entry(directory.name, metadata))
            if recovered:
                index['snapshots'].extend(recovered)
                index['snapshots'].sort(key=lambda entry: entry.get('snapshot_id') or '')
                DamageService._save_index(project_key, index)
                logger.warning('Recovered %d completed DAT snapshots after interrupted index publication for %s', len(recovered), project_key)
        now = time.time()
        removed = 0
        for p in entries:
            if p.is_dir() and p.name.endswith(".tmp"):
                try:
                    age = now - p.stat().st_mtime
                except OSError:
                    age = max_age_seconds + 1
                if age >= max_age_seconds:
                    shutil.rmtree(p, ignore_errors=True)
                    removed += 1
        return removed
