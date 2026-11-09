import type L from 'leaflet';

/** Invalidate Leaflet 1.9.4's pending CSS zoom completion on route teardown. */
export function protectMapTeardown(map: L.Map | null): void {
  if (!map) return;
  map.once('unload', () => {
    // Leaflet's 250ms transition fallback has no stored timer handle. unload
    // fires before remove() deletes _mapPane; marking the animation inactive
    // makes that callback return before it accesses the deleted pane.
    // Do not call map.stop()/setView() here: React may already be removing it.
    const animation = map as L.Map & { _animatingZoom?: boolean; _tempFireZoomEvent?: boolean };
    animation._animatingZoom = false;
    delete animation._tempFireZoomEvent;
  });
}

/** Leaflet's window listener misses sidebar/fullscreen container-only changes. */
export function observeMapResize(map: L.Map): () => void {
  if (typeof ResizeObserver === 'undefined') return () => {};
  let stopped = false;
  let frame: number | null = null;
  const observer = new ResizeObserver(() => {
    if (stopped || frame != null) return;
    frame = requestAnimationFrame(() => {
      frame = null;
      if (!stopped) map.invalidateSize({ animate: false });
    });
  });
  observer.observe(map.getContainer());
  const stop = () => {
    stopped = true; observer.disconnect();
    if (frame != null) cancelAnimationFrame(frame);
    frame = null;
  };
  map.on('unload', stop);
  return () => { stop(); map.off('unload', stop); };
}
