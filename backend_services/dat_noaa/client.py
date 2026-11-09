"""
NOAA Damage Assessment Toolkit (DAT) client.

Read-only HTTP client for the public NWS/NOAA DAT ArcGIS REST FeatureServer.
Mirrors the session + retry/backoff conventions of the twitterapi.io client
(backend_services/twitter_api_io_v2/client.py).

The service is open (no API key) and serves three layers as native GeoJSON in
EPSG:4326:

    0  Damage Points    (esriGeometryPoint)
    1  Damage Lines     (esriGeometryPolyline)
    2  Damage Polygons  (esriGeometryPolygon)

Security: outbound requests are restricted to the DAT host via an allow-list.
The base URL is server-derived (a module constant or the DAT_FEATURESERVER_URL
env var); it is never built from request input. This mirrors the archive
path-traversal guard elsewhere in the project.

For change detection, the service advertises ChangeTracking but exposes no
usable changeTrackingInfo, and edit_time is unreliable. So freshness is built on
``objectid`` (monotonic with insert -> cheap "has new" watermark via
``max_object_id`` / ``object_ids`` set reconciliation) and the event window is
scoped on ``stormdate`` -- the only date field common to all three layers
(points additionally have ``surveydate``, but lines/polygons do not, and
surveydate trails the storm so it would miss late surveys).
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple, Union
from urllib.parse import urlparse

import requests

logger = logging.getLogger(__name__)

# --- Service constants (server-derived; never client-supplied) ---------------
DEFAULT_FEATURESERVER_URL = (
    "https://services.dat.noaa.gov/arcgis/rest/services/"
    "nws_damageassessmenttoolkit/DamageViewer/FeatureServer"
)
# Only these hosts may ever be contacted (SSRF / path-traversal guard).
ALLOWED_HOSTS = frozenset({"services.dat.noaa.gov"})

# Layer ids and human names.
LAYER_POINTS = 0
LAYER_LINES = 1
LAYER_POLYGONS = 2
LAYER_NAMES: Dict[int, str] = {
    LAYER_POINTS: "points",
    LAYER_LINES: "lines",
    LAYER_POLYGONS: "polygons",
}
ALL_LAYERS: Tuple[int, int, int] = (LAYER_POINTS, LAYER_LINES, LAYER_POLYGONS)

# ArcGIS FeatureServer maxRecordCount; pagination steps in this size.
PAGE_SIZE = 2000
# Bound even a broken source that keeps reporting more empty spatial pages.
MAX_QUERY_PAGES = 1000

# Object-id field, constant across the three DAT layers.
OBJECTID_FIELD = "objectid"

# Event-window date field. Only ``stormdate`` (and the unreliable ``edit_time``)
# exists on all three layers: points additionally have ``surveydate``, lines have
# ``starttime``/``endtime``, polygons have neither. So window uniformly on
# ``stormdate`` (the storm/event date), which also catches surveys filed late.
DEFAULT_DATE_FIELD = "stormdate"

# Spatial reference of the DAT service and our domains.
WGS84 = 4326

# (xmin, ymin, xmax, ymax) in EPSG:4326.
BBox = Tuple[float, float, float, float]


def _coerce_datetime(value: Union[datetime, str, int, float, None]) -> Optional[datetime]:
    """Coerce a datetime / ISO-8601 string / epoch(seconds|millis) to an
    aware UTC datetime, or None when missing/unparseable."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, bool):  # guard: bool is an int subclass
        return None
    if isinstance(value, (int, float)):
        # Heuristic: >1e12 looks like epoch millis (DAT dates), else seconds.
        secs = value / 1000.0 if abs(value) > 1e12 else float(value)
        try:
            return datetime.fromtimestamp(secs, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return None


def arcgis_timestamp(value: Union[datetime, str, int, float, None]) -> Optional[str]:
    """Format a value as an ArcGIS ``timestamp 'YYYY-MM-DD HH:MM:SS'`` literal
    body (UTC), or None. Standardized-query WHERE clauses want this literal even
    though DAT stores dates as epoch-millis."""
    dt = _coerce_datetime(value)
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def window_clause(
    date_field: str,
    start: Union[datetime, str, int, float, None],
    end: Union[datetime, str, int, float, None],
) -> Optional[str]:
    """Build a ``<field> BETWEEN timestamp '...' AND timestamp '...'`` event-window
    WHERE clause (or a one-sided ``>=`` / ``<=``), or None when no bound is given.

    Scope on ``stormdate`` -- the only date field common to all three layers
    (points also have ``surveydate``; lines/polygons do not). ``edit_time`` is
    unreliable.
    """
    lo = arcgis_timestamp(start)
    hi = arcgis_timestamp(end)
    if lo and hi:
        return f"{date_field} BETWEEN timestamp '{lo}' AND timestamp '{hi}'"
    if lo:
        return f"{date_field} >= timestamp '{lo}'"
    if hi:
        return f"{date_field} <= timestamp '{hi}'"
    return None


def combine_where(*clauses: Optional[str]) -> str:
    """AND a set of WHERE clauses (ignoring empty ones); ``1=1`` when none."""
    parts = [c for c in clauses if c]
    return " AND ".join(f"({c})" for c in parts) if parts else "1=1"


@dataclass
class DATClient:
    """Minimal read-only client for the NOAA DAT FeatureServer.

    All requests are GET against the allow-listed host with bounded retries.
    Methods return parsed JSON / GeoJSON; the service layer is responsible for
    domain-clipping, normalization, and snapshotting.
    """

    base_url: str = field(
        default_factory=lambda: os.getenv("DAT_FEATURESERVER_URL", DEFAULT_FEATURESERVER_URL)
    )
    timeout: int = 30
    max_retries: int = 5

    def __post_init__(self) -> None:
        self.base_url = (self.base_url or DEFAULT_FEATURESERVER_URL).rstrip("/")
        host = (urlparse(self.base_url).hostname or "").lower()
        if host not in ALLOWED_HOSTS:
            raise ValueError(
                f"DAT base URL host '{host}' is not in the allow-list {sorted(ALLOWED_HOSTS)}"
            )
        self.session = requests.Session()
        self.session.headers.update(
            {"Accept": "application/json", "User-Agent": "TweetMapper-DAT/1.0"}
        )

    # --- low-level request with retry/backoff (mirrors the twitter client) ---
    def _request(self, layer: Optional[int], op: str, params: Dict[str, Any]) -> Dict[str, Any]:
        path = "" if layer is None else f"/{int(layer)}"
        if op:
            path = f"{path}/{op}"
        url = f"{self.base_url}{path}"
        backoff = 1.0
        for attempt in range(self.max_retries):
            try:
                resp = self.session.get(url, params=params, timeout=self.timeout)

                # Non-retryable client errors.
                if resp.status_code in (401, 403):
                    raise RuntimeError(f"DAT request forbidden ({resp.status_code}) for {path}")
                if resp.status_code == 404:
                    raise RuntimeError(f"DAT endpoint not found (404): {path}")

                # Retryable: rate limit + server errors.
                if resp.status_code == 429 or 500 <= resp.status_code < 600:
                    if attempt < self.max_retries - 1:
                        time.sleep(backoff)
                        backoff = min(backoff * 2.0, 16.0)
                        continue
                    raise RuntimeError(
                        f"DAT request failed after {self.max_retries} retries (status {resp.status_code})"
                    )

                resp.raise_for_status()
                if not resp.content:
                    return {}
                try:
                    data = resp.json()
                except json.JSONDecodeError as e:
                    raise RuntimeError(f"DAT returned invalid JSON: {e}. Body: {resp.text[:200]}")

                # ArcGIS reports query errors as HTTP 200 with an {"error": {...}} body.
                if isinstance(data, dict) and isinstance(data.get("error"), dict):
                    err = data["error"]
                    raise RuntimeError(f"DAT API error {err.get('code')}: {err.get('message')}")
                return data

            except requests.exceptions.RequestException as e:
                if attempt < self.max_retries - 1:
                    time.sleep(backoff)
                    backoff = min(backoff * 2.0, 16.0)
                else:
                    raise RuntimeError(f"DAT request failed after {self.max_retries} retries: {e}")
            except (RuntimeError, ValueError):
                # Permanent errors raised above - do not retry.
                raise

        raise RuntimeError("DAT request failed: unknown error")

    @staticmethod
    def _envelope_params(bbox: Optional[BBox]) -> Dict[str, Any]:
        """Server-side spatial scope: clamp every query to the project bbox."""
        if not bbox:
            return {}
        xmin, ymin, xmax, ymax = bbox
        return {
            "geometry": f"{xmin},{ymin},{xmax},{ymax}",
            "geometryType": "esriGeometryEnvelope",
            "inSR": WGS84,
            "spatialRel": "esriSpatialRelIntersects",
        }

    # --- scoped reads --------------------------------------------------------
    def count(self, layer: int, *, where: str = "1=1", bbox: Optional[BBox] = None) -> int:
        """returnCountOnly - cheap; used for status / has-new and sanity checks."""
        params: Dict[str, Any] = {"where": where or "1=1", "returnCountOnly": "true", "f": "json"}
        params.update(self._envelope_params(bbox))
        return int(self._request(layer, "query", params).get("count", 0))

    def object_ids(self, layer: int, *, where: str = "1=1", bbox: Optional[BBox] = None) -> List[int]:
        """Return the full in-scope ID set used to detect inserts/deletes."""
        params: Dict[str, Any] = {"where": where or "1=1", "returnIdsOnly": "true", "f": "json"}
        params.update(self._envelope_params(bbox))
        ids = self._request(layer, "query", params).get("objectIds") or []
        return [int(i) for i in ids]

    def max_object_id(self, layer: int, *, where: str = "1=1", bbox: Optional[BBox] = None) -> Optional[int]:
        """Return the highest object ID in scope as a cheap insert watermark."""
        stats = json.dumps(
            [{"statisticType": "max", "onStatisticField": OBJECTID_FIELD, "outStatisticFieldName": "mx"}]
        )
        params: Dict[str, Any] = {"where": where or "1=1", "outStatistics": stats, "f": "json"}
        params.update(self._envelope_params(bbox))
        feats = self._request(layer, "query", params).get("features") or []
        if not feats:
            return None
        val = (feats[0].get("attributes") or {}).get("mx")
        return int(val) if val is not None else None

    def query_features(
        self,
        layer: int,
        *,
        where: str = "1=1",
        bbox: Optional[BBox] = None,
        out_fields: str = "*",
        order_by: Optional[str] = None,
        max_features: Optional[int] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """Page the whole in-scope result set into one GeoJSON FeatureCollection.

        Pagination uses resultOffset/resultRecordCount in PAGE_SIZE steps with a
        stable orderBy (objectid) - required for correct ArcGIS paging. Stops at
        ``max_features`` and sets ``truncated`` on the returned FC so a huge
        domain cannot exhaust memory (the service enforces MAX_DAT_FEATURES).
        """
        where = where or "1=1"
        order = order_by or OBJECTID_FIELD
        env = self._envelope_params(bbox)
        features: List[Dict[str, Any]] = []
        offset = 0
        pages = 0
        truncated = False
        while True:
            if pages >= MAX_QUERY_PAGES:
                truncated = True
                break
            if cancel_check and cancel_check():
                logger.info("query_features(layer=%s): cancelled at %d features", layer, len(features))
                truncated = True
                break
            params: Dict[str, Any] = {
                "where": where,
                "outFields": out_fields,
                "orderByFields": order,
                "resultOffset": offset,
                "resultRecordCount": PAGE_SIZE,
                "f": "geojson",
            }
            params.update(env)
            data = self._request(layer, "query", params)
            pages += 1
            page = data.get("features") or []
            features.extend(page)

            if max_features is not None and len(features) >= max_features:
                truncated = (
                    len(features) > max_features
                    or bool(data.get("exceededTransferLimit"))
                    or len(page) == PAGE_SIZE
                )
                features = features[:max_features]
                break

            # Keep paging while the server signals more (flag or a full page).
            if data.get("exceededTransferLimit") or len(page) == PAGE_SIZE:
                # Spatial-index filtering can return short or empty pages.
                # ArcGIS offsets advance by the requested page size even then.
                offset += PAGE_SIZE
                continue
            break

        fc: Dict[str, Any] = {"type": "FeatureCollection", "features": features}
        if truncated:
            fc["truncated"] = True
            logger.warning(
                "query_features(layer=%s): incomplete result (%s features, cap=%s)", layer, len(features), max_features
            )
        return fc

    # --- attachments (survey photos) -----------------------------------------
    def attachments(
        self, layer: int, object_ids: List[int], *, chunk_size: int = 100
    ) -> Dict[int, List[Dict[str, Any]]]:
        """Map objectid -> [{id, name, content_type, size, url}] for survey
        photos. URLs are for proxying/hotlinking; survey photos can be several
        megabytes, so do not bulk-store binaries.

        Object ids are batched (``chunk_size`` per request) so a large event does
        not build an over-long GET URL. Attachment rows within a batch are also
        paged: 100 survey points can carry more than the service's record cap.
        A failed/incomplete comparison raises so callers retain an explicit
        ``attachments_complete=false`` state rather than infer photo removals.
        """
        out: Dict[int, List[Dict[str, Any]]] = {}
        step = max(1, chunk_size)
        for start in range(0, len(object_ids), step):
            chunk = object_ids[start:start + step]
            ids = ",".join(str(int(i)) for i in chunk)
            offset, seen = 0, set()
            for _ in range(MAX_QUERY_PAGES):
                data = self._request(layer, "queryAttachments", {
                    "objectIds": ids, "resultOffset": offset,
                    "resultRecordCount": PAGE_SIZE, "f": "json"})
                returned = 0
                for group in data.get("attachmentGroups") or []:
                    parent = group.get("parentObjectId")
                    if parent is None:
                        continue
                    oid = int(parent)
                    for ai in group.get("attachmentInfos") or []:
                        aid = ai.get("id")
                        identity = (oid, str(aid))
                        if identity in seen:
                            raise RuntimeError('DAT repeated attachment metadata while paging; photo completeness cannot be verified')
                        seen.add(identity)
                        returned += 1
                        out.setdefault(oid, []).append(
                            {
                                "id": aid,
                                "name": ai.get("name"),
                                "content_type": ai.get("contentType"),
                                "size": ai.get("size"),
                                "url": self.attachment_url(layer, oid, aid),
                                "source_metadata": dict(ai),
                            }
                        )
                if not data.get('exceededTransferLimit') and returned < PAGE_SIZE:
                    break
                offset += PAGE_SIZE
            else:
                raise RuntimeError('DAT attachment metadata reached its page limit; photo completeness cannot be verified')
        return out

    def attachment_url(self, layer: int, object_id: int, attachment_id: Any) -> str:
        """Construct an attachment download URL (kept on the allow-listed host)."""
        return f"{self.base_url}/{int(layer)}/{int(object_id)}/attachments/{attachment_id}"
