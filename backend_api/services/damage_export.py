"""
DAT export file builders.

Turns a DAT snapshot (from ``DamageService.read_snapshot``) into the set of files
that go into the project bundle and the standalone ``/export/project/<key>/damage``
download. The snapshot is exported **as frozen** (not re-queried) so post-event
analysis is reproducible -- DAT data is preliminary and re-rated over time
(see ``docs/DATPLAN_AUDIT.md``).

Outputs: per-layer GeoJSON, a flattened points ``summary.csv``, ``all_attributes.json``,
``attachments.json``, ``metadata.json`` (provenance), ``sync_state.json``, and -- when geopandas/fiona
are available -- a multi-layer ``damage.gpkg`` (GeoPackage, which preserves
long field names and mixed schemas better than Shapefile).
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import shutil
import tempfile
from urllib.parse import urlparse
from typing import Any, Dict, List, Optional

import requests

from backend_services.dat_noaa.client import ALLOWED_HOSTS

logger = logging.getLogger(__name__)

# Flattened CSV columns for the points layer (the one analysts work in).
POINT_CSV_FIELDS = [
    "objectid", "efscale", "damage_txt", "dod_txt", "wind", "wfo",
    "injuries", "fatalities", "qc", "event_id",
    "stormdate_iso", "surveydate_iso", "lon", "lat", "comments",
]
MAX_ATTACHMENT_BINARY_BYTES = int(os.getenv("MAX_DAT_ATTACHMENT_BINARY_BYTES", str(10 * 1024 * 1024)))
MAX_ATTACHMENT_BINARY_TOTAL_BYTES = int(os.getenv("MAX_DAT_ATTACHMENT_BINARY_TOTAL_BYTES", str(100 * 1024 * 1024)))
_ATTACHMENT_CHUNK_BYTES = 1024 * 1024


def _safe_attachment_filename(value: Any, fallback: str) -> str:
    name = str(value or fallback).strip()
    name = name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("._")
    return name or fallback


def _download_attachment_binary(
    url: str,
    *,
    expected_content_type: Optional[str],
    max_bytes: int,
    session: requests.Session,
) -> bytes:
    parsed = urlparse(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() not in ALLOWED_HOSTS:
        raise ValueError("Attachment URL host is not allow-listed")

    with session.get(url, stream=True, timeout=30, allow_redirects=False) as resp:
        if resp.status_code in (301, 302, 303, 307, 308):
            raise RuntimeError("Attachment download redirects are not allowed")
        resp.raise_for_status()
        content_type = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        expected = (expected_content_type or "").split(";", 1)[0].strip().lower()
        if not (content_type.startswith("image/") or expected.startswith("image/")):
            raise RuntimeError("Attachment is not an image")

        declared = resp.headers.get("Content-Length")
        try:
            declared_size = int(declared) if declared else None
        except ValueError:
            declared_size = None
        if declared_size is not None and declared_size > max_bytes:
            raise RuntimeError(f"Attachment exceeds per-file cap ({max_bytes} bytes)")

        chunks = []
        total = 0
        for chunk in resp.iter_content(chunk_size=_ATTACHMENT_CHUNK_BYTES):
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                raise RuntimeError(f"Attachment exceeds per-file cap ({max_bytes} bytes)")
            chunks.append(chunk)
        return b"".join(chunks)


def _point_lonlat(feature: Dict[str, Any]):
    geom = feature.get("geometry") or {}
    if geom.get("type") == "Point":
        coords = geom.get("coordinates")
        if isinstance(coords, list) and len(coords) >= 2:
            return coords[0], coords[1]
    return None, None


def _points_summary_csv(points_fc: Dict[str, Any]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=POINT_CSV_FIELDS, extrasaction="ignore")
    writer.writeheader()
    for feature in (points_fc.get("features") or []):
        props = dict(feature.get("properties") or {})
        lon, lat = _point_lonlat(feature)
        props["lon"], props["lat"] = lon, lat
        writer.writerow({k: props.get(k) for k in POINT_CSV_FIELDS})
    return buf.getvalue()


def _all_attributes(layers: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    return {
        name: [f.get("properties") or {} for f in (fc.get("features") or [])]
        for name, fc in layers.items()
    }


def _scalarize(props: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Coerce property values to scalars; fiona/GPKG can't store nested types."""
    out: Dict[str, Any] = {}
    for key, value in (props or {}).items():
        out[key] = value if (value is None or isinstance(value, (str, int, float, bool))) else json.dumps(value)
    return out


