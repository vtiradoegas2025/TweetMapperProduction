"""Bounded, typed NOAA tornado activity feeds for unattended collection.

Mixed severe-weather prose never qualifies a discussion: only an explicit
Tornado Watch concerning heading does. Every signal has verifiable UTC times
and geometry before it can intersect a configured area.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import math
import re
import threading
import time
import uuid

import requests
from pyproj import Geod
from shapely.geometry import Point, Polygon, mapping, shape
from shapely.ops import unary_union

from backend_api.services.spc_service import area_geometry, digest, forecast_time, iso, _area_parts
from backend_api.utils.bounded_cache import bounded_cache_put
from backend_api.utils.geojson_limits import validate_domain_geojson

WWA = 'https://mapservices.weather.noaa.gov/eventdriven/rest/services/WWA/watch_warn_adv/FeatureServer'
REPORTS = 'https://mapservices.weather.noaa.gov/vector/rest/services/obs/nws_local_storm_reports/MapServer/0/query'
MD_LIST = 'https://api.weather.gov/products/types/SWO/locations/MCD'
PRODUCTS = 'https://api.weather.gov/products/'
SOURCES = ('watches', 'warnings', 'discussions', 'reports')
_cache, _failures, _texts = {}, {}, {}
_locks = {kind: threading.Lock() for kind in SOURCES}
_text_lock = threading.Lock()


class ActivityUnavailable(RuntimeError):
    pass


def timestamp(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        if value < 1_000_000_000_000:
            raise ActivityUnavailable('NOAA timestamp is not a millisecond date')
        return datetime.fromtimestamp(value / 1000, timezone.utc)
    return forecast_time(value)


def _json(url, params=None, limit=8 * 1024 * 1024):
    with requests.get(url, params=params, headers={'User-Agent': 'TweetMapper/1.0 (weather research)'},
                      timeout=(5, 15), stream=True, allow_redirects=False) as response:
        response.raise_for_status()
        if response.status_code != 200:
            raise ActivityUnavailable('NOAA did not return a complete response')
        chunks, size = [], 0
        for chunk in response.iter_content(65536):
            size += len(chunk)
            if size > limit:
                raise ActivityUnavailable('NOAA activity response exceeded its bounded size')
            chunks.append(chunk)
    result = json.loads(b''.join(chunks))
    if not isinstance(result, dict) or result.get('error'):
        raise ActivityUnavailable('NOAA activity response is unavailable or malformed')
    return result


def _features(data, maximum=4000):
    if (data.get('type') != 'FeatureCollection' or not isinstance(data.get('features'), list)
            or data.get('exceededTransferLimit') or len(data['features']) >= maximum):
        raise ActivityUnavailable('NOAA activity response is incomplete')
    return data['features']


def watch_signals(data, kind, now):
    expected = ('A', 'TORNADOWATCH') if kind == 'watches' else ('W', 'TORNADOWARNING')
    signals = []
    for feature in _features(data):
        props = feature.get('properties') or {}
        product = re.sub(r'\s+', '', str(props.get('prod_type') or '')).upper()
        if props.get('phenom') != 'TO' or props.get('sig') != expected[0] or product != expected[1]:
            continue
        if str(props.get('msg_type', '')).upper() in ('CAN', 'EXP', 'CANCEL', 'CANCELLED'):
            continue
        issued = timestamp(props.get('issuance'))
        valid = timestamp(props.get('onset') or props.get('issuance'))
        expire = min(timestamp(props.get('expiration')), timestamp(props.get('ends') or props.get('expiration')))
        if issued > now + timedelta(minutes=5) or valid > now or expire <= now:
            continue
        if expire <= valid or issued >= expire or expire - issued > timedelta(hours=24) or issued < now - timedelta(hours=24):
            raise ActivityUnavailable('Tornado alert validity metadata is incoherent')
        validate_domain_geojson({'type': 'FeatureCollection', 'features': [feature]}, context='NOAA tornado alert')
        if feature['geometry']['type'] not in ('Polygon', 'MultiPolygon'):
            raise ActivityUnavailable('Tornado alert does not have an area geometry')
        event, office = str(props.get('event') or ''), str(props.get('wfo') or '')
        if not re.fullmatch(r'\d{1,4}', event) or not re.fullmatch(r'[A-Z]{3,4}', office):
            raise ActivityUnavailable('Tornado alert event identity is missing')
        signals.append({'id': f'{kind}:{issued.year}:{office}:{event}', 'kind': kind,
                        'title': ('Tornado watch ' if kind == 'watches' else 'Tornado warning ') + event,
                        'issued': iso(issued), 'valid': iso(valid), 'expire': iso(expire),
                        'active': True, 'geometry': feature['geometry'], 'source': WWA})
    return signals


def report_signals(data, now):
    signals = []
    for feature in _features(data, 2000):
        props = feature.get('properties') or {}
        if str(props.get('descript') or '').strip().upper() != 'TORNADO':
            continue
        reported = timestamp(props.get('lsr_validtime'))
        if not now - timedelta(hours=2) <= reported <= now + timedelta(minutes=5):
            continue
        validate_domain_geojson({'type': 'FeatureCollection', 'features': [feature]}, context='NOAA tornado report')
        if feature['geometry']['type'] != 'Point':
            raise ActivityUnavailable('Tornado report is not a point')
        coordinates = feature['geometry']['coordinates'][:2]
        identity = digest([str(props.get('wfo_id') or '').strip().upper(), iso(reported),
                           [round(float(value), 5) for value in coordinates]])
        signals.append({'id': 'report:' + identity, 'kind': 'reports',
                        'title': 'Preliminary tornado report: ' + str(props.get('loc_desc') or props.get('state') or ''),
                        'issued': iso(reported), 'valid': iso(reported),
                        'expire': iso(reported + timedelta(hours=2)), 'active': False,
                        'geometry': feature['geometry'], 'source': REPORTS})
    return signals


def _ddhhmm(value, reference):
    day, hour, minute = int(value[:2]), int(value[2:4]), int(value[4:])
    candidates = []
    for offset in range(-2, 3):
        candidate = reference + timedelta(days=offset)
        if candidate.day == day and hour < 24 and minute < 60:
            candidates.append(candidate.replace(hour=hour, minute=minute, second=0, microsecond=0))
    if not candidates:
        raise ActivityUnavailable('SPC discussion validity could not be resolved')
    return min(candidates, key=lambda candidate: abs((candidate - reference).total_seconds()))


def discussion_signal(product, now):
    if product.get('issuingOffice') != 'KWNS' or product.get('productCode') != 'SWO':
        return None
    issued = timestamp(product.get('issuanceTime'))
    if not now - timedelta(hours=6) <= issued <= now + timedelta(minutes=5):
        return None
    body = product.get('productText')
    if not isinstance(body, str) or len(body) > 250000 or not re.search(r'^SWOMCD\s*$', body, re.M):
        return None
    number = re.search(r'Mesoscale Discussion\s+(\d{1,4})\b', body, re.I)
    concern = re.search(r'Concerning\.{3}(.*?)\n\s*Valid', body, re.I | re.S)
    validity = re.search(r'Valid\s+(\d{6})Z\s*-\s*(\d{6})Z', body, re.I)
    if not concern or not re.match(r'^\s*Tornado Watch(?:es)?\s+\d', concern.group(1), re.I):
        return None
    if not number or not validity:
        raise ActivityUnavailable('Tornado-watch discussion metadata is incomplete')
    valid = _ddhhmm(validity.group(1), issued)
    expire = _ddhhmm(validity.group(2), valid)
    if not valid <= now < expire or expire <= valid or expire - valid > timedelta(hours=6):
        return None
    coordinates = re.search(r'LAT\.\.\.LON\s+((?:\d{8}\s*)+)', body)
    if not coordinates:
        raise ActivityUnavailable('Tornado-watch discussion polygon is missing')
    ring = []
    for encoded in re.findall(r'\d{8}', coordinates.group(1)):
        lat, lon = int(encoded[:4]) / 100, int(encoded[4:]) / 100
        lon = lon + 100 if lon < 40 else lon
        ring.append([-lon, lat])
    if len(ring) < 3:
        raise ActivityUnavailable('Tornado-watch discussion polygon is incomplete')
    if ring[0] != ring[-1]:
        ring.append(ring[0])
    geometry = {'type': 'Polygon', 'coordinates': [ring]}
    validate_domain_geojson({'type': 'FeatureCollection', 'features': [{'type': 'Feature', 'properties': {}, 'geometry': geometry}]}, context='SPC discussion')
    return {'id': f'md:{issued.year}:{number.group(1)}:{iso(valid)}', 'kind': 'discussions',
            'title': 'SPC MD ' + number.group(1) + ': ' + ' '.join(concern.group(1).split()),
            'issued': iso(issued), 'valid': iso(valid), 'expire': iso(expire), 'active': True,
            'geometry': geometry, 'source': PRODUCTS + str(product.get('id') or '')}


class ActivityClient:
    def fetch(self, kind, now=None):
        if kind not in SOURCES:
            raise ActivityUnavailable('Unknown tornado activity source')
        now = now or datetime.now(timezone.utc)
        with _locks[kind]:
            cached = _cache.get(kind)
            if cached and time.monotonic() - cached[0] < 90:
                return cached[1]
            failure = _failures.get(kind)
            if failure and time.monotonic() - failure[0] < 30:
                raise ActivityUnavailable(failure[1])
            try:
                result = self._fetch(kind, now)
            except Exception as exc:
                _failures[kind] = (time.monotonic(), str(exc)[:300])
                raise
            _failures.pop(kind, None)
            _cache[kind] = (time.monotonic(), result)
            return result

    def _fetch(self, kind, now):
        if kind in ('watches', 'warnings'):
            layer, sig = (1, 'A') if kind == 'watches' else (0, 'W')
            data = _json(f'{WWA}/{layer}/query', {'f': 'geojson', 'where': f"phenom='TO' AND sig='{sig}'",
                         'outFields': 'prod_type,phenom,sig,msg_type,issuance,onset,expiration,ends,wfo,event',
                         'returnGeometry': 'true', 'outSR': 4326, 'resultRecordCount': 4000})
            return watch_signals(data, kind, now)
        if kind == 'reports':
            since = (now - timedelta(hours=2)).strftime('%Y-%m-%d %H:%M:%S')
            data = _json(REPORTS, {'f': 'geojson', 'where': f"descript IN ('Tornado','TORNADO','tornado') AND lsr_validtime>=TIMESTAMP '{since}'",
                         'outFields': 'wfo_id,lsr_validtime,descript,loc_desc,state', 'returnGeometry': 'true',
                         'outSR': 4326, 'resultRecordCount': 2000})
            return report_signals(data, now)
        listing = _json(MD_LIST, limit=2 * 1024 * 1024)
        entries = listing.get('@graph')
        if not isinstance(entries, list):
            raise ActivityUnavailable('SPC discussion listing is malformed')
        recent = [entry for entry in entries if timestamp(entry.get('issuanceTime')) >= now - timedelta(hours=6)]
        if len(recent) > 16 or (len(entries) >= 50 and len(recent) == len(entries)):
            raise ActivityUnavailable('SPC discussion lookup exceeds its bounded product count')
        def load(entry):
            identifier = str(uuid.UUID(entry['id']))
            with _text_lock:
                cached = _texts.get(identifier)
            if cached and time.monotonic() - cached[0] < 21600:
                product = cached[1]
            else:
                product = _json(PRODUCTS + identifier, limit=512 * 1024)
                with _text_lock:
                    bounded_cache_put(_texts, identifier, product, ttl_seconds=21600, max_entries=128)
            return discussion_signal(product, now)
        with ThreadPoolExecutor(max_workers=4) as pool:
            return [signal for signal in pool.map(load, recent) if signal is not None]


def preview_activity(policy, *, client=None, now=None, domain=None):
    now = now or datetime.now(timezone.utc)
    client = client or ActivityClient()
    settings = policy['activity']
    aoi = area_geometry(domain or policy['aoi'])
    enabled = [kind for kind in SOURCES if settings['sources'][kind]]
    signals, statuses, report_candidates = [], [], []
    quiet = timedelta(seconds=settings['quiet_period_seconds'])
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {kind: pool.submit(client.fetch, kind, now) for kind in enabled}
        for kind, future in futures.items():
            try:
                values = future.result()
                if not isinstance(values, list) or len(values) > 4000:
                    raise ActivityUnavailable('Tornado activity result is incomplete')
                for value in values:
                    if value.get('kind') != kind:
                        raise ActivityUnavailable('Tornado activity source type is inconsistent')
                    valid, expire = timestamp(value['valid']), timestamp(value['expire'])
                    if valid > now or expire <= now:
                        continue
                    geometry = shape(value['geometry'])
                    if kind == 'reports':
                        if now - valid > timedelta(seconds=settings['report_max_age_seconds']) or valid + quiet <= now or not aoi.covers(geometry):
                            continue
                        lon, lat = geometry.x, geometry.y
                        radius = settings['report_radius_km'] * 1000
                        ring = [Geod(ellps='WGS84').fwd(lon, lat, bearing, radius)[:2] for bearing in range(0, 360, 5)]
                        if max(point[0] for point in ring) - min(point[0] for point in ring) > 180:
                            continue
                        geometry = Polygon(ring)
                    overlap = unary_union(_area_parts(geometry.intersection(aoi)))
                    if overlap.is_empty or overlap.area <= 0:
                        continue
                    end = min(now, expire) + quiet if value['active'] else valid + quiet
                    signal = {**value, 'geojson': {'type': 'FeatureCollection', 'features': [
                        {'type': 'Feature', 'properties': {'hazard_type': 'tornado', 'signal_id': value['id']}, 'geometry': mapping(overlap)}]},
                        'quiet_until': iso(end)}
                    signal.pop('geometry', None)
                    (report_candidates if kind == 'reports' else signals).append(signal)
                statuses.append({'source': kind, 'state': 'ok', 'checked_at': iso(now)})
            except Exception as exc:
                statuses.append({'source': kind, 'state': 'unavailable', 'reason': str(exc)[:300], 'checked_at': iso(now)})
    if len({signal['id'] for signal in report_candidates}) >= settings['min_report_count']:
        signals.extend(report_candidates)
    grouped = {}
    for signal in signals:
        if signal['id'] not in grouped:
            grouped[signal['id']] = signal
            continue
        previous = grouped[signal['id']]
        geometry = unary_union([area_geometry(previous['geojson']), area_geometry(signal['geojson'])])
        previous['geojson']['features'][0]['geometry'] = mapping(geometry)
        previous['quiet_until'] = max(previous['quiet_until'], signal['quiet_until'])
        previous['expire'] = max(previous['expire'], signal['expire'])
    signals = list(grouped.values())
    if not signals:
        return {'state': 'clear' if any(item['state'] == 'ok' for item in statuses) else 'unavailable',
                'signals': [], 'matches': [], 'run_domain': {'type': 'FeatureCollection', 'features': []},
                'area_km2': 0, 'source_status': statuses,
                'reason': 'No fresh qualifying tornado activity intersects this area', 'will_spend': False}
    geometry = unary_union([shape(signal['geojson']['features'][0]['geometry']) for signal in signals])
    area, _ = Geod(ellps='WGS84').geometry_area_perimeter(geometry)
    return {'state': 'qualified', 'signals': signals, 'matches': [],
            'run_domain': {'type': 'FeatureCollection', 'features': [{'type': 'Feature', 'properties': {'hazard_type': 'tornado'}, 'geometry': mapping(geometry)}]},
            'area_km2': round(abs(area) / 1e6, 3), 'source_status': statuses,
            'reason': 'Fresh tornado activity intersects the configured area; only verified sources qualify', 'will_spend': False}
