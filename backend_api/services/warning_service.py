"""
Archived NWS warning polygons for deployment maps.

The frontend warning toggle is a post-event context layer, so it cannot use
api.weather.gov's active-alert endpoint.  This service queries the IEM
watch/warning archive for the project's event window, parses KML into GeoJSON,
and filters the result to the executed project domain.
"""
from __future__ import annotations

import html
import hashlib
import json
import logging
import os
import re
import time
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

import requests
from shapely.geometry import box, shape
from defusedxml.ElementTree import fromstring

from backend_api.services.domain_service import DomainService
from backend_api.utils.domain_bounds import resolve_project_domain
from backend_api.utils.kml_parser import extract_kml_styles, extract_placemark_data, kml_to_geojson
from backend_api.utils.bounded_cache import bounded_cache_put

logger = logging.getLogger(__name__)

IEM_WATCHWARN_URL = "https://mesonet.agron.iastate.edu/cgi-bin/request/gis/watchwarn.py"
REQUEST_TIMEOUT_SECONDS = float(os.getenv("WARNING_ARCHIVE_TIMEOUT_SECONDS", "30"))
MAX_WARNING_RESPONSE_BYTES = int(os.getenv("WARNING_ARCHIVE_MAX_BYTES", str(8 * 1024 * 1024)))
MAX_WARNING_WINDOW_HOURS = float(os.getenv("MAX_WARNING_WINDOW_HOURS", "72"))
CACHE_TTL_SECONDS = int(os.getenv("WARNING_ARCHIVE_CACHE_TTL_SECONDS", "300"))

WARNING_PHENOMENA = ("TO", "SV", "FF")
WARNING_SIGNIFICANCE = ("W", "W", "W")

WARNING_EVENT_NAMES = {
    ("TO", "W"): "Tornado Warning",
    ("SV", "W"): "Severe Thunderstorm Warning",
    ("FF", "W"): "Flash Flood Warning",
}

WARNING_COLORS = {
    "TO": "#ff0000",
    "SV": "#ffa500",
    "FF": "#00ff00",
}


class WarningArchiveError(Exception):
    """Raised for user-actionable warning archive failures."""


def _parse_iso(value: Any) -> Optional[datetime]:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_description_text(description: Any) -> str:
    raw = html.unescape(str(description or ""))
    raw = re.sub(r"<!\[CDATA\[|\]\]>", " ", raw)
    raw = re.sub(r"<br\s*/?>", " ", raw, flags=re.IGNORECASE)
    raw = re.sub(r"<[^>]+>", " ", raw)
    return re.sub(r"\s+", " ", raw).strip()


