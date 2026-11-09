import { act, fireEvent, render, waitFor } from '@testing-library/react';
import L from 'leaflet';
import { RadarLayers } from './RadarLayers';
import { UseRadarLoop } from './useRadarLoop';

let mockMap: L.Map;
jest.mock('react-leaflet', () => ({ useMap: () => mockMap }));
let container: HTMLDivElement;
const RealImage = window.Image;
class FrameImage {
  onload?: () => void;
  onerror?: () => void;
  set src(value: string) { Promise.resolve().then(() => value.includes('failed') ? this.onerror?.() : this.onload?.()); }
}
const loop = (id: string): any => ({ loop_id: id, bounds: [[35, -98], [36, -97]], frames: [{}, {}] });
function state(overrides: Partial<UseRadarLoop> = {}): UseRadarLoop {
  return { loop: loop('first'), visible: true, frameIndex: 0, field: 'reflectivity', compare: false, compareField: 'velocity', compareSplit: 50, opacity: .7, frameUrl: (i: number) => i === 0 ? '/loaded.png' : '/failed.png', setBuffering: jest.fn(), setFrameError: jest.fn(), setDisplayedFrameIndex: jest.fn(), ...overrides } as unknown as UseRadarLoop;
}
beforeEach(() => {
  container = document.createElement('div'); document.body.appendChild(container);
  mockMap = L.map(container, { zoomAnimation: false }).setView([35.5, -97.5], 8);
  window.Image = FrameImage as any;
});
afterEach(() => { mockMap.remove(); container.remove(); window.Image = RealImage; });

test('a failed different loop never retains the previous loop image under the new source identity', async () => {
  const radar = state();
  const view = render(<RadarLayers radar={radar} />);
  await waitFor(() => expect(container.querySelectorAll('.leaflet-image-layer')).toHaveLength(1));
  view.rerender(<RadarLayers radar={{ ...radar, loop: loop('second'), frameUrl: () => '/failed.png' }} />);
  await waitFor(() => expect(radar.setFrameError).toHaveBeenLastCalledWith(expect.stringContaining('No older product image')));
  expect(container.querySelectorAll('.leaflet-image-layer')).toHaveLength(0);
});

test('a failed later frame in the same loop preserves its last loaded image and timestamp', async () => {
  const radar = state();
  const view = render(<RadarLayers radar={radar} />);
  await waitFor(() => expect(container.querySelectorAll('.leaflet-image-layer')).toHaveLength(1));
  expect(radar.setDisplayedFrameIndex).toHaveBeenLastCalledWith(0);
  view.rerender(<RadarLayers radar={{ ...radar, frameIndex: 1 }} />);
  await waitFor(() => expect(radar.setFrameError).toHaveBeenLastCalledWith(expect.stringContaining('timestamp still describes the image shown')));
  expect(container.querySelectorAll('.leaflet-image-layer')).toHaveLength(1);
  expect(container.querySelector('img.leaflet-image-layer')?.getAttribute('src')).toBe('/loaded.png');
  expect(radar.setDisplayedFrameIndex).toHaveBeenLastCalledWith(0);
});

test('playback keeps the visible frame and zoom transform until geographic zoom completes', async () => {
  const radar = state({ frameUrl: (index) => `/frame-${index}.png` });
  const view = render(<RadarLayers radar={radar} />);
  await waitFor(() => expect(container.querySelector('img.leaflet-image-layer')?.getAttribute('src')).toBe('/frame-0.png'));
  const image = container.querySelector('img.leaflet-image-layer') as HTMLImageElement;
  act(() => { mockMap.fire('zoomstart'); });
  image.style.transform = 'translate3d(40px, 50px, 0px) scale(2)';
  view.rerender(<RadarLayers radar={{...radar, frameIndex:1}} />);
  await act(async () => { await Promise.resolve(); await Promise.resolve(); });
  expect(image.getAttribute('src')).toBe('/frame-0.png');
  expect(image.style.transform).toBe('translate3d(40px, 50px, 0px) scale(2)');
  expect(radar.setDisplayedFrameIndex).toHaveBeenLastCalledWith(0);
  act(() => { mockMap.fire('zoomend'); });
  await waitFor(() => expect(image.getAttribute('src')).toBe('/frame-1.png'));
  expect(radar.setDisplayedFrameIndex).toHaveBeenLastCalledWith(1);
  expect(container.querySelectorAll('img.leaflet-image-layer')).toHaveLength(1);
});

