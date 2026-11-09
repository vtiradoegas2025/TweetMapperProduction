import { Tweet } from '../../types';

type LonLat = [number, number];
type RingLocation = 'outside' | 'inside' | 'boundary';

export const getTweetLonLat = (tweet: Tweet): LonLat | null => {
  const coords = tweet.geo?.coordinates?.coordinates;
  if (!Array.isArray(coords) || coords.length !== 2) return null;
  const lon = Number(coords[0]);
  const lat = Number(coords[1]);
  if (!Number.isFinite(lon) || !Number.isFinite(lat)) return null;
  if (lon < -180 || lon > 180 || lat < -90 || lat > 90) return null;
  return [lon, lat];
};

const toLonLat = (value: unknown): LonLat | null => {
  if (!Array.isArray(value) || value.length < 2) return null;
  const lon = Number(value[0]);
  const lat = Number(value[1]);
  if (!Number.isFinite(lon) || !Number.isFinite(lat)) return null;
  if (lon < -180 || lon > 180 || lat < -90 || lat > 90) return null;
  return [lon, lat];
};

const pointOnSegment = (point: LonLat, start: LonLat, end: LonLat): boolean => {
  const [x, y] = point;
  const [x1, y1] = start;
  const [x2, y2] = end;
  const cross = (x - x1) * (y2 - y1) - (y - y1) * (x2 - x1);
  const scale = Math.max(1, Math.abs(x2 - x1), Math.abs(y2 - y1));
  if (Math.abs(cross) > Number.EPSILON * scale * 32) return false;
  return x >= Math.min(x1, x2) && x <= Math.max(x1, x2)
    && y >= Math.min(y1, y2) && y <= Math.max(y1, y2);
};

const locateInRing = (point: LonLat, rawRing: unknown): RingLocation => {
  if (!Array.isArray(rawRing)) return 'outside';
  const ring = rawRing.map(toLonLat).filter((item): item is LonLat => item !== null);
  if (ring.length < 3) return 'outside';

  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const current = ring[i];
    const previous = ring[j];
    if (pointOnSegment(point, previous, current)) return 'boundary';

    const intersects = ((current[1] > point[1]) !== (previous[1] > point[1]))
      && point[0] < ((previous[0] - current[0]) * (point[1] - current[1]))
        / (previous[1] - current[1]) + current[0];
    if (intersects) inside = !inside;
  }
  return inside ? 'inside' : 'outside';
};

const pointInPolygon = (point: LonLat, rawPolygon: unknown): boolean => {
  if (!Array.isArray(rawPolygon) || rawPolygon.length === 0) return false;
  const outer = locateInRing(point, rawPolygon[0]);
  if (outer === 'outside') return false;

  // Match Shapely `covers`: a hole interior is excluded, while a point on a
  // hole boundary is still on the polygon boundary and remains included.
  for (const hole of rawPolygon.slice(1)) {
    if (locateInRing(point, hole) === 'inside') return false;
  }
  return true;
};

const collectAreaCoordinates = (geometry: any, areas: unknown[][], outlines: unknown[][]): void => {
  if (!geometry || typeof geometry !== 'object') return;
  if (geometry.type === 'Polygon') {
    areas.push(geometry.coordinates);
  } else if (geometry.type === 'MultiPolygon' && Array.isArray(geometry.coordinates)) {
    geometry.coordinates.forEach((polygon: unknown[]) => areas.push(polygon));
  } else if (geometry.type === 'LineString' && Array.isArray(geometry.coordinates)
      && geometry.coordinates.length >= 3) {
    // KMZ boundaries are sometimes closed outlines encoded as LineStrings;
    // the backend promotes these to polygons too.
    outlines.push([geometry.coordinates]);
  } else if (geometry.type === 'MultiLineString' && Array.isArray(geometry.coordinates)) {
    geometry.coordinates.forEach((line: unknown[]) => {
      if (Array.isArray(line) && line.length >= 3) outlines.push([line]);
    });
  } else if (geometry.type === 'GeometryCollection') {
    (geometry.geometries || []).forEach((child: any) => collectAreaCoordinates(child, areas, outlines));
  }
};

const collectCoordinates = (value: unknown, points: LonLat[]): void => {
  const point = toLonLat(value);
  if (point) {
    points.push(point);
    return;
  }
  if (Array.isArray(value)) value.forEach((child) => collectCoordinates(child, points));
};

const collectGeometryCoordinates = (geometry: any, points: LonLat[]): void => {
  if (!geometry || typeof geometry !== 'object') return;
  if (geometry.type === 'GeometryCollection') {
    (geometry.geometries || []).forEach((child: any) => collectGeometryCoordinates(child, points));
    return;
  }
  collectCoordinates(geometry.coordinates, points);
};

/**
 * Client-side defense for stale state: only display tweets inside the current
 * domain. The API performs the same authoritative check; this prevents old
 * markers flashing or remaining visible while a re-executed domain loads.
 */
export const isTweetWithinDomain = (
  tweet: Tweet,
  domain: GeoJSON.FeatureCollection | null,
): boolean => {
  if (!domain?.features?.length) return true;
  const point = getTweetLonLat(tweet);
  if (!point) return false;

  const areas: unknown[][] = [];
  const outlines: unknown[][] = [];
  domain.features.forEach((feature) => collectAreaCoordinates(feature.geometry, areas, outlines));
  // Polygon holes are authoritative. A duplicate outline must not fill them;
  // promote KML line boundaries only when no actual area geometry is present.
  const polygons = areas.length > 0 ? areas : outlines;
  if (polygons.length > 0) return polygons.some((polygon) => pointInPolygon(point, polygon));

  // Point-only domains have no area geometry on the backend, so containment
  // falls back to their authoritative bounding box.
  const domainPoints: LonLat[] = [];
  domain.features.forEach((feature) => collectGeometryCoordinates(feature.geometry, domainPoints));
  if (domainPoints.length === 0) return false;
  const lons = domainPoints.map(([lon]) => lon);
  const lats = domainPoints.map(([, lat]) => lat);
  return point[0] >= Math.min(...lons) && point[0] <= Math.max(...lons)
    && point[1] >= Math.min(...lats) && point[1] <= Math.max(...lats);
};

