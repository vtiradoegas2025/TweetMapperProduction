"""
Post-event radar lookup service (WCT-analog).

Fetches archived NEXRAD Level II for a project's domain + event window, renders
an animated loop of the dual-pol tornado fields (reflectivity, velocity, CC,
ZDR) to transparent EPSG:3857 PNG frames, and stores them as an immutable,
provenance-stamped loop snapshot under ``data/projects/{key}/radar/``.

Mirrors the DAT service idioms (``atomic_json_write`` + ``file_lock``, index
self-heal, FIFO prune, startup reaper) and the same server-authoritative domain
+ host-allow-list + event-window-from-CollectionConfig posture. The heavy radar
stack (pyart/matplotlib) is imported lazily inside the render job only.

Loop snapshot layout::

    data/projects/{key}/radar/
      loops/
        rad_{ts}_{hex}/
          manifest.json
          frames/{idx:03d}_{field}.png   # transparent, 3857-aligned
          legends/{field}.png
      index.json   # {"loops": [...], "active_loop_id": ...}
"""
from __future__ import annotations

import logging
from backend_api.utils.artifact_retention import retention_guard
import os
import math
import re
import secrets
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend_api.services.tweet_storage import atomic_json_write, file_lock
from backend_api.utils.domain_bounds import resolve_project_domain_bounds
from backend_api.utils.project_config import get_project_dir
from backend_api.utils.bounded_cache import bounded_cache_put
from backend_services.nexrad import (
    NEXRADArchiveClient,
    candidate_icaos,
    is_known_site,
    nearest_sites,
    normalize_fields,
)
from backend_services.nexrad.fields import DEFAULT_TILT

logger = logging.getLogger(__name__)

# Bounds (env-tunable). A 6 h window at ~5 min cadence ~= 72 volumes; the frame
# cap is above that normal case so selected event windows render every available
# volume by default, while still bounding pathological windows.
MAX_RADAR_FRAMES = int(os.getenv("MAX_RADAR_FRAMES", "120") or 120)
MAX_RADAR_WINDOW_HOURS = float(os.getenv("MAX_RADAR_WINDOW_HOURS", "6") or 6)
# Level II scans arrive roughly every 4-6 minutes. A point-in-time event window
# (start == end) almost never matches a scan timestamp exactly, so expand very
# short windows before probing the archive.
MIN_RADAR_WINDOW_MINUTES = float(os.getenv("MIN_RADAR_WINDOW_MINUTES", "30") or 30)
MAX_RADAR_LOOPS_PER_PROJECT = int(os.getenv("MAX_RADAR_LOOPS_PER_PROJECT", "12") or 12)
# How many nearest WSR-88D sites a render request may legitimately target.
CANDIDATE_LIMIT = int(os.getenv("RADAR_CANDIDATE_LIMIT", "5") or 5)
# Radar rendering is CPU/memory-heavy, so cap concurrent renders globally.
MAX_CONCURRENT_RADAR_JOBS = int(os.getenv("MAX_CONCURRENT_RADAR_JOBS", "1") or 1)
# Radar context padding around the domain bbox (fraction of span per side).
RADAR_PAD_FRAC = float(os.getenv("RADAR_PAD_FRAC", "0.2") or 0.2)
# Cache candidate-site availability so repeated map loads don't re-probe S3.
SITES_CACHE_TTL_SECONDS = 300

# rad_{YYYYMMDDTHHMMSS}_{6hex}
_LOOP_RE = re.compile(r"rad_\d{8}T\d{6}_[a-f0-9]{6}")
_ASSET_RE = re.compile(r"(frames|legends)/[A-Za-z0-9_.\-]+\.png")


class RadarRenderError(RuntimeError):
    """Raised when a radar render cannot proceed (no domain, no archive, etc.)."""


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso(value: Any) -> Optional[datetime]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


