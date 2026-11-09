import L from 'leaflet';
import '@geoman-io/leaflet-geoman-free';
import { prepareAnnotationLayer } from './prepareAnnotationLayer';
import { serializeAnnotationLayers } from './annotationSerialization';

test('an opt-in Draw Text marker is editable immediately and retains entered text', () => {
  const container = document.createElement('div'); document.body.appendChild(container);
  const previous = (L.PM as typeof L.PM & { optIn: boolean }).optIn; L.PM.setOptIn(true);
  const map = L.map(container, { pmIgnore: false, zoomAnimation: false }).setView([35.5,-97.5],8);
  let created: any;
  map.on('pm:create', (event: any) => { created = event.layer; prepareAnnotationLayer(created); });
  try {
    map.pm.enableDraw('Text', { snappable: false });
    (map.pm.Draw.Text as any)._createMarker({ latlng: L.latLng(35.5,-97.5) });
    expect(created).toBeDefined();
    expect(created.pm.textArea.readOnly).toBe(false);
    expect(document.activeElement).toBe(created.pm.textArea);
    created.pm.textArea.value = 'Fresh text annotation';
    created.pm.textArea.dispatchEvent(new Event('input', { bubbles: true }));
    expect(serializeAnnotationLayers([created]).features[0].properties).toMatchObject({ _shape: 'Text', text: 'Fresh text annotation' });
  } finally { map.remove(); container.remove(); L.PM.setOptIn(previous); }
});
