import { useEffect, useRef } from 'react';
import { useMap } from 'react-leaflet';
import L from 'leaflet';

interface DamageBoxSelectProps {
  points: GeoJSON.Feature[];
  onSelect: (objectIds: Set<number>) => void;
}

/** Leaflet's native Shift-drag box, gated by a small explicit select control. */
export function DamageBoxSelect({ points, onSelect }: DamageBoxSelectProps) {
  const map = useMap();
  const active = useRef(false);
  const pointsRef = useRef(points);
  const onSelectRef = useRef(onSelect);
  pointsRef.current = points;
  onSelectRef.current = onSelect;

  useEffect(() => {
    const SelectControl = L.Control.extend({
      // The custom basemap/zoom toolbar occupies the top-left corner.
      // Keep selection in Leaflet's stacked bottom-right controls so it stays
      // clickable instead of sitting behind the basemap button.
      options: { position: 'bottomright' },
      onAdd() {
        const container = L.DomUtil.create('div', 'leaflet-bar dat-box-select-control');
        const button = L.DomUtil.create('button', 'dat-box-select-btn', container) as HTMLButtonElement;
        button.type = 'button';
        button.textContent = '□';
        button.title = 'Select DAT points: turn on, then Shift-drag a box';
        button.setAttribute('aria-label', 'Toggle DAT box selection');
        L.DomEvent.disableClickPropagation(container);
        L.DomEvent.on(button, 'click', (event) => {
          L.DomEvent.stop(event);
          active.current = !active.current;
          button.classList.toggle('active', active.current);
          map.getContainer().classList.toggle('dat-box-select-active', active.current);
        });
        return container;
      },
    });
    const control = new SelectControl();
    control.addTo(map);

    const handleBox = (event: L.LeafletEvent & { boxZoomBounds?: L.LatLngBounds }) => {
      if (!active.current || !event.boxZoomBounds) return;
      const selected = new Set<number>();
      for (const feature of pointsRef.current) {
        if (feature.geometry?.type !== 'Point') continue;
        const coords = (feature.geometry as GeoJSON.Point).coordinates;
        const oid = (feature.properties as any)?.objectid;
        if (oid != null && event.boxZoomBounds.contains([coords[1] as number, coords[0] as number])) {
          selected.add(Number(oid));
        }
      }
      onSelectRef.current(selected);
      active.current = false;
      const button = control.getContainer()?.querySelector('button');
      button?.classList.remove('active');
      map.getContainer().classList.remove('dat-box-select-active');
    };
    map.on('boxzoomend', handleBox);
    return () => {
      map.off('boxzoomend', handleBox);
      map.getContainer().classList.remove('dat-box-select-active');
      control.remove();
    };
  }, [map]);

  return null;
}
