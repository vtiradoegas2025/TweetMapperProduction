import { fireEvent, render, screen } from '@testing-library/react';
import L from 'leaflet';
import { MapToolbar } from './MapToolbar';
let mockMap: L.Map;
jest.mock('react-leaflet', () => ({ useMap: () => mockMap }));

test('a delayed location callback is ignored after leaving the map', () => {
  const container = document.createElement('div'); document.body.appendChild(container);
  mockMap = L.map(container, { zoomAnimation: false }).setView([35.5, -97.5], 8);
  let locate!: PositionCallback;
  const original = navigator.geolocation;
  Object.defineProperty(navigator, 'geolocation', { configurable: true, value: { getCurrentPosition: (success: PositionCallback) => { locate = success; } } });
  const view = render(<MapToolbar />);
  fireEvent.click(screen.getByTitle('Center on my location'));
  view.unmount(); mockMap.remove();
  try { expect(() => locate({ coords: { latitude: 36, longitude: -98 } } as GeolocationPosition)).not.toThrow(); }
  finally { container.remove(); Object.defineProperty(navigator, 'geolocation', { configurable: true, value: original }); }
});

test('fullscreen retains the existing sidebar timing controls and map context alerts', () => {
  const workspace = document.createElement('div'); workspace.className = 'deployment-map';
  const sidebar = document.createElement('aside'); sidebar.textContent = 'Radar product and sweep time'; workspace.appendChild(sidebar);
  const canvas = document.createElement('div'); workspace.appendChild(canvas);
  const alert = document.createElement('div'); alert.textContent = 'Shared context changed'; canvas.appendChild(alert);
  const container = document.createElement('div'); canvas.appendChild(container); document.body.appendChild(workspace);
  mockMap = L.map(container, { zoomAnimation: false }).setView([35.5,-97.5], 8);
  const enterWorkspace = jest.fn().mockResolvedValue(undefined), enterMap = jest.fn().mockResolvedValue(undefined);
  workspace.requestFullscreen = enterWorkspace; container.requestFullscreen = enterMap;
  const view = render(<MapToolbar />);
  fireEvent.click(screen.getByTitle('Fullscreen'));
  try { expect(enterWorkspace).toHaveBeenCalledTimes(1); expect(enterMap).not.toHaveBeenCalled(); }
  finally { view.unmount(); mockMap.remove(); workspace.remove(); }
});
