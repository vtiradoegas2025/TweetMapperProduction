import { api } from '../../../services/api';
import { RadarDisplayTiles, RadarFieldKey } from '../../../types';

export interface PreparedRadarTiles extends RadarDisplayTiles {
  status: 'ready'; max_native_zoom: number; source_width: number; source_height: number; source_sha256: string;
}

// Only small immutable descriptors are retained. Tile bitmaps remain under the
// browser/Leaflet viewport cache; no full-resolution image or frame array lives here.
const ready = new Map<string, PreparedRadarTiles>();
export function radarResourceUrl(path: string): string {
  const base = String(api?.defaults?.baseURL || '/api').replace(/\/$/, '');
  if (!path.startsWith('/api/radar/')) throw new Error('Invalid radar display URL');
  return base + path.slice(4);
}
export function displayTemplate(template: string, frame: number, field: RadarFieldKey): string {
  return radarResourceUrl(template.replace('{frame}', String(frame)).replace('{field}', encodeURIComponent(field)));
}
export function forgetPreparedRadarTiles(display:RadarDisplayTiles,frame:number,field:RadarFieldKey):void {
  ready.delete(displayTemplate(display.prepare_url_template,frame,field));
}
export function aborted(): DOMException { return new DOMException('Radar display cancelled', 'AbortError'); }
function delay(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) { reject(aborted()); return; }
    const stop = () => { clearTimeout(timer); signal.removeEventListener('abort',stop); reject(aborted()); };
    const timer = setTimeout(() => { signal.removeEventListener('abort',stop); resolve(); },ms);
    signal.addEventListener('abort',stop,{once:true});
  });
}

export async function prepareRadarTiles(display: RadarDisplayTiles, frame: number, field: RadarFieldKey, signal: AbortSignal): Promise<PreparedRadarTiles> {
  const url = displayTemplate(display.prepare_url_template,frame,field);
  if (signal.aborted) throw aborted();
  const cached = ready.get(url);
  if (cached?.version === display.version) { ready.delete(url);ready.set(url,cached);return cached; }
  const deadline = Date.now()+5*60*1000;
  while (Date.now()<deadline) {
    const response = await fetch(url,{credentials:'include',cache:'no-store',signal});
    const body = await response.json();
    if (response.status===200 && body.success && body.status==='ready') {
      if (body.scheme!=='leaflet-mercator' || body.tile_size!==512 || !Number.isInteger(body.max_native_zoom) || body.max_native_zoom<0 || body.max_native_zoom>24 || !body.url_template || !body.bounds) throw new Error('The radar display cache returned invalid metadata.');
      const result = body as PreparedRadarTiles;
      ready.set(url,result);while(ready.size>512)ready.delete(ready.keys().next().value!);
      return result;
    }
    if (response.status===202 || ((response.status===503 || response.status===429) && body.retryable===true)) {
      const seconds = Number(response.headers.get('Retry-After') || '1');
      await delay(Math.min(5000,Math.max(400,Number.isFinite(seconds)?seconds*1000:1000)),signal);
      continue;
    }
    throw new Error(body.error || 'The saved radar display could not be prepared.');
  }
  throw new Error('The saved radar display is still preparing. Reopen the saved loop to check again.');
}
