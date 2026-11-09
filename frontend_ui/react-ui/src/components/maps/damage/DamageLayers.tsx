/**
 * DamageLayers — renders the active DAT snapshot's points/lines/polygons inside
 * the Deployment Map's MapContainer.
 *
 * Points are EF-colored CircleMarkers with a rich DamagePopup (survey photos
 * from snapshot attachments). Lines/polygons are styled GeoJSON with a light
 * bound popup. Each layer is keyed by snapshot id + filter signature so it
 * re-renders in isolation when DAT data or the EF filter changes -- never the
 * whole map, leaving view state untouched.
 */
import React, { useCallback, useMemo } from 'react';
import { CircleMarker, Marker, GeoJSON, Popup } from 'react-leaflet';
import L from 'leaflet';
import { DamageFilters, DamageSnapshot, DamageVisibility } from '../../../types';
import { efColor, normalizeEf } from './efScale';
import { DamagePopup } from './DamagePopup';
import { filterDamageFeatures } from './damageFilters';
import { registerEvidenceMarker } from '../mapLocate';

// Changed points briefly receive a pulsing triangle overlay. The full point set
// renders through Leaflet's canvas renderer so large DAT events do not create
// thousands of SVG/DOM nodes.
const iconCache = new Map<string, L.DivIcon>();
function triangleIcon(color: string, selected: boolean, changed: boolean): L.DivIcon {
  const key = `${color}|${selected ? 1 : 0}|${changed ? 1 : 0}`;
  const cached = iconCache.get(key);
  if (cached) return cached;
  const size = selected ? 22 : 17;
  const stroke = selected ? '#ffffff' : '#1a1a1a';
  const sw = selected ? 2 : 1;
  const html =
    `<svg width="${size}" height="${size}" viewBox="0 0 20 20" xmlns="http://www.w3.org/2000/svg" ` +
    `style="display:block;overflow:visible;pointer-events:none;filter:drop-shadow(0 1px 1.5px rgba(0,0,0,0.45))">` +
    `<polygon points="2,5 18,5 10,17.5" fill="${color}" stroke="${stroke}" ` +
    `stroke-width="${sw}" stroke-linejoin="round" /></svg>`;
  const icon = L.divIcon({
    html,
    className: `dat-tri-icon${changed ? ' dat-tri-changed' : ''}`,
    iconSize: [size, size],
    iconAnchor: [size / 2, size * 0.46],
    popupAnchor: [0, -size * 0.4],
  });
  iconCache.set(key, icon);
  return icon;
}

interface DamageLayersProps {
  snapshot: DamageSnapshot | null;
  visibility: DamageVisibility;
  efEnabled: Set<string>;
  opacity: Record<keyof DamageVisibility, number>;
  timeMax: number | null;
  selectedOids: Set<number>;
  changedOids: Set<number>;
  filters: DamageFilters;
  onToggleSelect?: (oid: number) => void;
  projectKey?: string;
}

