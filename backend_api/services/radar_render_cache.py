"""Reuse immutable native radar renders without repeating archive/CPU work.

Display tiles are derivatives and do not change RENDER_VERSION. There is no
TTL: a completed loop stays reusable while its evidence remains retained.
Request fields are checked as a subset rather than included in the identity.
"""
from collections import OrderedDict
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import threading
import weakref

from backend_api.utils.artifact_retention import retention_guard
from backend_api.utils.domain_revision import domain_signature
from backend_api.utils.project_config import get_project_dir, sanitize_project_key
from backend_services.nexrad.fields import ALL_FIELDS, FIELD_SPECS, normalize_fields

RENDER_VERSION = 'native-polar-hd-v1'
_LEGACY_RENDER_VERSION = 'native-polar-hd-v1'
_LOOP_ID = re.compile(r'rad_\d{8}T\d{6}_[a-f0-9]{6}')
_ASSET = re.compile(r'(frames|legends)/[A-Za-z0-9_.-]+\.png')
_MAX_JSON_BYTES = 8 * 1024 * 1024
_PNG_CACHE_LIMIT = 4096
_png_cache = OrderedDict()
_png_guard = threading.Lock()
_gates = weakref.WeakValueDictionary()
_gate_guard = threading.Lock()


class _RequestGate:
    def __init__(self):
        self.lock = threading.RLock()


@contextmanager
def request_lock(project_key):
    """Hold across cache lookup, active-job lookup and native-job admission.

    A strong local reference keeps the same gate alive for waiting threads;
    completed requests do not leave an unbounded project-lock registry.
    """
    key = sanitize_project_key(project_key)
    with _gate_guard:
        gate = _gates.get(key)
        if gate is None:
            gate = _RequestGate()
            _gates[key] = gate
    with gate.lock:
        yield


def _utc(value):
    if not isinstance(value, datetime):
        if not isinstance(value, str) or not value.strip():
            raise ValueError('A resolved radar event window is required')
        value = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


def _fingerprint(identity):
    return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(',', ':'),
                                     allow_nan=False).encode()).hexdigest()


def _positive_int(value):
    if isinstance(value, bool) or int(value) != float(value) or int(value) < 1:
        raise ValueError('Radar frame limits must be positive integers')
    return int(value)


def build_render_request(project_key, *, site=None, start=None, end=None, fields=None,
                         tilt=0.5, quality='preview', max_frames=None):
    """Build the server-authoritative native identity; no network or writes."""
    from backend_api.services.domain_service import DomainService
    from backend_api.services.radar_service import RadarService, MAX_RADAR_FRAMES, RADAR_PAD_FRAC
    from backend_services.nexrad import render

    project = get_project_dir(project_key)
    if not (project/'manifest.json').is_file():
        raise FileNotFoundError('Project not found')
    if not DomainService.domain_has_execution(DomainService.get_domain(project_key)):
        raise ValueError('Execute a domain before requesting radar')
    signature = domain_signature(project_key)
    first, last, _ = RadarService._resolve_window(project_key, start, end)
    if domain_signature(project_key) != signature:
        raise ValueError('The domain changed while preparing radar; retry the request')
    if quality not in render.QUALITY_PIXELS:
        raise ValueError('Unknown radar quality')
    if isinstance(tilt, bool):
        raise ValueError('Invalid radar tilt')
    angle = float(tilt)
    if not math.isfinite(angle) or not 0 <= angle <= 20:
        raise ValueError('Invalid radar tilt')
    if site is not None and not isinstance(site, str):
        raise ValueError('Invalid radar site')
    station = site.strip().upper() if site else None
    if station and not re.fullmatch(r'[A-Z0-9]{4}', station):
        raise ValueError('Invalid radar site')
    requested = _positive_int(MAX_RADAR_FRAMES if max_frames is None else max_frames)
    if requested > MAX_RADAR_FRAMES:
        raise ValueError('Radar frame limit exceeds the server maximum')
    # The service owns policy caps. A changed cap must not invalidate a proven
    # all-available completed window, but must never disguise sampled output.
    from backend_api.services import radar_service
    quality_cap = getattr(radar_service, 'MAXIMUM_QUALITY_MAX_FRAMES', MAX_RADAR_FRAMES) if quality == 'maximum' else MAX_RADAR_FRAMES
    effective = min(requested, MAX_RADAR_FRAMES, quality_cap or MAX_RADAR_FRAMES)
    padding = float(RADAR_PAD_FRAC)
    if not math.isfinite(padding) or padding < 0:
        raise ValueError('Invalid radar context padding')
    identity = {
        'project_key': project_key, 'domain_signature': signature,
        'window': {'start': _utc(first), 'end': _utc(last)},
        'site': station, 'tilt': angle or 0.0, 'quality': quality,
        'target_pixels': int(render.QUALITY_PIXELS[quality]), 'render_version': RENDER_VERSION,
        'frame_cap': {'requested': requested, 'effective': effective},
        'pad_fraction': padding, 'dealias_velocity': bool(render.DEALIAS_VELOCITY),
    }
    return {'fingerprint': _fingerprint(identity), 'identity': identity,
            'fields': normalize_fields(fields)}


