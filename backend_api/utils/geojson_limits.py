"""
Shared GeoJSON size guards.

Upload size is bounded globally (Config.MAX_CONTENT_LENGTH, 100 MB) and the ZIP
extractors guard against zip-bombs, but a *valid* shapefile / KML / GeoJSON can
still parse into a huge or pathologically nested FeatureCollection. On the
single-worker deployment that is a memory/CPU DoS (a whole-process outage), so
we bound feature count, total coordinate count, and nesting depth after every
parser and before every persist/export.

Raises GeoJsonLimitError (a ValueError subclass) so callers/route handlers treat
an over-limit payload as a 400-class client error, not a 500.
"""
import os
import math

__all__ = ["GeoJsonLimitError", "validate_geojson_limits", "validate_domain_geojson"]


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


# Env-tunable ceilings. Defaults are generous for real SPC/tornado domains
# (thousands of polygon vertices) while still blocking pathological payloads.
MAX_GEOJSON_FEATURES = _env_int("MAX_GEOJSON_FEATURES", 50_000)
MAX_GEOJSON_COORDINATES = _env_int("MAX_GEOJSON_COORDINATES", 5_000_000)
MAX_GEOJSON_DEPTH = _env_int("MAX_GEOJSON_DEPTH", 12)


class GeoJsonLimitError(ValueError):
    """Raised when a GeoJSON payload exceeds a configured size/complexity cap."""


def _walk_coordinates(coords, depth, counter):
    """Recursively count coordinate positions while enforcing the depth cap.

    A position is a list/tuple whose first two entries are numbers
    ([lon, lat] or [lon, lat, alt]); anything else is a nested array of
    positions (LineString / Polygon / Multi*), walked one level deeper.
    """
    if depth > MAX_GEOJSON_DEPTH:
        raise GeoJsonLimitError(
            f"GeoJSON coordinate nesting exceeds the maximum depth of {MAX_GEOJSON_DEPTH}"
        )
    if isinstance(coords, (list, tuple)):
        if (
            len(coords) >= 2
            and isinstance(coords[0], (int, float))
            and isinstance(coords[1], (int, float))
        ):
            counter[0] += 1
            if counter[0] > MAX_GEOJSON_COORDINATES:
                raise GeoJsonLimitError(
                    f"GeoJSON exceeds the maximum of {MAX_GEOJSON_COORDINATES} coordinates"
                )
            return
        for item in coords:
            _walk_coordinates(item, depth + 1, counter)


def _walk_geometry(geom, counter, depth=0):
    if depth > MAX_GEOJSON_DEPTH:
        raise GeoJsonLimitError(f"GeoJSON geometry nesting exceeds the maximum depth of {MAX_GEOJSON_DEPTH}")
    if not isinstance(geom, dict):
        return
    if geom.get("type") == "GeometryCollection":
        geometries = geom.get("geometries")
        if isinstance(geometries, list):
            for sub in geometries:
                _walk_geometry(sub, counter, depth + 1)
        return
    _walk_coordinates(geom.get("coordinates"), 0, counter)


def validate_geojson_limits(geojson, context: str = ""):
    """Validate a parsed/received GeoJSON object against the size caps.

    Accepts a FeatureCollection, a single Feature, or a bare geometry. A no-op
    for non-dict input (callers validate shape separately). Returns the object
    unchanged so it can be used inline. Raises GeoJsonLimitError when a cap is
    exceeded.
    """
    if not isinstance(geojson, dict):
        return geojson

    where = f" ({context})" if context else ""
    counter = [0]

    features = geojson.get("features")
    if isinstance(features, list):
        if len(features) > MAX_GEOJSON_FEATURES:
            raise GeoJsonLimitError(
                f"Too many GeoJSON features{where}: {len(features)} "
                f"(max {MAX_GEOJSON_FEATURES})"
            )
        for feat in features:
            if isinstance(feat, dict):
                _walk_geometry(feat.get("geometry"), counter)
    elif geojson.get("type") == "Feature":
        _walk_geometry(geojson.get("geometry"), counter)
    else:
        # Bare geometry (has its own coordinates / geometries).
        _walk_geometry(geojson, counter)

    return geojson


