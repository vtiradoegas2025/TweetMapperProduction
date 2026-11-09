import L from 'leaflet';

export function prepareAnnotationLayer(layer: any): void {
  layer.options.pmIgnore = false;
  L.PM.reInitLayer(layer);
  // Draw.Text constructs its marker before pm:create without pmIgnore:false.
  // In opt-in mode Geoman cannot focus an editor until we initialize it here.
  if (layer.options.textMarker && layer.pm && !layer.pm.enabled()) {
    layer.pm.enable();
    layer.pm.focus();
  }
}