def _request(request):
    identity = request['identity']
    if request.get('fingerprint') != _fingerprint(identity) or identity.get('render_version') != RENDER_VERSION:
        raise ValueError('Invalid native radar request fingerprint')
    fields = request.get('fields')
    if not isinstance(fields, list) or not fields or set(fields) - set(ALL_FIELDS):
        raise ValueError('Invalid native radar request fields')
    return identity, set(fields)


def _json(path):
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > _MAX_JSON_BYTES:
            return None
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def _png(path, *, pixels=None):
    """CRC-check once per immutable file version; never decompress an 8K frame."""
    try:
        if path.is_symlink() or path.parent.is_symlink():
            return False
        info = path.stat()
        if not path.is_file() or not 50 <= info.st_size <= 512 * 1024 * 1024:
            return False
        key = (str(path), info.st_dev, info.st_ino, info.st_size,
               info.st_mtime_ns, info.st_ctime_ns, pixels)
        with _png_guard:
            if key in _png_cache:
                value = _png_cache.pop(key)
                _png_cache[key] = value
                return value
        from PIL import Image
        with Image.open(path) as image:
            size = image.size
            valid = (image.format == 'PNG' and min(size) > 0 and max(size) <= 8192
                     and (pixels is None or max(size) == pixels))
            if valid:
                image.verify()
        with _png_guard:
            _png_cache[key] = valid
            while len(_png_cache) > _PNG_CACHE_LIMIT:
                _png_cache.popitem(last=False)
        return valid
    except (OSError, ValueError, SyntaxError):
        return False


def _asset(directory, relative, *, pixels=None):
    if not isinstance(relative, str) or not _ASSET.fullmatch(relative):
        return False
    target = directory/relative
    if directory.is_symlink() or target.parent.is_symlink() or target.is_symlink():
        return False
    return _png(target, pixels=pixels)


def _full_window(manifest):
    count = manifest.get('frame_count')
    return (isinstance(count, int) and not isinstance(count, bool) and count > 0
            and all(isinstance(manifest.get(key), int) and not isinstance(manifest.get(key), bool)
                    for key in ('frames_available', 'frames_attempted', 'frames_failed'))
            and manifest.get('frames_available') == manifest.get('frames_attempted') == count
            and manifest.get('frames_failed') == 0 and manifest.get('incomplete') is False
            and manifest.get('truncated') is False)


def _compatible(candidate, wanted, manifest=None):
    if _fingerprint(candidate) == _fingerprint(wanted):
        return True
    if _fingerprint({key:value for key,value in candidate.items() if key != 'frame_cap'}) != _fingerprint({
            key:value for key,value in wanted.items() if key != 'frame_cap'}):
        return False
    if manifest is None or not _full_window(manifest):
        return False
    count = manifest['frame_count']
    return (wanted['frame_cap']['requested'] >= count
            and wanted['frame_cap']['effective'] >= count)


def _saved_identity(container):
    identity = container.get('render_request')
    if not isinstance(identity, dict) or identity.get('render_version') != RENDER_VERSION:
        return None
    checksum = container.get('request_fingerprint')
    if checksum is not None and checksum != _fingerprint(identity):
        return None
    if container.get('render_version', RENDER_VERSION) != RENDER_VERSION:
        return None
    return identity