test('only the latest requested frame is committed after a zoom', async () => {
  const radar = state({ frameUrl: (index) => `/frame-${index}.png` });
  const view = render(<RadarLayers radar={radar} />);
  await waitFor(() => expect(container.querySelector('img.leaflet-image-layer')?.getAttribute('src')).toBe('/frame-0.png'));
  act(() => { mockMap.fire('zoomstart'); });
  view.rerender(<RadarLayers radar={{...radar, frameIndex:1}} />);
  await act(async () => { await Promise.resolve(); await Promise.resolve(); });
  view.rerender(<RadarLayers radar={{...radar, frameIndex:2}} />);
  await act(async () => { await Promise.resolve(); await Promise.resolve(); });
  act(() => { mockMap.fire('zoomend'); });
  await waitFor(() => expect(container.querySelector('img.leaflet-image-layer')?.getAttribute('src')).toBe('/frame-2.png'));
  expect(radar.setDisplayedFrameIndex).toHaveBeenLastCalledWith(2);
});

test('maximum-detail comparison loads only the requested large images instead of decoding the whole loop ahead', async () => {
  const frameUrl=jest.fn((index: number, field: string) => `/${field}-${index}.png`);
  const radar=state({loop:{...loop('maximum'),quality:'maximum',render_px:8192,frames:[{},{},{},{}]},compare:true,frameUrl});
  render(<RadarLayers radar={radar} />);
  await waitFor(() => expect(container.querySelectorAll('img.leaflet-image-layer')).toHaveLength(2));
  expect(frameUrl.mock.calls.every(([index]) => index===0)).toBe(true);
  expect(frameUrl.mock.calls.map(([,field]) => field)).toEqual(expect.arrayContaining(['reflectivity','velocity']));
});

test('rapid maximum-detail scrubbing abandons stale image requests before decoding them', async () => {
  const images: any[]=[];
  class SlowImage {
    onload: (()=>void) | null=null; onerror: (()=>void) | null=null;
    decode=jest.fn(()=>Promise.resolve()); removeAttribute=jest.fn();
    set src(_value: string){images.push(this);}
  }
  window.Image=SlowImage as any;
  const radar=state({loop:{...loop('maximum'),quality:'maximum',render_px:8192,frames:[{},{},{}]},frameUrl:(index)=>`/frame-${index}.png`});
  const view=render(<RadarLayers radar={radar} />);
  await act(async()=>{images[0].onload();});
  view.rerender(<RadarLayers radar={{...radar,frameIndex:1}} />);
  const stale=images[1],staleLoad=stale.onload;
  view.rerender(<RadarLayers radar={{...radar,frameIndex:2}} />);
  expect(stale.removeAttribute).toHaveBeenCalledWith('src');
  expect(stale.onload).toBeNull();
  await act(async()=>{staleLoad();images[2].onload();});
  expect(stale.decode).not.toHaveBeenCalled();
  expect(radar.setDisplayedFrameIndex).toHaveBeenLastCalledWith(2);
});

test('comparison seam follows the viewport while CSS zoom transforms move the raster between map events', async () => {
  const callbacks = new Map<number, FrameRequestCallback>(); let next = 0;
  const request = jest.spyOn(window, 'requestAnimationFrame').mockImplementation(callback => { callbacks.set(++next, callback); return next; });
  const cancel = jest.spyOn(window, 'cancelAnimationFrame').mockImplementation(id => { callbacks.delete(id); });
  const rect = (left: number, width: number) => ({ left, width, top: 0, height: 500, right: left + width, bottom: 500, x: left, y: 0, toJSON: () => ({}) });
  jest.spyOn(container, 'getBoundingClientRect').mockImplementation(() => rect(100, 1000));
  const radar = state({ compare: true, compareSplit: 60, frameUrl: (_index, product) => `/${product}.png` });
  const view = render(<RadarLayers radar={radar} />);
  await waitFor(() => expect(container.querySelectorAll('img.leaflet-image-layer')).toHaveLength(2));
  const [main, other] = Array.from(container.querySelectorAll('img.leaflet-image-layer')) as HTMLImageElement[];
  let rasterLeft = 200, rasterWidth = 1000;
  for (const image of [main, other]) jest.spyOn(image, 'getBoundingClientRect').mockImplementation(() => rect(rasterLeft, rasterWidth));
  act(() => { mockMap.fire('zoomstart'); });
  const tick = () => act(() => { const pending = Array.from(callbacks.values()); callbacks.clear(); pending.forEach(callback => callback(0)); });
  tick();
  expect(main.style.clipPath).toBe('inset(0 50% 0 0)');
  expect(other.style.clipPath).toBe('inset(0 0 0 50%)');
  // No move/zoom event occurs while the browser interpolates this transform.
  rasterLeft = -100; rasterWidth = 2000;
  tick();
  expect(main.style.clipPath).toBe('inset(0 60% 0 0)');
  expect(other.style.clipPath).toBe('inset(0 0 0 40%)');
  act(() => { mockMap.fire('zoomend'); });
  expect(callbacks.size).toBe(0);
  view.unmount(); request.mockRestore(); cancel.mockRestore();
});

