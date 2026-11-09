"""Typed, read-only SPC tornado probability feeds; display labels never trigger."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
import threading
import time

import requests
from pyproj import Geod
from shapely.geometry import mapping, shape
from shapely.ops import unary_union

from backend_api.utils.geojson_limits import validate_domain_geojson

SPC_BASE = 'https://mapservices.weather.noaa.gov/vector/rest/services/outlooks/SPC_wx_outlks/FeatureServer'
TORNADO_LAYERS = {1: 3, 2: 11}
PROBABILITIES = (2, 5, 10, 15, 30, 45, 60)
_cache = {}
_error_cache = {}
_lock = threading.Lock()
_fetch_locks = {day: threading.Lock() for day in TORNADO_LAYERS}


class SPCUnavailable(RuntimeError):
    pass


def forecast_time(value):
    if not isinstance(value, str):
        raise SPCUnavailable('SPC issuance/validity metadata is missing')
    for fmt in ('%Y%m%d%H%M', '%Y%m%d%H%M%S'):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result.astimezone(timezone.utc)
    except ValueError as exc:
        raise SPCUnavailable('SPC validity metadata is not recognized') from exc


def iso(value):
    return value.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def area_geometry(fc):
    validate_domain_geojson(fc, context='Area of interest')
    if any(feature['geometry']['type'] not in ('Polygon', 'MultiPolygon') for feature in fc['features']):
        raise ValueError('Areas of interest must contain polygon areas')
    geometry = unary_union([shape(feature['geometry']) for feature in fc['features']])
    if geometry.is_empty or not geometry.is_valid or geometry.area <= 0:
        raise ValueError('Area of interest must have a valid positive area')
    return geometry


def _area_parts(geometry):
    """Discard edge-only contacts from polygon intersections."""
    if geometry.geom_type == 'Polygon':
        return [geometry]
    if geometry.geom_type in ('MultiPolygon', 'GeometryCollection'):
        return [polygon for part in geometry.geoms for polygon in _area_parts(part)]
    return []


class SPCClient:
    def fetch(self, day):
        if day not in TORNADO_LAYERS:
            raise SPCUnavailable('Only Day 1 and Day 2 tornado probability feeds are permitted')
        with _fetch_locks[day]:
            failure = _error_cache.get(day)
            if failure and time.monotonic() - failure[0] < 30:
                raise SPCUnavailable(failure[1])
            try:
                result = self._fetch(day)
            except Exception as exc:
                _error_cache[day] = (time.monotonic(), str(exc)[:300])
                raise
            _error_cache.pop(day, None)
            return result

    def _fetch(self, day):
        if day not in TORNADO_LAYERS:
            raise SPCUnavailable('Only Day 1 and Day 2 tornado probability feeds are permitted')
        with _lock:
            cached = _cache.get(day)
            if cached and time.monotonic() - cached[0] < 240:
                return cached[1]
        url = f'{SPC_BASE}/{TORNADO_LAYERS[day]}/query'
        with requests.get(url, params={
            'where': '1=1', 'outFields': 'dn,issue,valid,expire,idp_source',
            'returnGeometry': 'true', 'outSR': '4326', 'f': 'geojson',
            'resultRecordCount': 2000,
        }, timeout=(5, 20), stream=True, allow_redirects=False) as response:
            response.raise_for_status()
            if response.status_code != 200:
                raise SPCUnavailable('SPC response did not return a complete forecast')
            chunks, total = [], 0
            for chunk in response.iter_content(65536):
                total += len(chunk)
                if total > 8 * 1024 * 1024:
                    raise SPCUnavailable('SPC response exceeded its bounded size')
                chunks.append(chunk)
        try:
            data = json.loads(b''.join(chunks))
        except ValueError as exc:
            raise SPCUnavailable('SPC returned invalid forecast data') from exc
        if (not isinstance(data, dict) or data.get('type') != 'FeatureCollection'
                or not isinstance(data.get('features'), list) or data.get('exceededTransferLimit')
                or len(data['features']) >= 2000):
            raise SPCUnavailable('SPC response is incomplete or has an unexpected schema')
        with _lock:
            _cache[day] = (time.monotonic(), data)
        return data


def preview(policy, *, client=None, now=None):
    now = now or datetime.now(timezone.utc)
    aoi = area_geometry(policy['aoi'])
    days = [day for day in (1, 2) if policy[f'day{day}']['enabled']]
    if not days:
        raise ValueError('Select at least one outlook day')
    client = client or SPCClient()
    matches, errors = [], []
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = {day: executor.submit(client.fetch, day) for day in days}
        for day, future in futures.items():
            try:
                feed = future.result()
                features = feed.get('features')
                if not features:
                    # An empty hazard layer has no issuance record. Do not
                    # manufacture a fresh "clear" forecast from stale metadata.
                    raise SPCUnavailable('No tornado polygons with verifiable current issuance metadata')
                validate_domain_geojson(feed, context='SPC tornado forecast')
                timestamps = set()
                selected = []
                threshold = policy[f'day{day}']['probability']
                for feature in features:
                    props = feature.get('properties') or {}
                    probability = props.get('dn')
                    if isinstance(probability, bool) or probability not in PROBABILITIES:
                        raise SPCUnavailable('SPC probability values are not recognized')
                    source = str(props.get('idp_source') or '')
                    if not source.startswith(f'day{day}otlk_') or not source.endswith('_torn'):
                        raise SPCUnavailable('SPC source is not a typed tornado probability outlook')
                    issued, start, end = (forecast_time(props.get(key)) for key in ('issue', 'valid', 'expire'))
                    if (issued > now + timedelta(minutes=5) or end <= now or start >= end
                            or end - start > timedelta(hours=48) or issued >= end):
                        raise SPCUnavailable('SPC forecast is expired or has incoherent validity metadata')
                    timestamps.add((issued, start, end))
                    if probability >= threshold:
                        geometry = unary_union(_area_parts(shape(feature['geometry']).intersection(aoi)))
                        if not geometry.is_empty and geometry.area > 0:
                            selected.append({'type': 'Feature', 'properties': {
                                'hazard_type': 'tornado', 'probability': probability, 'day': day,
                                'issue': iso(issued), 'valid': iso(start), 'expire': iso(end),
                            }, 'geometry': mapping(geometry)})
                if len(timestamps) != 1:
                    raise SPCUnavailable('SPC feed contains mixed forecast issuances')
                if selected:
                    issued, start, end = next(iter(timestamps))
                    matches.append({'day': day, 'probability': threshold, 'issue': iso(issued),
                                    'valid': iso(start), 'expire': iso(end), 'feature_count': len(selected),
                                    'geojson': {'type': 'FeatureCollection', 'features': selected}})
            except Exception as exc:
                errors.append({'day': day, 'reason': str(exc)[:300]})
    if errors and not matches:
        return {'state': 'unavailable', 'matches': matches, 'errors': errors,
                'run_domain': {'type': 'FeatureCollection', 'features': []}, 'area_km2': 0,
                'reason': '; '.join(f'Day {item["day"]}: {item["reason"]}' for item in errors), 'will_spend': False}
    if not matches:
        return {'state': 'clear', 'matches': [], 'run_domain': {'type': 'FeatureCollection', 'features': []},
                'area_km2': 0, 'reason': 'No qualifying tornado probability overlaps this area', 'will_spend': False}
    geometry = unary_union([shape(feature['geometry']) for match in matches for feature in match['geojson']['features']])
    domain = {'type': 'FeatureCollection', 'features': [{'type': 'Feature', 'properties': {
        'name': policy.get('aoi_name') or 'SPC tornado overlap', 'hazard_type': 'tornado',
    }, 'geometry': mapping(geometry)}]}
    area, _ = Geod(ellps='WGS84').geometry_area_perimeter(geometry)
    earliest = min(forecast_time(match['valid']) for match in matches)
    reason = 'Qualifying tornado probability intersects the configured area'
    if errors:
        reason += '; only verified days qualify. ' + '; '.join(f'Day {item["day"]}: {item["reason"]}' for item in errors)
    return {'state': 'scheduled' if earliest > now else 'qualified', 'matches': matches, 'errors': errors,
            'run_domain': domain, 'area_km2': round(abs(area) / 1_000_000, 3),
            'reason': reason, 'will_spend': False}