def _job_request(project_key, job):
    config = job.get('config') or {}
    if not isinstance(config, dict):
        return None
    identity = _saved_identity(config)
    if identity is not None:
        return identity, normalize_fields(config.get('fields'))
    if any(key in config for key in ('render_request', 'request_fingerprint', 'render_version')):
        return None
    # Native HD v1 is the only unstamped historical algorithm we can prove
    # from its pixel/color/gate metadata. Future native versions must stamp it.
    if RENDER_VERSION != _LEGACY_RENDER_VERSION:
        return None
    if config.get('domain_signature') != domain_signature(project_key):
        return None
    try:
        request = build_render_request(project_key, **{key:config.get(key) for key in (
            'site','start','end','fields','tilt','quality','max_frames') if key in config})
        return request['identity'], request['fields']
    except (ValueError, TypeError, OSError, OverflowError):
        return None


def find_matching_active_job(request, jobs):
    """Return an identical in-flight native request, including a field subset.

    Cancellation/draining terminal jobs remain the caller's ordinary 409
    conflict; they must not masquerade as a reusable render in progress.
    """
    wanted, fields = _request(request)
    if domain_signature(wanted['project_key']) != wanted['domain_signature']:
        return None
    for job in jobs:
        if (not isinstance(job, dict) or job.get('project_key') != wanted['project_key'] or job.get('type') != 'radar_render'
                or job.get('status') not in ('pending','queued','running') or job.get('cancel_requested')):
            continue
        try:
            value = _job_request(wanted['project_key'], job)
        except (KeyError, TypeError, ValueError, OSError, OverflowError):
            continue
        if value and _compatible(value[0], wanted) and fields <= set(value[1]):
            return job
    return None


def _completed_provenance(project_key, directory, manifest, wanted, jobs):
    identity = _saved_identity(manifest)
    if identity is not None:
        return identity if _compatible(identity, wanted, manifest) else None
    if any(key in manifest for key in ('render_request', 'request_fingerprint', 'render_version')):
        return None
    for job in jobs:
        result = job.get('result') or {}
        if (job.get('status') != 'completed' or job.get('type') != 'radar_render'
                or job.get('project_key') != project_key
                or not isinstance(result, dict) or result.get('loop_id') != directory.name):
            continue
        try:
            value = _job_request(project_key, job)
        except (KeyError, TypeError, ValueError, OSError, OverflowError):
            continue
        if value is None:
            continue
        identity = deepcopy(value[0])
        limit = manifest.get('frame_limit')
        if isinstance(limit, dict):
            try:
                requested = _positive_int(limit['requested'])
                effective = _positive_int(limit['effective'])
                if requested != identity['frame_cap']['requested'] or effective > requested:
                    continue
                identity['frame_cap'] = {'requested':requested, 'effective':effective}
            except (KeyError, ValueError, TypeError, OverflowError):
                continue
        if _compatible(identity, wanted, manifest):
            return identity
    return None