class RadarService:
    """Render + snapshot archived NEXRAD radar loops for a project."""

    # Per (project, window) candidate-site availability cache: key -> (ts, result).
    _sites_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}

    # ------------------------------------------------------------------ paths
    @staticmethod
    def _radar_dir(project_key: str, *, ensure: bool = False) -> Path:
        d = get_project_dir(project_key) / "radar"
        if ensure:
            d.mkdir(parents=True, exist_ok=True)
        return d

    @staticmethod
    def _loops_dir(project_key: str, *, ensure: bool = False) -> Path:
        d = RadarService._radar_dir(project_key, ensure=ensure) / "loops"
        if ensure:
            d.mkdir(parents=True, exist_ok=True)
        return d

    @staticmethod
    def _index_path(project_key: str, *, ensure: bool = False) -> Path:
        return RadarService._radar_dir(project_key, ensure=ensure) / "index.json"

    @staticmethod
    def _validate_loop_id(loop_id: str) -> str:
        if not loop_id or not _LOOP_RE.fullmatch(loop_id):
            raise ValueError(f"Invalid loop_id: {loop_id!r}")
        return loop_id

    @staticmethod
    def _new_loop_id() -> str:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        return f"rad_{ts}_{secrets.token_hex(3)}"

    @staticmethod
    def _read_json(path: Path) -> Optional[Dict[str, Any]]:
        try:
            import json

            with open(path) as f:
                return json.load(f)
        except (FileNotFoundError, ValueError, IOError):
            return None

    # ------------------------------------------------------------------ index
    @staticmethod
    def _index_entry(loop_id: str, meta: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "loop_id": loop_id,
            "created_at": meta.get("created_at"),
            "site": meta.get("site"),
            "frame_count": meta.get("frame_count", 0),
            "fields": meta.get("fields", []),
            "window": meta.get("window"),
            "quality": meta.get("quality", "preview"),
            "render_px": meta.get("render_px", 1000),
            'created_by': meta.get('created_by'),
            **{key: meta[key] for key in ('frames_available', 'frames_attempted', 'frames_failed', 'incomplete', 'frame_limit') if key in meta},
        }

    @staticmethod
    def _has_disk_loops(project_key: str) -> bool:
        try:
            return any(
                p.is_dir() and _LOOP_RE.fullmatch(p.name)
                for p in RadarService._loops_dir(project_key).iterdir()
            )
        except (OSError, FileNotFoundError):
            return False

    @staticmethod
    def _complete_loop_manifest(directory: Path) -> Optional[Dict[str, Any]]:
        """Validate a renamed loop and all referenced assets before recovery."""
        path = directory / 'manifest.json'
        if directory.is_symlink() or path.is_symlink():
            return None
        manifest = RadarService._read_json(path)
        if not isinstance(manifest, dict) or manifest.get('loop_id') != directory.name:
            return None
        frames, field_meta = manifest.get('frames'), manifest.get('field_meta') or {}
        if not isinstance(frames, list) or not frames or not isinstance(field_meta, dict):
            return None
        assets = []
        for frame in frames:
            pngs = frame.get('pngs') if isinstance(frame, dict) else None
            if not isinstance(pngs, dict) or not pngs:
                return None
            assets.extend(pngs.values())
        for value in field_meta.values():
            if not isinstance(value, dict) or not value.get('legend'):
                return None
            assets.append(value['legend'])
        for asset in assets:
            if not isinstance(asset, str) or not _ASSET_RE.fullmatch(asset):
                return None
            target = directory / asset
            if target.is_symlink() or target.parent.is_symlink() or not target.is_file():
                return None
        return manifest

    @staticmethod
    def _rebuild_index(project_key: str) -> Dict[str, Any]:
        ldir = RadarService._loops_dir(project_key)
        try:
            dirs = [p for p in ldir.iterdir() if p.is_dir() and _LOOP_RE.fullmatch(p.name)]
        except (OSError, FileNotFoundError):
            dirs = []
        loops = []
        for directory in sorted(dirs, key=lambda x: x.name):
            manifest = RadarService._complete_loop_manifest(directory)
            if manifest is not None:
                loops.append(RadarService._index_entry(directory.name, manifest))
        default = RadarService._read_json(RadarService._radar_dir(project_key) / 'active_loop.json') or {}
        active = default.get('loop_id')
        return {"loops": loops, "active_loop_id": active if any(l['loop_id'] == active for l in loops) else None}

    @staticmethod
    def _load_index(project_key: str) -> Dict[str, Any]:
        path = RadarService._index_path(project_key)
        if path.exists():
            try:
                import json

                with open(path) as f:
                    idx = json.load(f)
                if isinstance(idx, dict) and isinstance(idx.get("loops"), list):
                    if not idx["loops"] and RadarService._has_disk_loops(project_key):
                        logger.warning("radar index for %s empty but loops exist; rebuilding", project_key)
                        return RadarService._rebuild_index(project_key)
                    return idx
            except (ValueError, IOError) as e:
                logger.warning("radar index for %s corrupt (%s); rebuilding", project_key, e)
        return RadarService._rebuild_index(project_key)

    @staticmethod
    def _save_index(project_key: str, index: Dict[str, Any]) -> None:
        atomic_json_write(RadarService._index_path(project_key, ensure=True), index)

    @staticmethod
    def _delete_loop_dir(project_key: str, loop_id: str) -> None:
        try:
            RadarService._validate_loop_id(loop_id)
        except ValueError:
            return
        d = RadarService._loops_dir(project_key) / loop_id
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)

    @staticmethod
    def _prune_loops(project_key: str, index: Dict[str, Any], protected=None) -> List[str]:
        """FIFO-prune oldest loops beyond the cap, never the active one."""
        if len(index.get("loops", [])) <= MAX_RADAR_LOOPS_PER_PROJECT:
            return []
        active = index.get("active_loop_id")
        protected = protected or set()
        removable = [l for l in index["loops"] if l.get("loop_id") != active and l.get('loop_id') not in protected]
        victims = []
        while len(index["loops"]) > MAX_RADAR_LOOPS_PER_PROJECT and removable:
            victim = removable.pop(0).get("loop_id")
            index["loops"] = [l for l in index["loops"] if l.get("loop_id") != victim]
            victims.append(victim)
            logger.info("Pruned radar loop %s for %s (cap %d)", victim, project_key, MAX_RADAR_LOOPS_PER_PROJECT)
        return victims

    @staticmethod
    @retention_guard
    def _register_loop(project_key: str, loop_id: str, meta: Dict[str, Any], *, set_active: bool) -> None:
        project_dir = get_project_dir(project_key)
        from backend_api.utils.artifact_retention import protected_artifact_ids
        protected = protected_artifact_ids(project_key, 'radar_loop',
            [loop.get('loop_id') for loop in RadarService.list_loops(project_key)])
        with file_lock(project_dir):
            index = RadarService._load_index(project_key)
            index["loops"] = [l for l in index.get("loops", []) if l.get("loop_id") != loop_id]
            index["loops"].append(RadarService._index_entry(loop_id, meta))
            if not set_active and index.get('active_loop_id') == loop_id:
                index['active_loop_id'] = None
            if set_active:
                index["active_loop_id"] = loop_id
                atomic_json_write(RadarService._radar_dir(project_key, ensure=True) / 'active_loop.json', {'loop_id': loop_id})
            victims = RadarService._prune_loops(project_key, index, protected=protected)
            RadarService._save_index(project_key, index)
            for victim in victims:
                RadarService._delete_loop_dir(project_key, victim)

    # ------------------------------------------------- event window resolution
    @staticmethod
    def _resolve_window(
        project_key: str, start: Any, end: Any, *, _metadata: Optional[Dict[str, Any]] = None
    ) -> Tuple[Optional[datetime], Optional[datetime], str]:
        """Resolve a historical event window, rejecting malformed bounds.

        Missing Archive ends follow the collector's start + archive_window_days
        rule, capped at now. Explicit bounds win; they are never swapped or
        replaced when invalid. The returned window includes the existing radar
        minimum scan span and maximum render span.
        """
        s = _parse_iso(start)
        e = _parse_iso(end)
        if start not in (None, '') and s is None:
            raise RadarRenderError('Invalid radar start date; use ISO-8601')
        if end not in (None, '') and e is None:
            raise RadarRenderError('Invalid radar end date; use ISO-8601')
        source = "client" if (s and e) else "none"
        if s is None or e is None:
            try:
                from backend_api.services.domain_service import DomainService

                cc = (DomainService.get_domain(project_key) or {}).get("collection_config") or {}
            except Exception as ex:
                raise RadarRenderError('The project event window could not be read; save valid dates before radar.') from ex
            if not isinstance(cc, dict):
                raise RadarRenderError('The project event window is invalid')
            if s is None:
                s = _parse_iso(cc.get("start_time"))
                if cc.get('start_time') not in (None, '') and s is None:
                    raise RadarRenderError('The project event start date is invalid')
            if e is None:
                e = _parse_iso(cc.get("end_time"))
                if cc.get('end_time') not in (None, '') and e is None:
                    raise RadarRenderError('The project event end date is invalid')
                if e is None and s is not None and str(cc.get('mode') or 'archive').strip().lower() == 'archive':
                    anchor = _parse_iso(cc.get('start_time')) if cc.get('start_time') not in (None, '') else s
                    if anchor is None:
                        raise RadarRenderError('The project event start date is invalid')
                    days = cc.get('archive_window_days', 30)
                    try:
                        if isinstance(days, bool) or int(days) != float(days) or int(days) < 1:
                            raise ValueError()
                        e = min(anchor + timedelta(days=int(days)), datetime.now(timezone.utc))
                    except (TypeError, ValueError, OverflowError):
                        raise RadarRenderError('archive_window_days must be a positive integer') from None
            if s and e:
                source = "collection_config"
        if not (s and e):
            raise RadarRenderError('No complete event window for radar. Set a historical start/end, or an Archive start and archive_window_days.')
        if s and e:
            if e < s:
                raise RadarRenderError('Radar start must be before or equal to end')
            requested_start, requested_end = s, e
            min_span = timedelta(minutes=max(0.0, MIN_RADAR_WINDOW_MINUTES))
            if min_span.total_seconds() > 0 and e - s < min_span:
                center = s + ((e - s) / 2)
                half = min_span / 2
                s, e = center - half, center + half
            max_span = timedelta(hours=MAX_RADAR_WINDOW_HOURS)
            if e - s > max_span:
                logger.info("radar window for %s clamped to %sh", project_key, MAX_RADAR_WINDOW_HOURS)
                e = s + max_span
            if _metadata is not None:
                _metadata.update(
                    requested_start=requested_start.isoformat().replace('+00:00', 'Z'),
                    requested_end=requested_end.isoformat().replace('+00:00', 'Z'),
                    truncated=e - s < max(requested_end - requested_start, timedelta(0)),
                    expanded=s < requested_start or e > requested_end,
                )
        return s, e, source

    # ----------------------------------------------------- candidate sites
    @staticmethod
    def candidate_sites(project_key: str, *, start: Any = None, end: Any = None) -> Dict[str, Any]:
        """Nearest WSR-88D sites to the domain, each annotated with whether it
        actually has ``_V06`` volumes in the event window (so the UI only offers
        sites that can produce a dual-pol loop). The default is the nearest site
        WITH data."""
        bounds = resolve_project_domain_bounds(project_key, require_executed=True)
        if not bounds:
            raise RadarRenderError("This project has no executed domain. Execute a domain before radar.")
        window_details = {}
        s, e, source = RadarService._resolve_window(project_key, start, end, _metadata=window_details)
        bounds_key = tuple(bounds[key] for key in ("west", "south", "east", "north"))
        details_key = (source, tuple(sorted(window_details.items())))
        cache_key = f"{project_key}|{bounds_key}|{s.isoformat() if s else ''}|{e.isoformat() if e else ''}|{details_key}"
        cached = RadarService._sites_cache.get(cache_key)
        if cached and (time.monotonic() - cached[0]) < SITES_CACHE_TTL_SECONDS:
            return cached[1]
        ranked = nearest_sites(bounds, limit=CANDIDATE_LIMIT)
        client = NEXRADArchiveClient()
        default_site: Optional[str] = None
        for cand in ranked:
            n = -1
            if s and e:
                try:
                    n = client.count_volumes(cand["icao"], s, e)
                except Exception as ex:
                    logger.warning("radar availability probe failed for %s: %s", cand["icao"], ex)
                    n = -1
            cand["available_volumes"] = n
            cand["has_data"] = (n > 0) if n >= 0 else None
            if default_site is None and n > 0:
                default_site = cand["icao"]
        result = {
            "candidates": ranked,
            "default_site": default_site,
            "window": {
                "start": s.isoformat().replace("+00:00", "Z") if s else None,
                "end": e.isoformat().replace("+00:00", "Z") if e else None,
                "source": source,
                **window_details,
            },
        }
        bounded_cache_put(RadarService._sites_cache, cache_key, result, ttl_seconds=SITES_CACHE_TTL_SECONDS)
        return result

    @staticmethod
    def _subsample(items: List[Any], max_n: int) -> List[Any]:
        """Evenly subsample to <= max_n, keeping first and last."""
        n = len(items)
        if n <= max_n:
            return items
        if max_n <= 1:
            return items[:1]
        idx = sorted({round(i * (n - 1) / (max_n - 1)) for i in range(max_n)})
        return [items[i] for i in idx]

    @staticmethod
    def _select_site_volumes(
        *,
        site: Optional[str],
        candidates: List[str],
        client: NEXRADArchiveClient,
        start: datetime,
        end: datetime,
    ) -> Tuple[str, List[Tuple[str, datetime]]]:
        """Return the requested site's volumes, or auto-pick the nearest
        candidate with archive data. Kept separate from render_loop so the site
        fallback policy is testable without loading the heavy radar renderer."""
        if site:
            volumes = client.list_volumes(site, start, end)
            if not volumes:
                raise RadarRenderError(
                    f"No NEXRAD Level II archive for {site} in this window. Try a different site."
                )
            return site, volumes

        tried: List[str] = []
        for candidate_site in candidates:
            tried.append(candidate_site)
            try:
                volumes = client.list_volumes(candidate_site, start, end)
            except Exception as ex:
                logger.warning("radar archive probe failed for %s: %s", candidate_site, ex)
                continue
            if volumes:
                return candidate_site, volumes
        raise RadarRenderError(
            "No NEXRAD Level II archive for nearby radar sites "
            f"({', '.join(tried)}) in this window."
        )

    # ------------------------------------------------------------- render job
    @staticmethod
    def render_loop(
        project_key: str,
        *,
        site: Optional[str] = None,
        start: Any = None,
        end: Any = None,
        fields: Any = None,
        tilt: float = DEFAULT_TILT,
        max_frames: int = MAX_RADAR_FRAMES,
        quality: str = "preview",
        set_active: bool = False,
        cancel_check: Optional[Callable[[], bool]] = None,
        progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        client: Optional[NEXRADArchiveClient] = None,
        created_by: Optional[Dict[str, Any]] = None,
        render_request: Optional[Dict[str, Any]] = None,
        request_fingerprint: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Fetch + render an archived radar loop for the project's domain/window
        into one immutable snapshot. Returns a summary (loop_id, counts)."""
        get_project_dir(project_key)  # path-safety
        bounds = resolve_project_domain_bounds(project_key, require_executed=True)
        if not bounds:
            raise RadarRenderError("This project has no executed domain. Execute a domain before radar.")
        bbox = (bounds["west"], bounds["south"], bounds["east"], bounds["north"])

        window_details = {}
        s, e, window_source = RadarService._resolve_window(project_key, start, end, _metadata=window_details)
        if not (s and e):
            raise RadarRenderError(
                "No event window for radar. Set the project's collection start/end, "
                "or pass start/end."
            )

        # Site is server-validated: known WSR-88D AND in the domain's candidate set.
        candidates = candidate_icaos(bounds, limit=CANDIDATE_LIMIT)
        if site:
            site = str(site).upper()
            if not is_known_site(site) or site not in candidates:
                raise RadarRenderError(f"Radar site {site} is not a candidate for this domain.")

        fields = normalize_fields(fields)
        if quality not in ('preview', 'analysis', 'maximum'):
            raise RadarRenderError('quality must be preview, analysis or maximum')
        try:
            if isinstance(max_frames, bool) or int(max_frames) != float(max_frames) or int(max_frames) < 1:
                raise ValueError()
            requested_frames = int(max_frames)
        except (TypeError, ValueError, OverflowError):
            raise RadarRenderError('max_frames must be a positive integer') from None
        # Display uses bounded viewport tiles even for large PNGs. All native
        # qualities therefore share the normal event-window/frame bound.
        quality_cap = None
        max_frames = min(requested_frames, MAX_RADAR_FRAMES)
        try:
            if isinstance(tilt, bool):
                raise ValueError()
            tilt = float(tilt)
        except (TypeError, ValueError):
            raise RadarRenderError('tilt must be a finite number between 0 and 20 degrees')
        if not math.isfinite(tilt) or not 0 <= tilt <= 20:
            raise RadarRenderError('tilt must be a finite number between 0 and 20 degrees')

        client = client or NEXRADArchiveClient()
        site, volumes = RadarService._select_site_volumes(
            site=site,
            candidates=candidates,
            client=client,
            start=s,
            end=e,
        )
        frames_available = len(volumes)
        truncated = frames_available > max_frames
        volumes = RadarService._subsample(volumes, max_frames)
        frames_attempted = len(volumes)

        # Lazy heavy import — only here, inside the job.
        from backend_services.nexrad import render as R

        loop_id = RadarService._new_loop_id()
        ldir = RadarService._loops_dir(project_key, ensure=True)
        tmp = ldir / f"{loop_id}.tmp"
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
        (tmp / "frames").mkdir(parents=True)
        (tmp / "legends").mkdir(parents=True)

        frames: List[Dict[str, Any]] = []
        field_meta: Dict[str, Any] = {}
        bounds_ll: Optional[List[List[float]]] = None
        source_keys: List[str] = []
        rendering = None
        render_bbox = None
        try:
            for i, (key, t) in enumerate(volumes):
                if cancel_check and cancel_check():
                    raise RadarRenderError("Radar render cancelled")
                if progress:
                    progress({"current": i, "total": len(volumes), "message": f"Rendering frame {i + 1}/{len(volumes)}"})
                try:
                    vol = client.fetch_volume(site, key)
                    radar = R.decode_volume(vol.data)
                except Exception as ex:
                    logger.warning("radar frame %s decode failed (%s); skipping", key, ex)
                    continue
                if rendering is None:
                    rendering = R.station_rendering(radar, bbox, pad_frac=RADAR_PAD_FRAC, quality=quality)
                    render_bbox = tuple(rendering['render_bbox'])
                if quality != 'preview':
                    native_maximum, native_edge = R.native_range_edge(radar)
                    if native_edge is not None and native_edge > rendering['coverage_radius_m']:
                        raise RadarRenderError('A source volume exceeds the fixed station coverage envelope; no clipped loop was published')
                    if native_maximum is not None:
                        rendering['native_max_range_m'] = max(native_maximum, rendering.get('native_max_range_m') or 0)
                pngs: Dict[str, str] = {}
                processing: Dict[str, Any] = {}
                for fk in fields:
                    if cancel_check and cancel_check():
                        raise RadarRenderError("Radar render cancelled")
                    rel = f"frames/{i:03d}_{fk}.png"
                    meta = R.render_field(radar, fk, bbox, str(tmp / rel), tilt=tilt, pad_frac=RADAR_PAD_FRAC,
                                          quality=quality, render_bbox=render_bbox)
                    if not meta:
                        continue
                    pngs[fk] = rel
                    processing[fk] = meta['processing']
                    if bounds_ll is None:
                        bounds_ll = meta["bounds"]
                    elif not all(math.isclose(value, expected, rel_tol=0, abs_tol=1e-8)
                                 for actual, declared in zip(meta['bounds'], bounds_ll)
                                 for value, expected in zip(actual, declared)):
                        raise RadarRenderError('Radar fields returned inconsistent geographic rendering bounds')
                    if fk not in field_meta:
                        field_meta[fk] = {
                            "label": meta["label"],
                            "units": meta["units"],
                            "vmin": meta["vmin"],
                            "vmax": meta["vmax"],
                            "color_levels": meta['color_levels'],
                            "legend": f"legends/{fk}.png",
                        }
                if pngs:
                    frames.append({"index": len(frames), "time_utc": t.isoformat().replace("+00:00", "Z"), "pngs": pngs, 'processing_by_field': processing})
                    source_keys.append(key)
                del radar
                if quality != 'preview':
                    import gc
                    gc.collect()

            if not frames:
                raise RadarRenderError("Radar render produced no frames (no usable fields in the volumes).")

            if cancel_check and cancel_check():
                raise RadarRenderError("Radar render cancelled")

            # Legends share exactly the fixed stepped physical scale of frames.
            for fk, fm in field_meta.items():
                if cancel_check and cancel_check():
                    raise RadarRenderError("Radar render cancelled")
                R.render_legend(fk, str(tmp / f"legends/{fk}.png"), vmin=fm["vmin"], vmax=fm["vmax"], quality=quality)

            if cancel_check and cancel_check():
                raise RadarRenderError("Radar render cancelled")

            created_at = _utcnow_iso()
            manifest = {
                "loop_id": loop_id,
                "created_at": created_at,
                "project_key": project_key,
                'created_by': dict(created_by) if created_by else {'id': 'service:system', 'name': 'System'},
                "site": site,
                "site_info": next((c for c in nearest_sites(bounds, limit=CANDIDATE_LIMIT) if c["icao"] == site), None),
                "tilt": tilt,
                "quality": quality,
                "render_px": R.QUALITY_PIXELS[quality],
                "bbox": list(bbox),
                'domain_bbox': list(bbox),
                'render_bbox': list(render_bbox),
                'rendering': rendering,
                "bounds": bounds_ll,
                "pad_frac": RADAR_PAD_FRAC,
                "window": {
                    "start": s.isoformat().replace("+00:00", "Z"),
                    "end": e.isoformat().replace("+00:00", "Z"),
                    "source": window_source,
                    **window_details,
                },
                "fields": [f for f in fields if f in field_meta],
                "field_meta": field_meta,
                "frames": frames,
                "frame_count": len(frames),
                'frames_available': frames_available,
                'frames_attempted': frames_attempted,
                'frames_failed': frames_attempted - len(frames),
                'incomplete': frames_attempted != len(frames),
                'frame_limit': {'requested': requested_frames, 'effective': max_frames, 'quality_cap': quality_cap},
                "truncated": truncated,
                "source": {
                    "bucket": client.base_url,
                    "product": "NEXRAD Level II",
                    "keys": source_keys,
                },
            }
            if render_request is not None:
                from copy import deepcopy
                from backend_api.services.radar_render_cache import RENDER_VERSION
                manifest.update(render_request=deepcopy(render_request), request_fingerprint=request_fingerprint,
                                render_version=RENDER_VERSION)
            atomic_json_write(tmp / "manifest.json", manifest)
            if cancel_check and cancel_check():
                raise RadarRenderError('Radar render cancelled')
            final = ldir / loop_id
            os.replace(tmp, final)  # atomic dir swap
        finally:
            if tmp.exists():
                shutil.rmtree(tmp, ignore_errors=True)

        RadarService._register_loop(project_key, loop_id, manifest, set_active=set_active)
        logger.info(
            "Radar loop %s for %s: site=%s frames=%d fields=%s%s",
            loop_id, project_key, site, len(frames), manifest["fields"],
            " (truncated)" if truncated else "",
        )
        return {
            "loop_id": loop_id,
            "created_at": created_at,
            "site": site,
            "frame_count": len(frames),
            'frames_available': frames_available,
            'frames_attempted': frames_attempted,
            'frames_failed': frames_attempted - len(frames),
            'incomplete': frames_attempted != len(frames),
            'frame_limit': manifest['frame_limit'],
            "fields": manifest["fields"],
            "truncated": truncated,
            "window": manifest["window"],
            "set_active": set_active,
            "quality": quality,
            "render_px": manifest['render_px'],
        }

    # --------------------------------------------------------------- read API
    @staticmethod
    def list_loops(project_key: str) -> List[Dict[str, Any]]:
        get_project_dir(project_key)
        return RadarService._load_index(project_key).get("loops", [])

    @staticmethod
    def get_active_loop_id(project_key: str) -> Optional[str]:
        get_project_dir(project_key)
        return RadarService._load_index(project_key).get("active_loop_id")

    @staticmethod
    @retention_guard
    def set_active_loop(project_key: str, loop_id: str) -> bool:
        RadarService._validate_loop_id(loop_id)
        project_dir = get_project_dir(project_key)
        with file_lock(project_dir):
            index = RadarService._load_index(project_key)
            if not any(l.get("loop_id") == loop_id for l in index.get("loops", [])):
                return False
            index["active_loop_id"] = loop_id
            atomic_json_write(RadarService._radar_dir(project_key, ensure=True) / 'active_loop.json', {'loop_id': loop_id})
            RadarService._save_index(project_key, index)
        return True

    @staticmethod
    @retention_guard(read_kind='radar_loop',artifact_arg='loop_id',result_key='loop_id')
    def read_loop(project_key: str, loop_id: Optional[str] = None, *, include_display: bool = False) -> Optional[Dict[str, Any]]:
        """Return a loop's manifest (active by default). PNG bytes are served
        separately via the asset route."""
        get_project_dir(project_key)
        if loop_id is None:
            loop_id = RadarService.get_active_loop_id(project_key)
        if not loop_id:
            return None
        RadarService._validate_loop_id(loop_id)
        manifest = RadarService._read_json(RadarService._loops_dir(project_key) / loop_id / "manifest.json")
        if manifest and include_display:
            from backend_api.services.radar_display_tiles import descriptor
            manifest['display_tiles'] = descriptor(project_key, manifest)
        return manifest

    @staticmethod
    @retention_guard(read_kind='radar_loop',artifact_arg='loop_id')
    def asset_path(project_key: str, loop_id: str, asset: str) -> Optional[Path]:
        """Resolve a frame/legend PNG path under a loop, rejecting traversal.
        ``asset`` must match ``(frames|legends)/<name>.png``."""
        RadarService._validate_loop_id(loop_id)
        if not _ASSET_RE.fullmatch(asset):
            raise ValueError(f"Invalid radar asset: {asset!r}")
        base = RadarService._loops_dir(project_key) / loop_id
        target = (base / asset).resolve()
        if not str(target).startswith(str(base.resolve()) + os.sep):
            raise ValueError("Radar asset escapes the loop directory")
        return target if target.is_file() else None

    # ----------------------------------------------------------- startup reaper
    @staticmethod
    def reap_stale_loops(project_key: str, max_age_seconds: float = 3600) -> int:
        """Recover completed unindexed loops and remove stale partial writes."""
        try:
            entries = list(RadarService._loops_dir(project_key).iterdir())
        except (OSError, FileNotFoundError):
            return 0
        from backend_api.utils.artifact_retention import artifact_retention_lock
        with artifact_retention_lock(project_key), file_lock(get_project_dir(project_key)):
            index = RadarService._load_index(project_key)
            known = {entry.get('loop_id') for entry in index.get('loops', [])}
            recovered = []
            for directory in entries:
                if not directory.is_dir() or not _LOOP_RE.fullmatch(directory.name) or directory.name in known:
                    continue
                manifest = RadarService._complete_loop_manifest(directory)
                if manifest is not None:
                    recovered.append(RadarService._index_entry(directory.name, manifest))
            if recovered:
                index['loops'].extend(recovered)
                index['loops'].sort(key=lambda entry: entry.get('loop_id') or '')
                RadarService._save_index(project_key, index)
                logger.warning('Recovered %d completed radar loops after interrupted index publication for %s', len(recovered), project_key)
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
