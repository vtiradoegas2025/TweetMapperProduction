import { useEffect, useRef } from 'react';
import { useMap } from 'react-leaflet';
import L from 'leaflet';
import { useAnnotationWorkspace } from '../../context/AnnotationContext';
import { AnnotationLayer } from '../../services/workspace';
import { serializeAnnotationLayers } from './annotationSerialization';
import { prepareAnnotationLayer } from './prepareAnnotationLayer';

interface RenderedLayer { group: L.FeatureGroup; revision: number; editable: boolean; version: number }
const annotationId = () => typeof crypto.randomUUID === 'function' ? crypto.randomUUID() : `annotation-${Date.now()}-${Math.random().toString(16).slice(2)}`;
export function CollaborativeAnnotations() {
  const map = useMap();
  const workspace = useAnnotationWorkspace()!;
  const latest = useRef(workspace); latest.current = workspace;
  const groups = useRef(new Map<string, RenderedLayer>());
  const wasEditing = useRef(false);
  const button = useRef<HTMLButtonElement | null>(null);
  const disable = () => {
    const pm = (map as any).pm;
    pm.disableDraw(); pm.disableGlobalEditMode(); pm.disableGlobalDragMode(); pm.disableGlobalRemovalMode();
  };
  const serialize = (group: L.FeatureGroup) => {
    const layers: L.Layer[] = []; group.eachLayer((layer) => layers.push(layer));
    return serializeAnnotationLayers(layers);
  };
  const bindEditable = (layer: any, id: string, group: L.FeatureGroup) => {
    const change = () => {
      if (!latest.current.editing || latest.current.activeId !== id) return;
      latest.current.change(serialize(group));
    };
    layer.on('pm:edit pm:update pm:dragend pm:textchange', change);
  };
  const createGroup = (source: AnnotationLayer, editable: boolean): RenderedLayer => {
    const group = new L.FeatureGroup().addTo(map);
    const features = source.id === workspace.activeId && workspace.draft ? workspace.draft : source.features;
    L.geoJSON(features, {
      pmIgnore: !editable,
      pointToLayer: (feature, latlng) => {
        const text = feature.properties?.text;
        if (typeof text === 'string' || feature.properties?._shape === 'Text') {
          if (editable) return L.marker(latlng, { pmIgnore: false, textMarker: true, text: text || '' } as any);
          const label = document.createElement('span'); label.textContent = String(text || '');
          return L.marker(latlng, { pmIgnore: true, icon: L.divIcon({ html: label, className: 'annotation-text-label', iconSize: undefined }) });
        }
        return L.marker(latlng, { pmIgnore: !editable });
      },
      onEachFeature: (feature, layer: any) => {
        group.addLayer(layer);
        if (editable) bindEditable(layer, source.id, group);
        const label = feature.properties?.text || feature.properties?.label;
        if (label) { const el = document.createElement('span'); el.textContent = String(label); layer.bindTooltip(el); }
      },
    });
    return { group, revision: source.revision, editable, version: workspace.renderVersion };
  };
  // Reconcile other analysts' layers without replacing the active edit group.
  useEffect(() => {
    if (wasEditing.current && !workspace.editing) { disable(); (map as any).pm.removeControls(); }
    wasEditing.current = workspace.editing;
    const visible = workspace.layers.filter((layer) => workspace.visible.has(layer.id));
    for (const [id, existing] of Array.from(groups.current)) {
      if (!visible.some((layer) => layer.id === id)) { existing.group.remove(); groups.current.delete(id); }
    }
    for (const layer of visible) {
      const editable = workspace.editing && workspace.canEdit && layer.id === workspace.activeId;
      const existing = groups.current.get(layer.id);
      if (existing && editable && existing.editable && existing.version === workspace.renderVersion) continue;
      if (existing && existing.revision === layer.revision && existing.editable === editable && existing.version === workspace.renderVersion) continue;
      existing?.group.remove(); groups.current.set(layer.id, createGroup(layer, editable));
    }
    if (button.current) {
      button.current.textContent = workspace.ending ? 'Saving…' : workspace.editing ? 'Done' : 'Annotate';
      button.current.disabled = workspace.loading || workspace.ending || !workspace.canEdit;
      button.current.title = workspace.canEdit ? 'Edit only the selected annotation layer' : 'Choose your personal layer, or acquire shared editing for the shared layer';
    }
    if (!workspace.canEdit && workspace.editing) { disable(); (map as any).pm.removeControls(); workspace.stopEditing(); }
  });
  useEffect(() => {
    const pm = (map as any).pm;
    const renderedGroups = groups.current;
    const control = new L.Control({ position: 'topright' });
    const element = L.DomUtil.create('button', 'leaflet-control map-ctrl-btn') as HTMLButtonElement;
    element.type = 'button'; element.textContent = 'Annotate'; button.current = element;
    L.DomEvent.disableClickPropagation(element);
    element.onclick = async () => {
      const current = latest.current;
      if (current.editing) {
        disable();
        const active = current.activeId && groups.current.get(current.activeId);
        if (active) current.change(serialize(active.group));
        await current.finishEditing(); pm.removeControls();
      } else if (current.canEdit) {
        current.startEditing();
        pm.addControls({ position: 'topright', drawMarker: true, drawPolyline: true, drawPolygon: true, drawRectangle: true, drawText: true, drawCircle: false, drawCircleMarker: false, editMode: true, dragMode: true, removalMode: true, rotateMode: false, cutPolygon: false });
      }
    };
    control.onAdd = () => element; control.addTo(map);
    const onCreate = (event: any) => {
      const current = latest.current;
      const active = current.activeId && groups.current.get(current.activeId);
      if (!active || !current.editing || !current.canEdit || !event.layer) return;
      const layer = event.layer;
      const feature = layer.toGeoJSON();
      feature.id = feature.id || annotationId(); layer.feature = feature;
      prepareAnnotationLayer(layer);
      active.group.addLayer(layer); bindEditable(layer, current.activeId!, active.group);
      current.change(serialize(active.group));
    };
    const onRemove = (event: any) => {
      const current = latest.current;
      const active = current.activeId && groups.current.get(current.activeId);
      if (!active || !current.editing || !active.group.hasLayer(event.layer)) return;
      active.group.removeLayer(event.layer); current.change(serialize(active.group));
    };
    map.on('pm:create', onCreate); map.on('pm:remove', onRemove);
    return () => {
      // Drafts are retained by the workspace; never issue an unversioned save
      // from cleanup or replace another analyst's data on route navigation.
      const current = latest.current;
      if (current.editing && current.activeId) { const active = renderedGroups.get(current.activeId); if (active) current.change(serialize(active.group)); }
      disable(); pm.removeControls(); map.off('pm:create', onCreate); map.off('pm:remove', onRemove);
      for (const item of Array.from(renderedGroups.values())) item.group.remove(); renderedGroups.clear(); control.remove();
    };
  // Imperative handlers read the latest workspace through a ref.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [map]);
  return null;
}
