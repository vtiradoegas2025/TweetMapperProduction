import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import L from 'leaflet';
import { useMap } from 'react-leaflet';
import { DrawAnnotations } from './DrawAnnotations';
import { mapsAPI } from '../../services/api';

jest.mock('react-leaflet', () => ({ useMap: jest.fn() }));
jest.mock('../../services/api', () => ({ mapsAPI: { getAnnotations: jest.fn(), saveAnnotations: jest.fn() } }));

let map: L.Map;
let container: HTMLDivElement;
beforeEach(() => {
  (L.Browser as any).svg = true;
  container = document.createElement('div');
  document.body.appendChild(container);
  map = L.map(container, { pmIgnore: false }).setView([35.5, -97.5], 9);
  (useMap as jest.Mock).mockReturnValue(map);
  (mapsAPI.getAnnotations as jest.Mock).mockResolvedValue({ data: { success: true, annotations: {
    type: 'FeatureCollection', features: [{
      type: 'Feature', properties: {}, geometry: {
        type: 'Polygon', coordinates: [[[-97.6, 35.4], [-97.4, 35.4], [-97.4, 35.6], [-97.6, 35.4]]],
      },
    }],
  } } });
  (mapsAPI.saveAnnotations as jest.Mock).mockResolvedValue({ data: { success: true } });
});
afterEach(() => { map.remove(); container.remove(); });

test('annotation editing excludes domain and observation layers', async () => {
  const domain = L.polygon([[35, -98], [35, -97], [36, -97]]).addTo(map);
  const observation = L.circleMarker([35.5, -97.5]).addTo(map);
  const { unmount } = render(<DrawAnnotations projectKey="audit" />);
  await waitFor(() => expect(map.pm.getGeomanLayers()).toHaveLength(1));
  act(() => map.pm.enableGlobalEditMode());
  expect((domain as any).pm).toBeUndefined();
  expect((observation as any).pm).toBeUndefined();
  const annotations = map.pm.getGeomanLayers() as L.Layer[];
  expect((annotations[0] as any).pm.enabled()).toBe(true);
  const edited = annotations[0] as L.Polygon;
  act(() => {
    edited.setLatLngs([[35.2, -97.7], [35.2, -97.3], [35.7, -97.3]]);
    // Deliberately fire without propagating to the map.
    edited.fire('pm:edit');
  });
  fireEvent.click(screen.getByRole('button', { name: 'Annotate' }));
  act(() => { map.pm.enableGlobalDragMode(); map.pm.enableGlobalRemovalMode(); });
  fireEvent.click(screen.getByRole('button', { name: 'Done' }));
  expect(map.pm.globalEditModeEnabled()).toBe(false);
  expect(map.pm.globalDragModeEnabled()).toBe(false);
  expect(map.pm.globalRemovalModeEnabled()).toBe(false);
  expect(mapsAPI.saveAnnotations).toHaveBeenCalledWith('audit', expect.objectContaining({
    features: [expect.objectContaining({ geometry: edited.toGeoJSON().geometry })],
  }));
  unmount();
});
