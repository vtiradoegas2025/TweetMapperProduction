import { useMemo } from 'react';

export function radarDomainExtent(collection: GeoJSON.FeatureCollection | null): number[] | null {
  if (!collection?.features.length) return null;
  const bounds = [Infinity, Infinity, -Infinity, -Infinity];
  const coordinates = (value: any): void => {
    if (!Array.isArray(value)) return;
    if (value.length >= 2 && typeof value[0] === 'number' && typeof value[1] === 'number') {
      if (!Number.isFinite(value[0]) || !Number.isFinite(value[1])) return;
      bounds[0] = Math.min(bounds[0], value[0]); bounds[1] = Math.min(bounds[1], value[1]);
      bounds[2] = Math.max(bounds[2], value[0]); bounds[3] = Math.max(bounds[3], value[1]);
    } else value.forEach(coordinates);
  };
  const geometry = (value: GeoJSON.Geometry | null): void => {
    if (!value) return;
    if (value.type === 'GeometryCollection') value.geometries.forEach(geometry);
    else coordinates(value.coordinates);
  };
  collection.features.forEach((feature) => geometry(feature.geometry));
  return bounds.every(Number.isFinite) ? bounds : null;
}

/** Frozen evidence keeps its bounds when the project's domain changes. */
export function RadarExtentNotice({ domain, bbox, loopId, defaultLoopId, loading, onOpenDefault }: {
  domain: GeoJSON.FeatureCollection | null;
  bbox?: number[];
  loopId?: string;
  defaultLoopId?: string | null;
  loading?: boolean;
  onOpenDefault: (id: string) => void;
}) {
  const current = useMemo(() => radarDomainExtent(domain), [domain]);
  if (!loopId || !current || bbox?.length !== 4 || !bbox.every(Number.isFinite) || current.every((value, index) => Math.abs(value - bbox[index]) < 1e-6)) return null;
  return <section className="sidebar-section radar-domain-notice" role="status" aria-label="Saved radar extent">
    <strong>Saved radar uses a different area</strong>
    <p>This loop keeps the area used when it was rendered. The current domain has different bounds.</p>
    {defaultLoopId && defaultLoopId !== loopId
      ? <button className="btn-secondary" disabled={loading} onClick={() => onOpenDefault(defaultLoopId)}>Open project default radar loop</button>
      : <p>Choose another saved loop below or render the current domain.</p>}
  </section>;
}