test('opacity and split changes update loaded HD images without another image request or decode', async () => {
  const images: any[] = [];
  class DecodedImage extends FrameImage {
    decode = jest.fn(() => Promise.resolve());
    constructor() { super(); images.push(this); }
  }
  window.Image = DecodedImage as any;
  const radar = state({ loop: { ...loop('maximum'), render_px: 8192 }, compare: true, frameUrl: (_index, product) => `/${product}.png` });
  const view = render(<RadarLayers radar={radar} />);
  await waitFor(() => expect(container.querySelectorAll('img.leaflet-image-layer')).toHaveLength(2));
  expect(images).toHaveLength(2);
  view.rerender(<RadarLayers radar={{ ...radar, opacity: .3, compareSplit: 75 }} />);
  expect(images).toHaveLength(2);
  expect(images.every(image => image.decode.mock.calls.length === 1)).toBe(true);
  for (const image of Array.from(container.querySelectorAll('img.leaflet-image-layer'))) expect((image as HTMLElement).style.opacity).toBe('0.3');
});

test('exiting comparison during an outstanding zoom decode cannot restore the other product', async () => {
  const images: any[] = [];
  class SlowImage {
    onload: (() => void) | null = null; onerror: (() => void) | null = null;
    removeAttribute = jest.fn(); decode = jest.fn(() => Promise.resolve());
    value = ''; set src(value: string) { this.value = value; images.push(this); }
  }
  window.Image = SlowImage as any;
  const radar = state({ loop: { ...loop('maximum'), render_px: 8192 }, compare: true, frameUrl: (index, product) => `/${product}-${index}.png` });
  const view = render(<RadarLayers radar={radar} />);
  await act(async () => { images[0].onload(); images[1].onload(); });
  expect(container.querySelectorAll('img.leaflet-image-layer')).toHaveLength(2);
  act(() => { mockMap.fire('zoomstart'); });
  view.rerender(<RadarLayers radar={{ ...radar, frameIndex: 1 }} />);
  const staleLoads = images.slice(2).map(image => image.onload);
  view.rerender(<RadarLayers radar={{ ...radar, frameIndex: 1, compare: false }} />);
  expect(container.querySelector('img[src*="velocity"]')).toBeNull();
  await act(async () => { staleLoads.forEach(load => load()); images[4].onload(); });
  act(() => { mockMap.fire('zoomend'); });
  await waitFor(() => expect(container.querySelectorAll('img.leaflet-image-layer')).toHaveLength(1));
  const selected = container.querySelector('img.leaflet-image-layer') as HTMLImageElement;
  expect(selected.getAttribute('src')).toBe('/reflectivity-1.png');
  expect(selected.style.clipPath).toBe('');
  expect(images[2].decode).not.toHaveBeenCalled(); expect(images[3].decode).not.toHaveBeenCalled();
});

test('the map comparison exit selects the main product without sending a map annotation click', async () => {
  const showProduct = jest.fn(), mapClick = jest.fn();
  mockMap.on('click', mapClick);
  const radar = state({ compare: true, frameUrl: (_index, product) => `/${product}.png`, showProduct } as Partial<UseRadarLoop>);
  const wrapper = document.createElement('div'); container.appendChild(wrapper);
  const view = render(<RadarLayers radar={radar} />, { container: wrapper });
  fireEvent.click(view.getByRole('button', { name: 'Single product' }));
  expect(showProduct).toHaveBeenCalledWith('reflectivity');
  expect(mapClick).not.toHaveBeenCalled();
});