def _valid_loop(directory, manifest, wanted, fields, provenance):
    try:
        if (manifest.get('loop_id') != directory.name or manifest.get('project_key') != wanted['project_key']
                or manifest.get('quality') != wanted['quality'] or manifest.get('render_px') != wanted['target_pixels']
                or float(manifest.get('tilt')) != wanted['tilt'] or float(manifest.get('pad_frac')) != wanted['pad_fraction']
                or manifest.get('incomplete') is not False or manifest.get('frames_failed') != 0):
            return False
        window = manifest.get('window') or {}
        if {_key:_utc(window[_key]) for _key in ('start','end')} != wanted['window']:
            return False
        site = manifest.get('site')
        if not isinstance(site, str) or not re.fullmatch(r'[A-Z0-9]{4}', site) or wanted['site'] not in (None, site):
            return False
        frames = manifest.get('frames')
        if (not isinstance(frames, list) or not frames or isinstance(manifest.get('frame_count'), bool)
                or manifest.get('frame_count') != len(frames)):
            return False
        if len(frames) > min(provenance['frame_cap']['effective'], wanted['frame_cap']['effective']):
            return False
        if manifest.get('frames_attempted') != len(frames):
            return False
        if not fields <= set(manifest.get('fields') or []):
            return False
        rendering = manifest.get('rendering') or {}
        bins = 24 if wanted['quality'] == 'preview' else 256
        if (rendering.get('gate_rendering') != 'native_polar_gate_edges'
                or rendering.get('spatial_interpolation') != 'none' or rendering.get('color_bins') != bins):
            return False
        if wanted['quality'] != 'preview' and rendering.get('extent_basis') != 'padded_domain_intersection_full_station_coverage':
            return False
        meta = manifest.get('field_meta') or {}
        for field in fields:
            spec, value = FIELD_SPECS[field], meta[field]
            if not isinstance(value, dict):
                return False
            levels = value.get('color_levels') or []
            if len(levels) != bins+1 or any(not math.isclose(float(level), spec['vmin']+(spec['vmax']-spec['vmin'])*i/bins,
                                                           rel_tol=0, abs_tol=1e-8) for i,level in enumerate(levels)):
                return False
            if not _asset(directory, value.get('legend')):
                return False
        source = manifest.get('source') or {}
        if source.get('product') != 'NEXRAD Level II':
            return False
        from urllib.parse import urlparse
        from backend_services.nexrad.client import ALLOWED_HOSTS, _parse_key_time
        address = urlparse(source.get('bucket') or '')
        if address.scheme != 'https' or address.hostname not in ALLOWED_HOSTS:
            return False
        keys = source.get('keys')
        if not isinstance(keys, list) or len(keys) != len(frames) or len(set(keys)) != len(keys):
            return False
        for index,(frame,key) in enumerate(zip(frames, keys)):
            if not isinstance(frame, dict):
                return False
            if frame.get('index') != index or not fields <= set(frame.get('pngs') or {}):
                return False
            if not isinstance(key, str) or not re.fullmatch(r'\d{4}/\d{2}/\d{2}/'+site+'/'+site+r'\d{8}_\d{6}_V06(?:\.gz)?', key):
                return False
            stamp = _parse_key_time(key)
            if (stamp is None or _utc(frame.get('time_utc')) != _utc(stamp)
                    or not key.startswith(stamp.strftime('%Y/%m/%d/')+site+'/')
                    or not datetime.fromisoformat(wanted['window']['start'].replace('Z','+00:00')) <= stamp
                    <= datetime.fromisoformat(wanted['window']['end'].replace('Z','+00:00'))):
                return False
            for field in fields:
                if not _asset(directory, frame['pngs'][field], pixels=wanted['target_pixels']):
                    return False
                processing = (frame.get('processing_by_field') or {})[field]
                if processing.get('spatial_interpolation') != 'none' or float(processing.get('requested_tilt')) != wanted['tilt']:
                    return False
                if field == 'velocity':
                    modes = ('dealiased','raw_fallback') if wanted['dealias_velocity'] else ('raw',)
                    if processing.get('mode') not in modes:
                        return False
        return True
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return False


@retention_guard(read_kind='radar_loop', result_key='loop_id')
def find_reusable_loop(project_key, request, *, force_refresh=False):
    """Find retained completed native output without index/history mutations.

    New manifests carry render_request. Earlier HD artifacts require the
    completed owning job's exact domain signature and native-pixel proof.
    """
    if not isinstance(force_refresh, bool):
        raise ValueError('force_refresh must be a boolean')
    if force_refresh:
        return None
    wanted, fields = _request(request)
    if wanted['project_key'] != project_key:
        raise ValueError('Radar request belongs to a different project')
    project = get_project_dir(project_key)
    if not (project/'manifest.json').is_file() or domain_signature(project_key) != wanted['domain_signature']:
        return None
    loops = project/'radar/loops'
    if not loops.is_dir() or loops.is_symlink():
        return None
    jobs = [value for path in (project/'jobs').glob('job_*.json') if (value := _json(path)) is not None]
    for directory in sorted(loops.iterdir(), key=lambda path:path.name, reverse=True):
        if not _LOOP_ID.fullmatch(directory.name) or directory.is_symlink() or not directory.is_dir():
            continue
        candidate = _json(directory/'manifest.json')
        if candidate is None:
            continue
        try:
            provenance = _completed_provenance(project_key, directory, candidate, wanted, jobs)
            if (provenance and _valid_loop(directory, candidate, wanted, fields, provenance)
                    and domain_signature(project_key) == wanted['domain_signature']):
                return candidate
        except (KeyError, TypeError, ValueError, OSError, OverflowError):
            continue
    return None
