import L from 'leaflet';
import { observeMapResize, protectMapTeardown } from './mapLifecycle';

test('route teardown prevents stale Leaflet zoom completion from accessing a removed map', () => {
  jest.useFakeTimers();
  const container = document.createElement('div');
  document.body.appendChild(container);
  const map = L.map(container).setView([35.5, -97.5], 8);
  protectMapTeardown(map);
  // jsdom has no CSS transitions. Start the real Leaflet transition directly,
  // so it schedules the same 250ms fallback as the browser's Zoom In/Out.
  const animated = map as any;
  animated._zoomAnimated = true;
  animated._animateZoom(L.latLng(35.5, -97.5), 9, true);
  expect(animated._animatingZoom).toBe(true);
  expect(jest.getTimerCount()).toBeGreaterThan(0);
  map.remove();
  expect(() => jest.advanceTimersByTime(300)).not.toThrow();
  container.remove();
  jest.useRealTimers();
});

test('container-only changes update the actual Leaflet viewport and stop observing after removal', () => {
  jest.useFakeTimers();
  let resize!: ResizeObserverCallback;
  const disconnect = jest.fn();
  const original = global.ResizeObserver;
  global.ResizeObserver = class { constructor(callback: ResizeObserverCallback) { resize = callback; } observe() {} unobserve() {} disconnect = disconnect; } as any;
  const container = document.createElement('div'); document.body.appendChild(container);
  let width = 500;
  Object.defineProperty(container, 'clientWidth', { get: () => width });
  Object.defineProperty(container, 'clientHeight', { get: () => 400 });
  const map = L.map(container, { zoomAnimation: false }).setView([35.5,-97.5], 8);
  expect(map.getSize().x).toBe(500);
  const stop = observeMapResize(map);
  width = 740;
  resize([], {} as ResizeObserver);
  jest.advanceTimersByTime(20);
  expect(map.getSize().x).toBe(740);
  resize([], {} as ResizeObserver);
  map.remove();
  expect(() => jest.advanceTimersByTime(30)).not.toThrow();
  expect(disconnect).toHaveBeenCalled();
  stop(); container.remove(); global.ResizeObserver = original; jest.useRealTimers();
});