def validate_domain_geojson(geojson, context="domain", *, allow_empty=False):
    """Reject malformed or invalid domains before they can broaden to a bbox.

    The general size guard deliberately accepts nullable export geometries;
    collection domains require finite WGS84 coordinates and usable geometry.
    """
    if not isinstance(geojson, dict) or geojson.get('type') != 'FeatureCollection':
        raise ValueError(f'{context} must be a GeoJSON FeatureCollection')
    crs = geojson.get('crs')
    if crs is not None:
        properties = crs.get('properties') if isinstance(crs, dict) else None
        name = str(properties.get('name', '')).lower() if isinstance(properties, dict) else ''
        if name not in ('epsg:4326', 'urn:ogc:def:crs:ogc:1.3:crs84', 'urn:ogc:def:crs:epsg::4326'):
            raise ValueError(f'{context} must use WGS84 longitude/latitude; reproject the GeoJSON before upload')
    features = geojson.get('features')
    if not isinstance(features, list) or (not features and not allow_empty):
        raise ValueError(f'{context} must contain a non-empty features array')
    validate_geojson_limits(geojson, context=context)

    def position(coords):
        if not isinstance(coords, (list, tuple)) or not 2 <= len(coords) <= 3:
            raise ValueError(f'{context} has an invalid coordinate position')
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in coords):
            raise ValueError(f'{context} coordinates must be finite numbers')
        if not -180 <= coords[0] <= 180 or not -90 <= coords[1] <= 90:
            raise ValueError(f'{context} coordinates must use WGS84 longitude/latitude')

    def line(coords, minimum, closed=False):
        if not isinstance(coords, (list, tuple)) or len(coords) < minimum:
            raise ValueError(f'{context} has too few geometry coordinates')
        for coord in coords:
            position(coord)
        if closed and coords[0] != coords[-1]:
            raise ValueError(f'{context} polygon rings must be closed')

    def geometry(geom):
        if not isinstance(geom, dict):
            raise ValueError(f'{context} features must have a geometry object')
        kind, coords = geom.get('type'), geom.get('coordinates')
        if kind == 'Point':
            position(coords)
        elif kind == 'LineString':
            line(coords, 2)
        elif kind == 'Polygon':
            if not isinstance(coords, (list, tuple)) or not coords:
                raise ValueError(f'{context} polygons must have rings')
            for ring in coords:
                line(ring, 4, closed=True)
        elif kind in ('MultiPoint', 'MultiLineString', 'MultiPolygon'):
            if not isinstance(coords, (list, tuple)) or not coords:
                raise ValueError(f'{context} has an empty multipart geometry')
            single = {'MultiPoint': 'Point', 'MultiLineString': 'LineString', 'MultiPolygon': 'Polygon'}[kind]
            for child in coords:
                geometry({'type': single, 'coordinates': child})
        elif kind == 'GeometryCollection':
            parts = geom.get('geometries')
            if not isinstance(parts, list) or not parts:
                raise ValueError(f'{context} has an empty GeometryCollection')
            for part in parts:
                geometry(part)
        else:
            raise ValueError(f'{context} has an unsupported geometry type')
        from shapely.geometry import shape
        try:
            parsed = shape(geom)
            if parsed.is_empty or not parsed.is_valid:
                raise ValueError(f'{context} contains invalid geometry')
        except Exception as exc:
            raise ValueError(f'{context} contains invalid geometry') from exc

    for feature in features:
        if not isinstance(feature, dict) or feature.get('type') != 'Feature':
            raise ValueError(f'{context} contains an invalid GeoJSON Feature')
        if feature.get('properties') is not None and not isinstance(feature.get('properties'), dict):
            raise ValueError(f'{context} feature properties must be an object or null')
        geometry(feature.get('geometry'))
    return geojson
