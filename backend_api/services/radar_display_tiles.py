"""Persistent, bounded display pyramids derived from immutable radar PNGs.

This is a display cache, not a meteorological render. Source colors and alpha
are sampled with nearest-neighbor affine transforms onto Leaflet's global
EPSG:3857 grid. A 512px tile uses the resolution of the *map* zoom, whose world
is 256 * 2**z pixels wide (not the alternative 512px XYZ zoom convention).
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import closing
from dataclasses import dataclass
import hashlib
import io
import json
import logging
import math
import os
from pathlib import Path
import queue
import sqlite3
import struct
import threading
import time
import uuid

from backend_api.utils.artifact_retention import artifact_retention_lock
from backend_api.utils.project_config import get_project_dir

logger = logging.getLogger(__name__)
VERSION = 'png-xyz-nearest-v2'
REFLECTIVITY_FLOORS = (10, 15, 20)
TILE_SIZE = 512
WORLD_METERS = 40075016.68557849
MAX_SOURCE_PIXELS = 8192 * 8192
MAX_QUEUE = 32
_pending = queue.Queue(maxsize=MAX_QUEUE)
_state_lock = threading.Lock()
_states = OrderedDict()
_hashes = OrderedDict()
_worker = None


class DisplayTileError(RuntimeError):
    def __init__(self, message, status=400, *, retryable=False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


@dataclass(frozen=True)
class Source:
    project: str
    loop_id: str
    frame: int
    field: str
    path: Path
    cache: Path
    identity: str
    sha256: str
    bounds: tuple
    projected: tuple
    width: int
    height: int
    max_zoom: int
    reflectivity_scale: dict | None
    filter_info: dict


def _weak_echo_metadata(manifest, field='reflectivity'):
    """Cheap eligibility check; the native palette is imported in the worker."""
    info = {'supported': False, 'options': list(REFLECTIVITY_FLOORS)}
    if field != 'reflectivity':
        return None, {**info, 'unsupported_reason': 'A dBZ floor applies only to reflectivity.'}
    meta = (manifest.get('field_meta') or {}).get('reflectivity') or {}
    try:
        if not isinstance(meta, dict) or meta.get('units') != 'dBZ':
            raise ValueError()
        if any(meta.get(key, 'NWSRef') != 'NWSRef' for key in ('cmap', 'colormap')):
            raise ValueError()
        lo, hi = float(meta['vmin']), float(meta['vmax'])
        levels = [float(value) for value in meta['color_levels']]
        bins = len(levels) - 1
        if bins not in (24, 256) or not all(math.isfinite(value) for value in [lo, hi, *levels]) or lo >= hi:
            raise ValueError()
        if any(not math.isclose(value, lo + (hi-lo)*index/bins, rel_tol=0, abs_tol=1e-8)
               for index, value in enumerate(levels)):
            raise ValueError()
        # Legacy analysis PNGs used the unresampled 24-bin palette. Bin count,
        # not the current meaning of the quality name, determines decoding.
        scale = {'vmin': lo, 'vmax': hi, 'levels': levels,
                 'quality': 'preview' if bins == 24 else 'analysis', 'cmap': 'NWSRef'}
        return scale, {**info, 'supported': True}
    except (KeyError, TypeError, ValueError, OverflowError):
        return None, {**info, 'unsupported_reason': 'The saved image has no verified native NWSRef bin metadata.'}


def descriptor(project_key, manifest):
    """HTTP-only augmentation; never persist this in source/export manifests."""
    identifier = manifest['loop_id']
    root = f'/api/radar/{project_key}'
    return {'version': VERSION, 'scheme': 'leaflet-mercator', 'tile_size': TILE_SIZE,
            'min_zoom': 0, 'bounds': manifest.get('bounds'), 'resampling': 'nearest',
            'source': 'immutable_rendered_png', 'weak_echo_filter': _weak_echo_metadata(manifest)[1],
            'prepare_url_template': f'{root}/display/{identifier}/{{frame}}/{{field}}',
            'url_template': f'{root}/tile/{identifier}/{{frame}}/{{field}}/{{z}}/{{x}}/{{y}}.png?v={VERSION}'}


def _projected_bounds(bounds):
    try:
        (south, west), (north, east) = bounds
        values = [float(value) for value in (south, west, north, east)]
        south, west, north, east = values
        if not all(math.isfinite(value) for value in values) or not (-85.05112878 <= south < north <= 85.05112878 and -180 <= west < east <= 180):
            raise ValueError()
    except (TypeError, ValueError):
        raise DisplayTileError('Radar image has invalid Web Mercator bounds') from None
    radius = WORLD_METERS / (2 * math.pi)
    mercator_y = lambda lat: radius * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))
    return (radius * math.radians(west), mercator_y(south), radius * math.radians(east), mercator_y(north))


def _sha(path):
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    with _state_lock:
        if key in _hashes:
            _hashes.move_to_end(key)
            return _hashes[key]
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    value = digest.hexdigest()
    with _state_lock:
        _hashes[key] = value
        while len(_hashes) > 512:
            _hashes.popitem(last=False)
    return value


def _source(project_key, loop_id, frame, field):
    from backend_api.services.radar_service import RadarService
    RadarService._validate_loop_id(loop_id)
    if isinstance(frame, bool) or not isinstance(frame, int) or frame < 0:
        raise DisplayTileError('Invalid radar frame')
    if field not in ('reflectivity', 'velocity', 'cc', 'zdr'):
        raise DisplayTileError('Invalid radar field')
    with artifact_retention_lock(project_key):
        base = RadarService._loops_dir(project_key) / loop_id
        if base.is_symlink() or (base / 'manifest.json').is_symlink():
            raise DisplayTileError('Radar loop not found', 404)
        manifest = RadarService._read_json(base / 'manifest.json')
        if not manifest:
            raise DisplayTileError('Radar loop not found', 404)
        frames = manifest.get('frames') or []
        if frame >= len(frames):
            raise DisplayTileError('Radar frame not found', 404)
        asset = (frames[frame].get('pngs') or {}).get(field)
        if not asset:
            raise DisplayTileError('Radar product is unavailable for this frame', 404)
        path = RadarService.asset_path(project_key, loop_id, asset)
        if path is None or (base / asset).is_symlink() or (base / asset).parent.is_symlink():
            raise DisplayTileError('Radar source image not found', 404)
        projected = _projected_bounds(manifest.get('bounds'))
        with path.open('rb') as image:
            header = image.read(24)
        if len(header) != 24 or header[:8] != b'\x89PNG\r\n\x1a\n' or header[12:16] != b'IHDR':
            raise DisplayTileError('Radar source is not a valid PNG', 422)
        width, height = struct.unpack('>II', header[16:24])
        if not width or not height or width * height > MAX_SOURCE_PIXELS or max(width, height) > 8192:
            raise DisplayTileError('Radar source dimensions exceed the display cache limit', 422)
        sha = _sha(path)
        scale, filter_info = _weak_echo_metadata(manifest, field)
        identity = hashlib.sha256(json.dumps([VERSION, sha, projected, width, height, scale, filter_info], separators=(',', ':')).encode()).hexdigest()
        derived = base / 'derived'
        cache_dir = derived / 'display'
        if derived.is_symlink() or cache_dir.is_symlink():
            raise DisplayTileError('Invalid radar display cache path', 422)
        cache = cache_dir / f'{frame:03d}_{field}.sqlite3'
        if cache.is_symlink():
            raise DisplayTileError('Invalid radar display cache path', 422)
        mpp = max((projected[2] - projected[0]) / width, (projected[3] - projected[1]) / height)
        maximum = max(0, min(22, math.floor(math.log2(WORLD_METERS / (256 * mpp)) + 1e-9)))
        return Source(project_key, loop_id, frame, field, path, cache, identity, sha,
                      tuple(tuple(value) for value in manifest['bounds']), projected, width, height, maximum, scale, filter_info)


def _connect(path):
    return sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)


def _ready(source):
    if not source.cache.is_file() or source.cache.is_symlink():
        return False
    try:
        with closing(_connect(source.cache)) as connection:
            row = connection.execute("SELECT value FROM metadata WHERE key='identity'").fetchone()
            return row is not None and row[0] == source.identity
    except (sqlite3.Error, OSError):
        return False


def _result(source, status, filter_info=None):
    return {**descriptor(source.project, {'loop_id': source.loop_id, 'bounds': source.bounds}),
            'status': status, 'frame': source.frame, 'field': source.field,
            'max_native_zoom': source.max_zoom, 'source_width': source.width,
            'source_height': source.height, 'source_sha256': source.sha256,
            'weak_echo_filter': source.filter_info if filter_info is None else filter_info}


def _stored_filter_info(source):
    try:
        with closing(_connect(source.cache)) as connection:
            row = connection.execute("SELECT value FROM metadata WHERE key='descriptor'").fetchone()
            return json.loads(row[0])['weak_echo_filter']
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError):
        return {'supported': False, 'options': list(REFLECTIVITY_FLOORS),
                'unsupported_reason': 'The display cache has no verified filter metadata.'}


def _key(source):
    return (str(source.cache), source.identity)


def _set_state(source, status, error=None):
    with _state_lock:
        _states[_key(source)] = (status, time.monotonic(), error)
        _states.move_to_end(_key(source))
        # Queued/building states cannot be evicted and admitted twice.
        for key in list(_states):
            if len(_states) <= 512:
                break
            if _states[key][0] not in ('queued', 'building'):
                _states.pop(key)


def _run_worker():
    while True:
        source = _pending.get()
        try:
            from backend_api.services.streaming_lifecycle import shutting_down
            if shutting_down():
                _set_state(source, 'failed', 'Application is restarting; retry display preparation shortly.')
                continue
            _set_state(source, 'building')
            build(source)
            _set_state(source, 'ready')
        except Exception as error:
            logger.warning('Radar display cache failed for %s/%s/%s/%s: %s', source.project, source.loop_id, source.frame, source.field, type(error).__name__)
            _set_state(source, 'failed', 'Radar display cache could not be prepared. Retry shortly.')
        finally:
            _pending.task_done()


def prepare(project_key, loop_id, frame, field):
    """Admit one idempotent background build; a request never bakes PNGs."""
    global _worker
    source = _source(project_key, loop_id, frame, field)
    if _ready(source):
        return _result(source, 'ready', _stored_filter_info(source)), 200
    from backend_api.services.streaming_lifecycle import shutting_down
    if shutting_down():
        raise DisplayTileError('Application is restarting; retry display preparation shortly', 503, retryable=True)
    with _state_lock:
        state = _states.get(_key(source))
        if state and state[0] in ('queued', 'building'):
            return _result(source, state[0]), 202
        if state and state[0] == 'failed' and time.monotonic() - state[1] < 5:
            raise DisplayTileError(state[2], 503)
        if _pending.full():
            raise DisplayTileError('Radar display preparation is busy; retry shortly', 503, retryable=True)
        _states[_key(source)] = ('queued', time.monotonic(), None)
        _pending.put_nowait(source)
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_run_worker, name='radar-display-cache', daemon=True)
            _worker.start()
    return _result(source, 'queued'), 202


def _tile_ranges(source, zoom):
    resolution = WORLD_METERS / (256 * 2 ** zoom)
    span = resolution * TILE_SIZE
    count = math.ceil(256 * 2 ** zoom / TILE_SIZE)
    west, south, east, north = source.projected
    half = WORLD_METERS / 2
    # Inverting latitude on a tile edge accumulates a few floating-point ULPs.
    # Snap only numeric roundoff, avoiding a transparent neighboring tile.
    def edge(value):
        rounded = round(value)
        return rounded if abs(value - rounded) <= 16 * math.ulp(value) else value
    first_x = max(0, math.floor(edge((west + half) / span)))
    last_x = min(count - 1, math.ceil(edge((east + half) / span)) - 1)
    first_y = max(0, math.floor(edge((half - north) / span)))
    last_y = min(count - 1, math.ceil(edge((half - south) / span)) - 1)
    return range(first_x, last_x + 1), range(first_y, last_y + 1), resolution


def _reflectivity_lookup(scale):
    """Maximum possible physical bin upper edge for each exact native RGB.

    Repeated palette colors retain the strongest interpretation, including the
    under/over colors. Quantization can round or truncate between native PNG
    versions; admitting both is conservative. Unmatched or translucent pixels
    are preserved. No hue/category heuristic is used.
    """
    import numpy as np
    from backend_services.nexrad.render import color_scale
    cmap, norm, native_levels = color_scale('reflectivity', vmin=scale['vmin'], vmax=scale['vmax'], quality=scale['quality'])
    levels = np.asarray(scale['levels'])
    if len(native_levels) != len(levels) or not np.allclose(native_levels, levels, rtol=0, atol=1e-8):
        raise ValueError('Native reflectivity bin metadata does not match')
    values = np.concatenate(([levels[0]-1], (levels[:-1]+levels[1:])/2, [levels[-1]+1]))
    upper = np.concatenate(([levels[0]], levels[1:], [np.inf]))
    colors = np.clip(cmap(norm(values))[:, :3], 0, 1)*255
    possible = {}
    for encoding in (colors.astype(np.uint8), np.floor(colors+.5).astype(np.uint8)):
        for rgb, limit in zip(encoding, upper):
            code = int(rgb[0]) << 16 | int(rgb[1]) << 8 | int(rgb[2])
            possible[code] = max(possible.get(code, -math.inf), float(limit))
    codes = np.array(sorted(possible), dtype=np.uint32)
    return codes, np.array([possible[int(code)] for code in codes], dtype=float)


def _encode_tile(image):
    if image.getchannel('A').getbbox() is None:
        return None
    with io.BytesIO() as encoded:
        image.save(encoded, format='PNG', compress_level=3)
        return encoded.getvalue()


def _filtered_variants(image, lookup, raw):
    """At most one 512px RGBA copy/mask at a time, never full-source masks."""
    import numpy as np
    from PIL import Image
    if raw is None:
        return {floor: None for floor in REFLECTIVITY_FLOORS}
    pixels = np.asarray(image)
    packed = ((pixels[:, :, 0].astype(np.uint32) << 16)
              | (pixels[:, :, 1].astype(np.uint32) << 8) | pixels[:, :, 2])
    codes, limits = lookup
    indices = np.searchsorted(codes, packed)
    bounded = np.minimum(indices, len(codes)-1)
    known = (indices < len(codes)) & (codes[bounded] == packed) & (pixels[:, :, 3] == 255)
    upper = np.full(packed.shape, np.inf)
    upper[known] = limits[bounded[known]]
    variants = {}
    for floor in REFLECTIVITY_FLOORS:
        hidden = upper <= floor
        if not hidden.any():
            variants[floor] = raw
            continue
        filtered = pixels.copy()
        filtered[hidden] = 0
        with Image.fromarray(filtered) as variant:
            variants[floor] = _encode_tile(variant)
    return variants


def build(source):
    """Bake one source with bounded memory and atomic, durable publication.

    Source descriptors are server-created. Open the immutable PNG under the
    retention lock, then release it during decoding/tiling. An open file remains
    readable if retention deletes the loop. Publication rechecks existence and
    identity, so a completed background cache cannot resurrect a deleted loop.
    """
    from PIL import Image
    from backend_api.services.tweet_storage import timed_flock
    temporary = None
    with artifact_retention_lock(source.project):
        current = _source(source.project, source.loop_id, source.frame, source.field)
        if current.identity != source.identity:
            raise DisplayTileError('Radar source changed during display preparation', 409)
        source.cache.parent.mkdir(parents=True, exist_ok=True)
        image_file = source.path.open('rb')
    try:
        # The per-source OS lock also serializes another process/restart that
        # observed the same cache miss. The queue serializes this deployment.
        with timed_flock(source.cache.with_suffix('.lock'), timeout=120):
            if _ready(source):
                return _result(source, 'ready', _stored_filter_info(source))
            # A killed worker may leave a partial database/journal. Holding
            # this source's OS lock makes those obsolete files safe to remove.
            for orphan in source.cache.parent.glob(source.cache.name + '.building-*'):
                orphan.unlink(missing_ok=True)
            temporary = source.cache.with_name(source.cache.name + '.building-' + uuid.uuid4().hex)
            lookup, filter_info = None, source.filter_info
            if source.reflectivity_scale:
                try:
                    lookup = _reflectivity_lookup(source.reflectivity_scale)
                except Exception as error:
                    logger.warning('Reflectivity display filter unavailable: %s', type(error).__name__)
                    filter_info = {'supported': False, 'options': list(REFLECTIVITY_FLOORS),
                                   'unsupported_reason': 'The native reflectivity palette could not be verified; full display is available.'}
            with Image.open(image_file) as original:
                original.load()
                image = original.convert('RGBA') if original.mode != 'RGBA' else original
                try:
                    with closing(sqlite3.connect(temporary)) as connection:
                        connection.execute('PRAGMA journal_mode=DELETE')
                        connection.execute('PRAGMA synchronous=FULL')
                        connection.execute('CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL)')
                        connection.execute('CREATE TABLE tiles(z INTEGER,x INTEGER,y INTEGER,data BLOB,PRIMARY KEY(z,x,y)) WITHOUT ROWID')
                        connection.execute('CREATE TABLE filtered_tiles(z INTEGER,x INTEGER,y INTEGER,min_dbz INTEGER,data BLOB,PRIMARY KEY(z,x,y,min_dbz)) WITHOUT ROWID')
                        west, south, east, north = source.projected
                        for zoom in range(source.max_zoom + 1):
                            xs, ys, resolution = _tile_ranges(source, zoom)
                            scale_x = resolution * source.width / (east - west)
                            scale_y = resolution * source.height / (north - south)
                            for y in ys:
                                for x in xs:
                                    offset_x = (x * TILE_SIZE * resolution - WORLD_METERS / 2 - west) * source.width / (east - west)
                                    offset_y = (north - WORLD_METERS / 2 + y * TILE_SIZE * resolution) * source.height / (north - south)
                                    tile = image.transform((TILE_SIZE, TILE_SIZE), Image.Transform.AFFINE,
                                                           (scale_x, 0, offset_x, 0, scale_y, offset_y),
                                                           resample=Image.Resampling.NEAREST, fillcolor=(0, 0, 0, 0))
                                    try:
                                        data = _encode_tile(tile)
                                        connection.execute('INSERT INTO tiles VALUES(?,?,?,?)', (zoom, x, y, data))
                                        if lookup is not None:
                                            connection.executemany('INSERT INTO filtered_tiles VALUES(?,?,?,?,?)',
                                                [(zoom, x, y, floor, value) for floor, value in _filtered_variants(tile, lookup, data).items()])
                                    finally:
                                        tile.close()
                            connection.commit()
                        connection.executemany('INSERT INTO metadata VALUES(?,?)', [
                            ('identity', source.identity), ('source_sha256', source.sha256),
                            ('descriptor', json.dumps(_result(source, 'ready', filter_info)))])
                        connection.commit()
                finally:
                    if image is not original:
                        image.close()
            with artifact_retention_lock(source.project):
                current = _source(source.project, source.loop_id, source.frame, source.field)
                if current.identity != source.identity or not source.cache.parent.is_dir():
                    raise DisplayTileError('Radar source changed during display preparation', 409)
                os.replace(temporary, source.cache)
                temporary = None
            return _result(source, 'ready', filter_info)
    finally:
        image_file.close()
        if temporary is not None:
            temporary.unlink(missing_ok=True)


_transparent = None


def tile(project_key, loop_id, frame, field, zoom, x, y, *, min_dbz=0):
    """Read exactly one persisted tile. Missing evidence is never transparent."""
    global _transparent
    if isinstance(min_dbz, bool) or min_dbz not in (0, *REFLECTIVITY_FLOORS):
        raise DisplayTileError('min_dbz must be 0, 10, 15 or 20')
    source = _source(project_key, loop_id, frame, field)
    if not (0 <= zoom <= source.max_zoom):
        raise DisplayTileError('Radar tile level not found', 404)
    count = math.ceil(256 * 2 ** zoom / TILE_SIZE)
    if not (0 <= x < count and 0 <= y < count) or not _ready(source):
        raise DisplayTileError('Radar display tile not found', 404)
    try:
        with closing(_connect(source.cache)) as connection:
            if min_dbz and field == 'reflectivity':
                info = _stored_filter_info(source)
                if not info.get('supported'):
                    raise DisplayTileError(info.get('unsupported_reason') or 'Reflectivity filtering is unavailable for this saved image', 422)
                row = connection.execute('SELECT data FROM filtered_tiles WHERE z=? AND x=? AND y=? AND min_dbz=?', (zoom, x, y, min_dbz)).fetchone()
            else:
                row = connection.execute('SELECT data FROM tiles WHERE z=? AND x=? AND y=?', (zoom, x, y)).fetchone()
    except (sqlite3.Error, OSError):
        raise DisplayTileError('Radar display cache is unavailable', 503) from None
    if row is None:
        raise DisplayTileError('Radar display tile not found', 404)
    if row[0] is not None:
        return row[0]
    if _transparent is None:
        from PIL import Image
        with Image.new('RGBA', (TILE_SIZE, TILE_SIZE)) as image, io.BytesIO() as encoded:
            image.save(encoded, format='PNG')
            _transparent = encoded.getvalue()
    return _transparent