def _geopackage_bytes(layers: Dict[str, Any]) -> Optional[bytes]:
    """Build a multi-layer GeoPackage (points/lines/polygons) as bytes, or None
    when geopandas/fiona are unavailable or the write fails (best-effort)."""
    try:
        import geopandas as gpd
    except Exception as e:  # pragma: no cover - optional dependency path
        logger.info("GeoPackage export skipped (geopandas unavailable): %s", e)
        return None

    tmpdir = tempfile.mkdtemp(prefix="dat_gpkg_")
    path = os.path.join(tmpdir, "damage.gpkg")
    try:
        wrote = False
        for name, fc in layers.items():
            clean = [
                {"type": "Feature", "geometry": f.get("geometry"), "properties": _scalarize(f.get("properties"))}
                for f in (fc.get("features") or [])
                if f.get("geometry")
            ]
            if not clean:
                continue
            gdf = gpd.GeoDataFrame.from_features(clean, crs="EPSG:4326")
            gdf.to_file(path, driver="GPKG", layer=name)
            wrote = True
        if not wrote:
            return None
        with open(path, "rb") as fh:
            return fh.read()
    except Exception as e:
        logger.warning("GeoPackage export failed: %s", e)
        return None
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _attachment_binary_files(
    attachments: Dict[str, Any],
    *,
    session: Optional[requests.Session] = None,
    max_file_bytes: int = MAX_ATTACHMENT_BINARY_BYTES,
    max_total_bytes: int = MAX_ATTACHMENT_BINARY_TOTAL_BYTES,
) -> Dict[str, Any]:
    files: Dict[str, Any] = {}
    manifest = {
        "included": True,
        "max_file_bytes": max_file_bytes,
        "max_total_bytes": max_total_bytes,
        "downloaded": [],
        "skipped": [],
    }
    session = session or requests.Session()
    total_bytes = 0

    for object_id, infos in attachments.items():
        if not isinstance(infos, list):
            continue
        for info in infos:
            if not isinstance(info, dict):
                continue
            attachment_id = info.get("id")
            url = info.get("url")
            declared_size = info.get("size")
            if not isinstance(url, str) or not url:
                manifest["skipped"].append({"object_id": object_id, "id": attachment_id, "reason": "missing url"})
                continue
            if isinstance(declared_size, int) and declared_size > max_file_bytes:
                manifest["skipped"].append({
                    "object_id": object_id,
                    "id": attachment_id,
                    "url": url,
                    "reason": "declared size exceeds per-file cap",
                })
                continue
            if isinstance(declared_size, int) and total_bytes + declared_size > max_total_bytes:
                manifest["skipped"].append({
                    "object_id": object_id,
                    "id": attachment_id,
                    "url": url,
                    "reason": "declared size exceeds total cap",
                })
                continue

            try:
                content = _download_attachment_binary(
                    url,
                    expected_content_type=info.get("content_type"),
                    max_bytes=min(max_file_bytes, max_total_bytes - total_bytes),
                    session=session,
                )
            except Exception as e:
                manifest["skipped"].append({
                    "object_id": object_id,
                    "id": attachment_id,
                    "url": url,
                    "reason": str(e),
                })
                continue

            if total_bytes + len(content) > max_total_bytes:
                manifest["skipped"].append({
                    "object_id": object_id,
                    "id": attachment_id,
                    "url": url,
                    "reason": "downloaded size exceeds total cap",
                })
                continue

            fallback = f"attachment_{object_id}_{attachment_id}"
            filename = _safe_attachment_filename(info.get("name"), fallback)
            rel = f"attachments/files/{object_id}_{attachment_id}_{filename}"
            files[rel] = content
            total_bytes += len(content)
            manifest["downloaded"].append({
                "object_id": object_id,
                "id": attachment_id,
                "name": info.get("name"),
                "content_type": info.get("content_type"),
                "size": len(content),
                "source_url": url,
                "path": rel,
            })

    manifest["total_downloaded_bytes"] = total_bytes
    files["attachments/binaries_manifest.json"] = json.dumps(manifest, indent=2)
    return files


def damage_export_files(
    snapshot: Dict[str, Any],
    *,
    include_attachment_binaries: bool = False,
    attachment_session: Optional[requests.Session] = None,
    include_geopackage: bool = True,
) -> Dict[str, Any]:
    """Build the DAT export file set for a snapshot.

    Returns ``{relative_name: content}`` where content is ``str`` (json/csv) or
    ``bytes`` (gpkg). Both are accepted by ``zipfile.writestr``. Empty dict when
    there is no snapshot.
    """
    if not snapshot:
        return {}
    layers: Dict[str, Any] = snapshot.get("layers") or {}
    files: Dict[str, Any] = {}
    for name, fc in layers.items():
        files[f"{name}.geojson"] = json.dumps(fc, indent=2)
    files["metadata.json"] = json.dumps(snapshot.get("metadata") or {}, indent=2)
    files["sync_state.json"] = json.dumps(snapshot.get("sync_state") or {}, indent=2)
    attachments = snapshot.get("attachments") or {}
    files["attachments.json"] = json.dumps(attachments, indent=2)
    if snapshot.get('source_original') is not None:
        files['source_original.json'] = json.dumps(snapshot['source_original'], ensure_ascii=False)
    files["all_attributes.json"] = json.dumps(_all_attributes(layers), indent=2)
    files["summary.csv"] = _points_summary_csv(layers.get("points") or {})
    if include_attachment_binaries and attachments:
        files.update(_attachment_binary_files(attachments, session=attachment_session))
    if include_geopackage:
        gpkg = _geopackage_bytes(layers)
        if gpkg is not None:
            files["damage.gpkg"] = gpkg
    return files
