"""
Server-authoritative domain bounds resolution.

The polling and streaming routes both need to derive a project's
collection bounds from its stored executed domain rather than trusting
client-supplied values. Centralizing the helpers here keeps both code
paths in agreement and prevents the streaming route from accidentally
violating the server-authoritative domain invariant.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from shapely.geometry import shape
from shapely.ops import unary_union
from shapely.prepared import prep

logger = logging.getLogger(__name__)


def compute_bounds_from_geojson(geojson: Any) -> Optional[Dict[str, float]]:
    """
    Compute west/east/south/north bounds from a GeoJSON FeatureCollection.

    Returns None when the input is not a usable FeatureCollection or contains
    no valid coordinates. Coordinates outside WGS84 ranges are skipped silently.
    """
    if not isinstance(geojson, dict):
        return None
    features = geojson.get('features')
    if not isinstance(features, list) or not features:
        return None

    min_lat = float('inf')
    max_lat = float('-inf')
    min_lon = float('inf')
    max_lon = float('-inf')

    def walk_coordinates(coords: Any) -> None:
        nonlocal min_lat, max_lat, min_lon, max_lon
        if not isinstance(coords, list):
            return

        if (
            len(coords) >= 2
            and isinstance(coords[0], (int, float))
            and isinstance(coords[1], (int, float))
        ):
            lon = float(coords[0])
            lat = float(coords[1])
            if -180 <= lon <= 180 and -90 <= lat <= 90:
                min_lon = min(min_lon, lon)
                max_lon = max(max_lon, lon)
                min_lat = min(min_lat, lat)
                max_lat = max(max_lat, lat)
            return

        for child in coords:
            walk_coordinates(child)

    def walk_geometry(geometry: Any) -> None:
        if not isinstance(geometry, dict):
            return
        geometry_type = geometry.get('type')
        if geometry_type == 'GeometryCollection':
            for g in geometry.get('geometries', []):
                walk_geometry(g)
            return
        walk_coordinates(geometry.get('coordinates'))

    for feature in features:
        if isinstance(feature, dict):
            walk_geometry(feature.get('geometry'))

    if not all(
        v != float('inf') and v != float('-inf')
        for v in (min_lat, max_lat, min_lon, max_lon)
    ):
        return None

    return {
        'west': min_lon,
        'east': max_lon,
        'south': min_lat,
        'north': max_lat,
    }


def build_domain_geometry(geojson: Any) -> Optional[Any]:
    """
    Build a Shapely prepared geometry from a GeoJSON FeatureCollection.

    Returns a ``shapely.prepared.PreparedGeometry`` that supports fast
    ``.covers(point)`` calls, or None when the input contains no
    polygon/multipolygon features. Closed LineString outlines are promoted to
    polygons when no polygon areas are present; point-only domains use the
    separate bounding-box fallback. Polygon holes remain authoritative even
    when a KML MultiGeometry also carries an outline of its exterior.
    """
    if not isinstance(geojson, dict):
        return None
    features = geojson.get('features')
    if not isinstance(features, list) or not features:
        return None

    polys: List[Any] = []
    outlines: List[Any] = []
    def add_geometry(geom):
        if not isinstance(geom, dict):
            return
        if geom.get('type') == 'GeometryCollection':
            for child in geom.get('geometries', []):
                add_geometry(child)
            return
        gtype = (geom.get('type') or '').lower()

        if gtype in ('polygon', 'multipolygon'):
            try:
                s = shape(geom)
                if s.is_valid and not s.is_empty:
                    polys.append(s)
            except Exception:
                return
        elif gtype == 'multilinestring':
            for line in geom.get('coordinates', []):
                add_geometry({'type': 'LineString', 'coordinates': line})
        elif gtype == 'linestring':
            # KMZ domain outlines are often exported as LineStrings.
            # Close the ring and promote to a Polygon for containment tests.
            coords = geom.get('coordinates', [])
            if len(coords) >= 3:
                ring = list(coords)
                if ring[0] != ring[-1]:
                    ring.append(ring[0])
                try:
                    from shapely.geometry import Polygon as ShapelyPolygon
                    s = ShapelyPolygon(ring)
                    if s.is_valid and not s.is_empty:
                        outlines.append(s)
                    else:
                        # Try to fix self-intersections with buffer(0)
                        s = s.buffer(0)
                        if s.is_valid and not s.is_empty:
                            outlines.append(s)
                except Exception:
                    return

    for feature in features:
        if isinstance(feature, dict):
            add_geometry(feature.get('geometry'))

    if not polys:
        polys = outlines
    if not polys:
        return None

    try:
        merged = unary_union(polys) if len(polys) > 1 else polys[0]
        return prep(merged)
    except Exception as exc:
        logger.warning("Failed to build domain geometry: %s", exc)
        return None


def resolve_project_domain_bounds(project_key: str, *, require_executed: bool = False) -> Optional[Dict[str, float]]:
    """
    Resolve canonical bounds from a project's stored executed domain.

    Returns None when the project has no domain or the domain has no
    geospatial features. Callers must reject the request in that case
    rather than fall back to client-supplied bounds — that's the entire
    point of this helper.
    """
    if require_executed:
        return resolve_project_domain(project_key, require_executed=True)[0]
    if not project_key:
        return None

    # Imported here to avoid a circular dependency: services -> utils -> services
    from backend_api.services.domain_service import DomainService

    try:
        domain = DomainService.get_domain(project_key)
    except Exception as exc:
        logger.debug(
            "Unable to read domain for project %s: %s", project_key, exc
        )
        return None

    if not isinstance(domain, dict):
        return None
    geojson = domain.get('geojson')
    if not geojson:
        return None
    return compute_bounds_from_geojson(geojson)


def resolve_project_domain_geometry(project_key: str, *, require_executed: bool = False) -> Optional[Any]:
    """
    Resolve a Shapely prepared geometry from a project's stored domain.

    Used by the collection filter pipeline to do precise point-in-polygon
    tests instead of bounding-box-only checks.  Returns None when the
    project has no polygon-based domain.
    """
    if require_executed:
        return resolve_project_domain(project_key, require_executed=True)[1]
    if not project_key:
        return None

    from backend_api.services.domain_service import DomainService

    try:
        domain = DomainService.get_domain(project_key)
    except Exception as exc:
        logger.debug(
            "Unable to read domain geometry for project %s: %s",
            project_key, exc,
        )
        return None

    if not isinstance(domain, dict):
        return None
    geojson = domain.get('geojson')
    if not geojson:
        return None
    return build_domain_geometry(geojson)


def resolve_project_domain(
    project_key: str,
    *,
    require_executed: bool = False,
) -> Tuple[Optional[Dict[str, float]], Optional[Any]]:
    """
    Resolve BOTH canonical bounds and prepared geometry from a project's
    stored executed domain in a SINGLE disk read + parse.

    Equivalent to calling resolve_project_domain_bounds() and
    resolve_project_domain_geometry() back-to-back, but reads the domain from
    disk once instead of twice — preferred when a caller needs both (e.g. the
    map geo-filter, which runs on every render). Returns (bounds, geometry);
    either element is None when unavailable.
    """
    if not project_key:
        return None, None

    from backend_api.services.domain_service import DomainService

    try:
        domain = DomainService.get_domain(project_key)
    except Exception as exc:
        logger.debug("Unable to read domain for project %s: %s", project_key, exc)
        return None, None

    if not isinstance(domain, dict):
        return None, None
    if require_executed:
        if not DomainService.domain_has_execution(domain):
            return None, None
        # Validate older on-disk domains too: a damaged polygon must never
        # silently fall back to its enclosing rectangle during collection.
        from backend_api.utils.geojson_limits import validate_domain_geojson
        try:
            validate_domain_geojson(domain.get('geojson'), context='executed domain')
        except ValueError as exc:
            logger.warning('Executed domain for %s is invalid: %s', project_key, exc)
            return None, None
    geojson = domain.get('geojson')
    if not geojson:
        return None, None
    return compute_bounds_from_geojson(geojson), build_domain_geometry(geojson)
