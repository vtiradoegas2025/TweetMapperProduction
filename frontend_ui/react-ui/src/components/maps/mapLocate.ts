import type L from 'leaflet';

export interface MapLocateTarget { center: [number, number]; source: 'tweet' | 'damage'; id?: string }
const identities = new WeakMap<L.Layer, { source: MapLocateTarget['source']; id: string }>();

export function registerEvidenceMarker(layer: L.Layer | null, source: MapLocateTarget['source'], id?: string): void {
  if (layer && id != null) identities.set(layer, { source, id });
}

export function openLocatedPopup(map: L.Map, target: MapLocateTarget): void {
  if (target.id == null) return;
  let selected: (L.Layer & { openPopup: () => void }) | null = null;
  map.eachLayer((layer) => {
    const identity = identities.get(layer);
    if (!selected && identity?.source === target.source && identity.id === target.id && typeof (layer as any).openPopup === 'function') selected = layer as L.Layer & { openPopup: () => void };
  });
  if (selected) (selected as L.Layer & { openPopup: () => void }).openPopup();
}
