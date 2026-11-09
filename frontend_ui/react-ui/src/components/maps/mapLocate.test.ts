import L from 'leaflet';
import { openLocatedPopup, registerEvidenceMarker } from './mapLocate';

test('overlapping tweets, DAT and annotations open only the explicitly requested evidence popup', () => {
  const container = document.createElement('div'); document.body.appendChild(container);
  const map = L.map(container, { zoomAnimation: false }).setView([35.5,-97.5], 8);
  const a = L.marker([35.5,-97.5]).bindPopup('Tweet A', { autoPan: false }).addTo(map);
  const b = L.marker([35.5,-97.5]).bindPopup('Tweet B', { autoPan: false }).addTo(map);
  const dat = L.marker([35.5,-97.5]).bindPopup('DAT 101', { autoPan: false }).addTo(map);
  const annotation = L.marker([35.5,-97.5]).bindPopup('Personal annotation', { autoPan: false }).addTo(map);
  registerEvidenceMarker(a,'tweet','a'); registerEvidenceMarker(b,'tweet','b'); registerEvidenceMarker(dat,'damage','snapshot:101');
  try {
    openLocatedPopup(map,{ center: [35.5,-97.5], source:'tweet', id:'a' });
    expect(a.isPopupOpen()).toBe(true); expect(b.isPopupOpen()).toBe(false); expect(dat.isPopupOpen()).toBe(false); expect(annotation.isPopupOpen()).toBe(false);
    openLocatedPopup(map,{ center: [35.5,-97.5], source:'tweet', id:'b' });
    expect(b.isPopupOpen()).toBe(true); expect(a.isPopupOpen()).toBe(false);
    openLocatedPopup(map,{ center: [35.5,-97.5], source:'damage', id:'snapshot:101' });
    expect(dat.isPopupOpen()).toBe(true); expect(b.isPopupOpen()).toBe(false);
    map.closePopup(); openLocatedPopup(map,{ center: [35.5,-97.5], source:'tweet', id:'missing' });
    expect(a.isPopupOpen()).toBe(false); expect(b.isPopupOpen()).toBe(false); expect(dat.isPopupOpen()).toBe(false);
  } finally { map.remove(); container.remove(); }
});