const esc = (s: any): string =>
  String(s ?? '').replace(/[&<>"]/g, (c) => (({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' } as Record<string, string>)[c]));

function filterFC(
  fc: GeoJSON.FeatureCollection | undefined, efEnabled: Set<string>, timeMax: number | null,
  filters: DamageFilters, attachments: DamageSnapshot['attachments'],
): GeoJSON.FeatureCollection {
  return { type: 'FeatureCollection', features: filterDamageFeatures(fc?.features || [], efEnabled, timeMax, filters, attachments) };
}

function efSig(efEnabled: Set<string>): string {
  return Array.from(efEnabled).sort().join(',');
}

interface DamagePointMarkerProps {
  feature: GeoJSON.Feature;
  snapshotId: string;
  selected: boolean;
  changed: boolean;
  opacity: number;
  renderer: L.Canvas;
  attachments?: DamageSnapshot['attachments'][string];
  projectKey?: string;
  onToggleSelect?: (oid: number) => void;
}

const DamagePointMarker = React.memo(function DamagePointMarker({ feature, snapshotId, selected, changed, opacity, renderer, attachments, projectKey, onToggleSelect }: DamagePointMarkerProps) {
  const coordinates = (feature.geometry as GeoJSON.Point).coordinates;
  const [lon, lat] = coordinates;
  const center = useMemo<[number, number]>(() => [lat, lon], [lat, lon]);
  const properties: any = feature.properties || {};
  const oid = properties.objectid != null ? String(properties.objectid) : '';
  const color = efColor(properties.efscale);
  const pathOptions = useMemo(() => ({ color: selected ? '#ffffff' : '#1a1a1a', weight: selected ? 3 : 1,
    fillColor: color, fillOpacity: opacity, opacity }), [selected, color, opacity]);
  const register = useCallback((marker: L.CircleMarker | null) => registerEvidenceMarker(marker, 'damage', `${snapshotId}:${oid}`), [snapshotId, oid]);
  return <>
    <CircleMarker ref={register} center={center} radius={selected ? 8 : 6} renderer={renderer} pathOptions={pathOptions}>
      <Popup maxWidth={340} minWidth={240}>
        <DamagePopup projectKey={projectKey} snapshotId={snapshotId} properties={properties} layer="points"
          attachments={attachments} selected={selected} onToggleSelect={oid ? () => onToggleSelect?.(Number(oid)) : undefined} />
      </Popup>
    </CircleMarker>
    {changed && <Marker position={center} icon={triangleIcon(color, selected, true)} interactive={false} keyboard={false} zIndexOffset={1100} />}
  </>;
});

export const DamageLayers: React.FC<DamageLayersProps> = ({ snapshot, visibility, efEnabled, opacity, timeMax, selectedOids, changedOids, filters, onToggleSelect, projectKey }) => {
  const sig = `${efSig(efEnabled)}:${timeMax ?? 'all'}:${filters.wfo}:${filters.damageType}:${filters.qcOnly}:${filters.hasPhoto}`;
  const snapId = snapshot?.snapshot_id || 'none';
  const pointRenderer = useMemo(() => L.canvas({ padding: 0.5 }), []);

  const pointFeatures = useMemo(
    () => filterDamageFeatures(snapshot?.layers?.points?.features || [], efEnabled, timeMax, filters, snapshot?.attachments || {}),
    [snapshot, efEnabled, timeMax, filters]
  );
  const lineFC = useMemo(() => filterFC(snapshot?.layers?.lines, efEnabled, timeMax, filters, snapshot?.attachments || {}), [snapshot, efEnabled, timeMax, filters]);
  const polygonFC = useMemo(() => filterFC(snapshot?.layers?.polygons, efEnabled, timeMax, filters, snapshot?.attachments || {}), [snapshot, efEnabled, timeMax, filters]);

  if (!snapshot) return null;

  const bindFeaturePopup = (feature: GeoJSON.Feature, layer: any) => {
    const p: any = feature.properties || {};
    const parts = [`<strong>${esc(p.efscale ?? normalizeEf(p.efscale))}</strong>`];
    if (p.dod_txt) parts.push(esc(p.dod_txt));
    if (p.event_id) parts.push(`Event: ${esc(p.event_id)}`);
    if (p.wfo) parts.push(`WFO: ${esc(p.wfo)}`);
    layer.bindPopup(`<div class="dat-line-popup">${parts.join('<br/>')}</div>`);
  };

  return (
    <>
      {/* Polygons (areas) -- drawn first so points sit on top */}
      {visibility.polygons && polygonFC.features.length > 0 && (
        <GeoJSON
          key={`dat-poly-${snapId}-${sig}`}
          data={polygonFC}
          style={(feature) => {
            const color = efColor(feature?.properties?.efscale);
            return { color, weight: 1, opacity: 0.8, fillColor: color, fillOpacity: opacity.polygons };
          }}
          onEachFeature={bindFeaturePopup}
        />
      )}

      {/* Lines (paths/tracks) */}
      {visibility.lines && lineFC.features.length > 0 && (
        <GeoJSON
          key={`dat-line-${snapId}-${sig}`}
          data={lineFC}
          style={(feature) => ({ color: efColor(feature?.properties?.efscale), weight: 3, opacity: opacity.lines })}
          onEachFeature={bindFeaturePopup}
        />
      )}

      {/* Points (EF-rated survey points) */}
      {visibility.points &&
        pointFeatures.map((feature, idx) => {
          const geom = feature.geometry;
          if (!geom || geom.type !== 'Point') return null;
          const coords = (geom as GeoJSON.Point).coordinates;
          if (!Array.isArray(coords) || coords.length < 2) return null;
          const [lon, lat] = coords;
          if (!Number.isFinite(lon) || !Number.isFinite(lat) || lon < -180 || lon > 180 || lat < -90 || lat > 90) return null;
          const props: any = feature.properties || {};
          const oid = props.objectid != null ? String(props.objectid) : '';
          const selected = props.objectid != null && selectedOids.has(Number(props.objectid));
          const changed = props.objectid != null && changedOids.has(Number(props.objectid));
          const attachments = oid ? snapshot.attachments?.[oid] : undefined;
          return (
            <DamagePointMarker key={`dat-pt-${snapId}-${oid || idx}`} feature={feature} snapshotId={snapId}
              selected={selected} changed={changed} opacity={opacity.points} renderer={pointRenderer}
              attachments={attachments} projectKey={projectKey} onToggleSelect={onToggleSelect} />
          );
        })}
    </>
  );
};