def _description_label(description: Any, label: str) -> Optional[str]:
    text = _clean_description_text(description)
    labels = r"Issued|Expires|Status|Geometry Type|Area"
    match = re.search(
        rf"{re.escape(label)}:\s*(.*?)(?=\s+(?:{labels}):|$)",
        text,
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    return match.group(1).strip() or None


def _decode_warning_name(name: Any) -> Dict[str, Any]:
    text = str(name or "").strip()
    props: Dict[str, Any] = {}
    match = re.match(r"^(?P<wfo>[A-Z]{3})\.(?P<phenomena>[A-Z]{2})\.(?P<sig>[A-Z])\.(?P<eventid>\d+)\s+(?P<title>.+)$", text)
    if match:
        props.update(
            {
                "wfo": match.group("wfo"),
                "phenomena": match.group("phenomena"),
                "significance": match.group("sig"),
                "eventid": match.group("eventid"),
            }
        )
        event_name = WARNING_EVENT_NAMES.get(
            (match.group("phenomena"), match.group("sig")),
            match.group("title").strip(),
        )
        props["event"] = event_name
        props["headline"] = f"{match.group('wfo')}.{match.group('phenomena')}.{match.group('sig')}.{match.group('eventid')} {event_name}"
    elif text:
        props["event"] = text
        props["headline"] = text
    return props


def _feature_intersects_domain(feature: Dict[str, Any], bounds: Dict[str, float], domain_geom: Any) -> bool:
    geometry = feature.get("geometry")
    if not isinstance(geometry, dict):
        return False
    try:
        geom = shape(geometry)
        if geom.is_empty:
            return False
        if not geom.is_valid:
            geom = geom.buffer(0)
        if geom.is_empty:
            return False
        if domain_geom is not None:
            return bool(domain_geom.intersects(geom))
        bbox = box(bounds["west"], bounds["south"], bounds["east"], bounds["north"])
        return bool(bbox.intersects(geom))
    except Exception:
        return False


class WarningService:
    _cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
    _cache_lock = threading.Lock()
    _inflight: Dict[str, Future] = {}

    @staticmethod
    def _resolve_domain(project_key: str) -> Tuple[Dict[str, float], Any]:
        bounds, geometry = resolve_project_domain(project_key, require_executed=True)
        if not bounds:
            raise WarningArchiveError("This project has no executed domain. Execute a domain before showing warnings.")
        return bounds, geometry

    @staticmethod
    def _resolve_window(project_key: str, start: Any, end: Any) -> Tuple[datetime, datetime, str]:
        s = _parse_iso(start)
        e = _parse_iso(end)
        if start not in (None, '') and s is None:
            raise WarningArchiveError('Warning start must be a valid ISO-8601 timestamp')
        if end not in (None, '') and e is None:
            raise WarningArchiveError('Warning end must be a valid ISO-8601 timestamp')
        source = "client" if (s and e) else "none"
        if s is None or e is None:
            try:
                cc = (DomainService.get_domain(project_key) or {}).get("collection_config") or {}
            except Exception as exc:
                logger.warning("warnings could not read collection_config for %s: %s", project_key, exc)
                cc = {}
            if s is None:
                s = _parse_iso(cc.get("start_time"))
            if e is None:
                e = _parse_iso(cc.get("end_time"))
            if s and e:
                source = "collection_config"

        if s is None or e is None:
            raise WarningArchiveError("This project has no event window. Set a collection start and end time before showing warnings.")
        if e < s:
            raise WarningArchiveError('Warning end must be at or after its start')
        return s, e, source

    @staticmethod
    def _query_params(start_dt: datetime, end_dt: datetime) -> Tuple[Dict[str, str], str]:
        params = {
            "accept": "kml",
            "limitps": "1",
            "limit1": "1",
            "addsvs": "1",
            "phenomena": ",".join(WARNING_PHENOMENA),
            "significance": ",".join(WARNING_SIGNIFICANCE),
        }
        if abs((end_dt - start_dt).total_seconds()) < 1:
            params.update({"timeopt": "2", "at": _iso_z(start_dt)})
            return params, "point"
        params.update({"timeopt": "1", "sts": _iso_z(start_dt), "ets": _iso_z(end_dt)})
        return params, "interval"

    @staticmethod
    def _fetch_kml(params: Dict[str, str]) -> str:
        # Stream with a running byte cap instead of buffering the whole body and
        # checking its size afterwards: a huge/over-window response must not be
        # fully materialized in memory before we reject it (single-worker OOM),
        # matching the NEXRAD/DAT streamed clients.
        with requests.get(
            IEM_WATCHWARN_URL,
            params=params,
            headers={"Accept": "application/vnd.google-earth.kml+xml,text/xml,*/*", "User-Agent": "TweetMapper/1.0"},
            timeout=REQUEST_TIMEOUT_SECONDS,
            stream=True,
        ) as response:
            response.raise_for_status()
            encoding = response.encoding or "utf-8"
            chunks = []
            total = 0
            for chunk in response.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_WARNING_RESPONSE_BYTES:
                    raise WarningArchiveError(
                        "The warning archive response was too large. Narrow the event window."
                    )
                chunks.append(chunk)
        return b"".join(chunks).decode(encoding, errors="replace")

    @staticmethod
    def _normalize_feature(feature: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        props = feature.setdefault("properties", {})
        props.update(_decode_warning_name(props.get("name")))

        description = props.get("description")
        issued = _description_label(description, "Issued")
        expires = _description_label(description, "Expires")
        status = _description_label(description, "Status")
        geometry_type = _description_label(description, "Geometry Type")
        area_km2 = _description_label(description, "Area")
        if issued:
            props["issued"] = issued
        if expires:
            props["expires"] = expires
        if status:
            props["status"] = status
        if geometry_type:
            props["geometry_type"] = geometry_type
        if area_km2:
            area_match = re.search(r"([0-9]+(?:\.[0-9]+)?)", area_km2)
            props["area_km2"] = float(area_match.group(1)) if area_match else area_km2

        # limit1 asks IEM for storm-based warnings, but keep this local guard so
        # stale cached samples or changed upstream behavior don't draw county
        # follow-up records as if they were warning polygons.
        if props.get("geometry_type") and str(props["geometry_type"]).upper() != "P":
            return None

        phenomena = props.get("phenomena")
        props["source"] = "IEM NWS Watch/Warning Archive"
        props["color"] = props.get("color") or props.get("inlineStyleColor") or WARNING_COLORS.get(str(phenomena), "#cc0000")
        props["event"] = props.get("event") or WARNING_EVENT_NAMES.get((str(phenomena), str(props.get("significance"))), "NWS Warning")
        props["headline"] = props.get("headline") or props.get("event")
        props.pop("description", None)
        return feature

    @staticmethod
    def _parse_features(kml: str):
        try:
            root = fromstring(kml)
            if root.tag.rsplit('}', 1)[-1].lower() != 'kml':
                raise ValueError('Not KML')
            namespace = {'kml': 'http://www.opengis.net/kml/2.2'}
            styles = extract_kml_styles(root, namespace)
        except Exception:
            raise WarningArchiveError('The warning archive returned invalid KML; saved map evidence is unchanged') from None
        features = []
        for node in root.iter():
            if node.tag.rsplit('}', 1)[-1] != 'Placemark':
                continue
            try:
                parsed = extract_placemark_data(node, namespace)
                if not parsed:
                    continue
                converted = kml_to_geojson([parsed], styles)['features']
                feature = WarningService._normalize_feature(converted[0]) if converted else None
            except Exception:
                raise WarningArchiveError('The warning archive returned invalid KML geometry') from None
            if feature is None:
                continue
            properties = feature['properties']
            span = node.find('{*}TimeSpan')
            def parse(value):
                return _parse_iso(str(value).replace(' UTC', 'Z')) if value else None
            begin = parse(span.findtext('{*}begin')) if span is not None else parse(properties.get('issued'))
            end = parse(span.findtext('{*}end')) if span is not None else parse(properties.get('expires'))
            if span is not None and (begin is None or end is None or end < begin):
                raise WarningArchiveError('The warning archive returned incoherent polygon validity times')
            if begin is not None and end is not None:
                properties['valid_from'], properties['valid_until'] = _iso_z(begin), _iso_z(end)
            features.append(feature)
        return features

    @staticmethod
    def get_warnings(project_key: str, *, start: Any = None, end: Any = None) -> Dict[str, Any]:
        bounds, domain_geom = WarningService._resolve_domain(project_key)
        start_dt, requested_end, source = WarningService._resolve_window(project_key, start, end)
        end_dt = min(requested_end, start_dt + timedelta(hours=MAX_WARNING_WINDOW_HOURS))
        params, mode = WarningService._query_params(start_dt, end_dt)
        window = {'start': _iso_z(start_dt), 'end': _iso_z(end_dt), 'source': source, 'mode': mode,
                  'requested_start': _iso_z(start_dt), 'requested_end': _iso_z(requested_end),
                  'truncated': end_dt < requested_end}
        bounds_key = f"{bounds['west']:.4f},{bounds['south']:.4f},{bounds['east']:.4f},{bounds['north']:.4f}"
        geometry_key = hashlib.sha256(domain_geom.context.wkb).hexdigest() if domain_geom is not None else bounds_key
        cache_key = f"{project_key}|{bounds_key}|{geometry_key}|{mode}|{_iso_z(start_dt)}|{_iso_z(end_dt)}"
        with WarningService._cache_lock:
            cached = WarningService._cache.get(cache_key)
            if cached and (time.monotonic() - cached[0]) < CACHE_TTL_SECONDS:
                return {**cached[1], 'window': {**cached[1]['window'], **window}}
            future = WarningService._inflight.get(cache_key)
            owner = future is None
            if owner:
                future = Future()
                WarningService._inflight[cache_key] = future
        if not owner:
            result = future.result()
            return {**result, 'window': {**result['window'], **window}}
        try:
            requests_to_make = [params]
            if mode == 'interval':
                # IEM interval requests select events STARTING inside the
                # interval. Union active-at-start events so an earlier-issued
                # warning still valid during this project window is not lost.
                active, _ = WarningService._query_params(start_dt, start_dt)
                requests_to_make.append(active)
            with ThreadPoolExecutor(max_workers=2) as pool:
                responses = list(pool.map(WarningService._fetch_kml, requests_to_make))
            features, seen, unknown = [], set(), 0
            for kml in responses:
                for feature in WarningService._parse_features(kml):
                    if not _feature_intersects_domain(feature, bounds, domain_geom):
                        continue
                    props = feature['properties']
                    begin, expires = _parse_iso(props.get('valid_from')), _parse_iso(props.get('valid_until'))
                    if begin is not None and expires is not None:
                        overlaps = (begin <= start_dt < expires) if mode == 'point' else (begin < end_dt and expires > start_dt)
                        if not overlaps:
                            continue
                    identity = json.dumps([feature['geometry'], props.get('headline'), props.get('issued'),
                                           props.get('expires'), props.get('valid_from'), props.get('valid_until'), props.get('status')], sort_keys=True)
                    if identity in seen:
                        continue
                    seen.add(identity)
                    unknown += int(begin is None or expires is None)
                    features.append(feature)
            result = {'warnings': {'type': 'FeatureCollection', 'features': features}, 'count': len(features),
                'window': {**window, 'unknown_validity_count': unknown},
                'provider': {'name': 'Iowa Environmental Mesonet NWS Watch/Warning Archive', 'url': IEM_WATCHWARN_URL},
                'message': None if features else 'No archived NWS warning polygons intersect this project window.'}
            with WarningService._cache_lock:
                bounded_cache_put(WarningService._cache, cache_key, result, ttl_seconds=CACHE_TTL_SECONDS)
            future.set_result(result)
            return result
        except Exception as error:
            wrapped = error if isinstance(error, WarningArchiveError) else WarningArchiveError('Warning archive request failed; retry or narrow the event window')
            future.set_exception(wrapped)
            raise wrapped from None
        finally:
            with WarningService._cache_lock:
                WarningService._inflight.pop(cache_key, None)
