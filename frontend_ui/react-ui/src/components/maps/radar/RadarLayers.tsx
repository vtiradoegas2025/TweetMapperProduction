/** Bounded prefetch, synchronized loaded timestamps, and private product comparison. */
import { useCallback, useEffect, useLayoutEffect, useRef } from 'react';
import { useMap } from 'react-leaflet';
import L from 'leaflet';
import { UseRadarLoop } from './useRadarLoop';
import { RadarFieldKey } from '../../../types';
import { formatRadarTime } from './radarTimes';
import { RadarTiledLayers } from './RadarTiledLayers';
const RADAR_PANE = 'radarPane';
const labels: Record<RadarFieldKey, string> = { reflectivity: 'Reflectivity', velocity: 'Velocity', cc: 'CC', zdr: 'ZDR' };
const RasterRadarLayers = ({ radar }: { radar: UseRadarLoop }) => {
  const map = useMap();
  const left = useRef<L.ImageOverlay | null>(null);
  const right = useRef<L.ImageOverlay | null>(null);
  const { loop, frameIndex, field, visible, opacity, frameUrl, compare, compareField, compareSplit } = radar;
  const latest = useRef(radar); latest.current = radar;
  const sequence = useRef(0);
  const shownProducts = useRef<string | null>(null);
  const zooming = useRef(false);
  const pendingCommit = useRef<(() => void) | null>(null);
  const clip = useCallback(() => {
    const boundary = map.getContainer().getBoundingClientRect();
    const split = boundary.left + boundary.width * (latest.current.compareSplit ?? 50) / 100;
    for (const [overlay, side] of [[left.current, 'left'], [right.current, 'right']] as const) {
      const element = overlay?.getElement(); if (!element) continue;
      const box = element.getBoundingClientRect();
      const percent = box.width ? Math.max(0, Math.min(100, (split - box.left) / box.width * 100)) : 50;
      element.style.clipPath = latest.current.compare && right.current ? side === 'left' ? `inset(0 ${100 - percent}% 0 0)` : `inset(0 0 0 ${percent}%)` : '';
    }
  }, [map]);
  useEffect(() => {
    if (!map.getPane(RADAR_PANE)) { const pane = map.createPane(RADAR_PANE); pane.style.zIndex = '250'; pane.style.pointerEvents = 'none'; }
    let animation: number | null = null;
    // Leaflet animates the raster with a CSS transform between zoom events.
    // Keep the comparison seam fixed to the viewport throughout that transform.
    const tick = () => {
      animation = null;
      clip();
      if (zooming.current && latest.current.compare) animation = requestAnimationFrame(tick);
    };
    const start = () => {
      zooming.current = true;
      if (latest.current.compare && animation === null) animation = requestAnimationFrame(tick);
    };
    const finish = () => {
      zooming.current = false;
      if (animation !== null) cancelAnimationFrame(animation);
      animation = null;
      const commit = pendingCommit.current; pendingCommit.current = null; commit?.();
      clip();
    };
    map.on('zoomstart', start); map.on('zoomend', finish);
    map.on('move resize', clip);
    return () => {
      map.off('zoomstart', start); map.off('zoomend', finish); map.off('move resize', clip);
      if (animation !== null) cancelAnimationFrame(animation);
      zooming.current = false; pendingCommit.current = null;
    };
  }, [map, clip]);
  useLayoutEffect(() => {
    // Never show the comparison product unmasked while a single-product frame
    // is loading, including when its decode finishes during a zoom.
    if (!compare || !visible) { right.current?.remove(); right.current = null; }
    left.current?.setOpacity(opacity); right.current?.setOpacity(opacity);
    clip();
  }, [compare, visible, opacity, compareSplit, clip]);
  // Bound predicted decoded RGBA memory, not only compressed PNG bytes. An
  // 8192px frame can exceed 256MB; maximum-detail loops load on demand.
  useEffect(() => {
    if (!loop || !visible || loop.frames.length < 2) return;
    const products = compare ? [field, compareField] : [field];
    const pixels = loop.render_px || (loop.quality === 'maximum' ? 8192 : loop.quality === 'analysis' ? 2000 : 1000);
    const frameBytes = Math.max(1, pixels * pixels * 4 * products.length);
    const ahead = Math.min(3, loop.frames.length - 1, Math.max(0, Math.floor(192 * 1024 * 1024 / frameBytes) - 1));
    const prefetched: HTMLImageElement[] = [];
    for (let offset = 1; offset <= ahead; offset++) {
      const index = (frameIndex + offset + loop.frames.length) % loop.frames.length;
      for (const product of products) { const url = frameUrl(index, product); if (url) { const image = new Image(); prefetched.push(image); image.src = url; } }
    }
    return () => { for (const image of prefetched) image.removeAttribute?.('src'); };
  }, [loop, visible, frameIndex, field, compare, compareField, frameUrl]);
  useEffect(() => {
    const version = ++sequence.current;
    const current = () => version === sequence.current && latest.current.visible === visible && latest.current.loop?.loop_id === loop?.loop_id
      && latest.current.frameIndex === frameIndex && latest.current.field === field && latest.current.compare === compare
      && (!compare || latest.current.compareField === compareField);
    const mainUrl = visible && loop ? frameUrl(frameIndex, field) : null;
    const otherUrl = visible && loop && compare ? frameUrl(frameIndex, compareField) : null;
    if (!mainUrl || !loop) {
      left.current?.remove(); left.current = null; right.current?.remove(); right.current = null;
      latest.current.setBuffering(false);
      latest.current.setFrameError(visible && loop ? `${labels[field]} is unavailable for this volume.` : null);
      latest.current.setDisplayedFrameIndex(frameIndex);
      return;
    }
    const requestedProducts = `${loop.loop_id}:${field}:${compare ? compareField : 'single'}`;
    if (shownProducts.current !== requestedProducts) { left.current?.remove(); left.current = null; right.current?.remove(); right.current = null; }
    latest.current.setBuffering(true);
    const loadingImages: HTMLImageElement[] = [];
    const load = (url: string) => new Promise<void>((resolve, reject) => {
      const image = new Image();
      loadingImages.push(image);
      image.onload = () => {
        if (!current()) { resolve(); return; }
        if (typeof image.decode === 'function') image.decode().then(resolve, () => reject(new Error('Radar frame could not be decoded.')));
        else resolve();
      };
      image.onerror = () => reject(new Error('Radar frame could not be loaded.'));
      image.src = url;
    });
    Promise.all([load(mainUrl), ...(otherUrl ? [load(otherUrl)] : [])]).then(() => {
      const commit = () => {
      if (!current()) return;
      const bounds = L.latLngBounds(loop.bounds);
      const apply = (holder: typeof left, url: string) => {
        if (!holder.current) holder.current = L.imageOverlay(url, bounds, { opacity: latest.current.opacity, interactive: false, pane: RADAR_PANE }).addTo(map);
        else {
          // setBounds resets Leaflet's image transform; doing it for every
          // frame can snap an image out of an in-progress zoom animation.
          if (!holder.current.getBounds().equals(bounds)) holder.current.setBounds(bounds);
          holder.current.setUrl(url); holder.current.setOpacity(latest.current.opacity);
        }
      };
      apply(left, mainUrl);
      shownProducts.current = requestedProducts;
      if (otherUrl) apply(right, otherUrl); else { right.current?.remove(); right.current = null; }
      latest.current.setDisplayedFrameIndex(frameIndex); latest.current.setBuffering(false);
      latest.current.setFrameError(compare && !otherUrl ? `${labels[compareField]} is unavailable for this volume.` : null);
      clip();
      };
      if (!current()) return;
      // Let Leaflet finish its geographic transform before committing a new
      // image. Keep the timestamp with the frame that is actually visible.
      if (zooming.current) pendingCommit.current = commit;
      else commit();
    }).catch(() => { if (current()) { latest.current.setBuffering(false); latest.current.setFrameError(left.current ? 'The requested radar frame did not load. The timestamp still describes the image shown.' : 'The requested radar products did not load. No older product image is being shown.'); } });
    return () => {
      sequence.current += 1; pendingCommit.current = null;
      for (const image of loadingImages) { image.onload = null; image.onerror = null; image.removeAttribute?.('src'); }
    };
  }, [map, loop, frameIndex, field, visible, frameUrl, compare, compareField, clip]);
  useLayoutEffect(() => () => { sequence.current += 1; left.current?.remove(); right.current?.remove(); }, []);
  const comparisonBadge = useCallback((element: HTMLDivElement | null) => {
    if (element) { L.DomEvent.disableClickPropagation(element); L.DomEvent.disableScrollPropagation(element); }
  }, []);
  const shownFrame = loop?.frames[radar.displayedFrameIndex ?? frameIndex];
  const productLabel = (product: RadarFieldKey) => `${labels[product]} · ${formatRadarTime(shownFrame?.processing_by_field?.[product]?.sweep_start_time) || 'Sweep time not recorded'}`;
  const showSingleProduct = () => {
    const current = latest.current as UseRadarLoop & { showProduct?: (product: RadarFieldKey) => void };
    if (current.showProduct) current.showProduct(current.field); else current.setCompare(false);
  };
  return compare && visible ? <div ref={comparisonBadge} className="radar-comparison-labels"><span>{productLabel(field)}</span><span>{productLabel(compareField)}</span><button type="button" className="radar-comparison-exit" onClick={showSingleProduct}>Single product</button></div> : null;
};

export const RadarLayers = ({radar}:{radar:UseRadarLoop}) => radar.loop?.display_tiles
  ? <RadarTiledLayers radar={radar} display={radar.loop.display_tiles} />
  : <RasterRadarLayers radar={radar} />;
