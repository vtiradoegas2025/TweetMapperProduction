/**
 * DrawAnnotations — vector draw/annotate on the Deployment Map (leaflet-geoman).
 *
 * Loads the project's saved annotations, lets the user draw/edit/remove
 * polygons, lines, markers, rectangles, and text via a toggleable geoman
 * toolbar, and persists the whole set (debounced) to the backend. Annotations
 * are included in the project bundle export.
 *
 * geoman is driven imperatively (it augments the Leaflet map with `.pm`), so the
 * toggle and toolbar do not trigger React re-renders. No emojis (project style).
 */
import React, { useEffect, useRef } from 'react';
import { useMap } from 'react-leaflet';
import L from 'leaflet';
import '@geoman-io/leaflet-geoman-free';
import '@geoman-io/leaflet-geoman-free/dist/leaflet-geoman.css';
import { mapsAPI } from '../../services/api';
import { useAnnotationWorkspace } from '../../context/AnnotationContext';
import { CollaborativeAnnotations } from './CollaborativeAnnotations';
import { serializeAnnotationLayers } from './annotationSerialization';
import { prepareAnnotationLayer } from './prepareAnnotationLayer';

// Geoman's global edit/drag/removal modes otherwise include every vector on
// the map. Only user annotations may be edited; domains and observations are
// read-only. Authorized new drawings opt in through their create handler.
L.PM.setOptIn(true);

interface DrawAnnotationsProps {
  projectKey?: string;
}

export const DrawAnnotations: React.FC<DrawAnnotationsProps> = ({ projectKey }) => {
  const workspace = useAnnotationWorkspace();
  return workspace ? <CollaborativeAnnotations /> : <LegacyDrawAnnotations projectKey={projectKey} />;
};

const LegacyDrawAnnotations: React.FC<DrawAnnotationsProps> = ({ projectKey }) => {
  const map = useMap();
  const saveTimer = useRef<number | null>(null);

  useEffect(() => {
    if (!projectKey) return;
    const pm = (map as any).pm;
    const group = new L.FeatureGroup();
    group.addTo(map);
    let cancelled = false;
    const disableTools = () => {
      pm.disableDraw();
      pm.disableGlobalEditMode();
      pm.disableGlobalDragMode();
      pm.disableGlobalRemovalMode();
    };

    const serialize = (): GeoJSON.FeatureCollection => {
      const layers: any[] = [];
      group.eachLayer((layer: any) => {
        layers.push(layer);
      });
      return serializeAnnotationLayers(layers);
    };

    const persistNow = () => {
      const fc = serialize();
      mapsAPI.saveAnnotations(projectKey, fc).catch((e) => console.warn('[DAT] save annotations failed', e));
    };

    const save = () => {
      if (saveTimer.current) window.clearTimeout(saveTimer.current);
      saveTimer.current = window.setTimeout(() => {
        persistNow();
        saveTimer.current = null;
      }, 800);
    };
    const registerLayer = (layer: L.Layer) => {
      // Geoman edits are emitted on the layer; not every event propagates to
      // the map. Listen directly so vertex moves, layer drags and text persist.
      layer.on('pm:edit pm:update pm:dragend pm:textchange', save);
      group.addLayer(layer);
    };
    const flushSave = () => {
      if (saveTimer.current) window.clearTimeout(saveTimer.current);
      saveTimer.current = null;
      persistNow();
    };

    // Load existing annotations.
    mapsAPI.getAnnotations(projectKey)
      .then((res) => {
        if (cancelled || !res.data?.success) return;
        const fc = res.data.annotations;
        if (fc?.features?.length) {
          L.geoJSON(fc, {
            pmIgnore: false,
            pointToLayer: (feature, latlng) => {
              const props = (feature.properties as any) || {};
              const text = typeof props.text === 'string' ? props.text : undefined;
              if (props._shape === 'Text' || text) {
                return L.marker(latlng, { pmIgnore: false, textMarker: true, text: text || '' } as any);
              }
              return L.marker(latlng, { pmIgnore: false });
            },
            onEachFeature: (feature, layer) => {
              const props = (feature.properties as any) || {};
              const text = typeof props.text === 'string' ? props.text : undefined;
              if (text && typeof (layer as any).pm?.setText === 'function') {
                (layer as any).pm.setText(text);
              }
              const label = text || props.label;
              if (label) {
                // Render the label as TEXT, never HTML. Leaflet sets a string
                // tooltip via innerHTML, so a crafted annotation label (typed
                // here or injected via PUT /api/maps/annotations/<key>) would be
                // stored XSS executing in every collaborator's browser. Binding
                // a span whose textContent we set neutralizes any markup.
                const labelEl = document.createElement('span');
                labelEl.textContent = String(label);
                layer.bindTooltip(labelEl);
              }
              registerLayer(layer);
            },
          });
        }
        btn.disabled = false;
      })
      .catch((e) => {
        btn.title = 'Could not load annotations. Reload the page to retry.';
        console.warn('[DAT] load annotations failed', e);
      });

    // Toggle button (imperative): show/hide the geoman draw toolbar.
    let enabled = false;
    const control = new L.Control({ position: 'topright' });
    const btn = L.DomUtil.create('button', 'leaflet-control map-ctrl-btn') as HTMLButtonElement;
    btn.type = 'button';
    btn.disabled = true;
    btn.textContent = 'Annotate';
    L.DomEvent.disableClickPropagation(btn);
    btn.onclick = () => {
      enabled = !enabled;
      if (enabled) {
        pm.addControls({
          position: 'topright',
          drawMarker: true, drawPolyline: true, drawPolygon: true, drawRectangle: true, drawText: true,
          drawCircle: false, drawCircleMarker: false,
          editMode: true, dragMode: true, removalMode: true, rotateMode: false, cutPolygon: false,
        });
        btn.textContent = 'Done';
      } else {
        disableTools();
        flushSave();
        pm.removeControls();
        btn.textContent = 'Annotate';
      }
    };
    control.onAdd = () => btn;
    control.addTo(map);

    const onCreate = (e: any) => {
      if (e.layer) {
        prepareAnnotationLayer(e.layer);
        registerLayer(e.layer);
      }
      save();
    };
    const onRemove = (e: any) => {
      if (!e.layer || !group.hasLayer(e.layer)) return;
      e.layer.off('pm:edit pm:update pm:dragend pm:textchange', save);
      group.removeLayer(e.layer);
      save();
    };
    const onChange = () => save();
    map.on('pm:create', onCreate);
    map.on('pm:remove', onRemove);
    map.on('pm:update', onChange);
    map.on('pm:edit', onChange);

    return () => {
      cancelled = true;
      disableTools();
      if (saveTimer.current) {
        window.clearTimeout(saveTimer.current);
        saveTimer.current = null;
        persistNow();
      }
      map.off('pm:create', onCreate);
      map.off('pm:remove', onRemove);
      map.off('pm:update', onChange);
      map.off('pm:edit', onChange);
      group.eachLayer((layer) => layer.off('pm:edit pm:update pm:dragend pm:textchange', save));
      try { pm.removeControls(); } catch { /* ignore */ }
      control.remove();
      group.remove();
    };
  }, [map, projectKey]);

  return null;
};
