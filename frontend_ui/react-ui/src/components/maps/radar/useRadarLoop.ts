import { browserStorage } from '../../../utils/browserStorage';
/**
 * useRadarLoop — owns post-event radar state for the Deployment Map.
 *
 * Lists candidate WSR-88D sites for the domain + event window, starts a
 * background render job (polled), loads the resulting immutable loop snapshot,
 * and drives client-side playback (frame index / play / fps). Per-user view
 * prefs (selected field, opacity, fps, visibility) live in localStorage. Radar
 * frames are served as PNG assets and swapped imperatively by RadarLayers, so
 * playback never re-renders the map (pan/zoom/filters preserved).
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { radarAPI, jobsAPI } from '../../../services/api';
import { RadarCandidates, RadarFieldKey, RadarLoop, RadarLoopEntry, RadarQuality, RadarReflectivityDisplay, RadarReflectivityFloor } from '../../../types';
import { DEFAULT_REFLECTIVITY_FLOOR, normalizeReflectivityFloor } from './radarReflectivity';
import { apiErrorMessage } from '../../../utils/apiError';

const POLL_JOB_MS = 2000;
const POLL_JOB_MAX_MS = 10 * 60 * 1000; // radar renders can take a couple minutes
const POLL_HD_JOB_MAX_MS = 30 * 60 * 1000; // detailed archived loops also wait for the shared renderer
const DEFAULT_FPS = 3;
const DEFAULT_OPACITY = 0.75;

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

function readJson<T>(key: string, fallback: T): T {
  try {
    const raw = browserStorage.getItem(key);
    if (raw != null) return JSON.parse(raw) as T;
  } catch { /* ignore */ }
  return fallback;
}
function writeJson(key: string, value: unknown): void {
  try { browserStorage.setItem(key, JSON.stringify(value)); } catch { /* ignore */ }
}

interface RenderOptions {
  force_refresh?: boolean;
  site?: string;
  start?: string;
  end?: string;
  fields?: RadarFieldKey[];
  tilt?: number;
  max_frames?: number;
  quality?: RadarQuality;
}

interface PendingRadarRender {
  job_id: string; quality?: RadarQuality; site?: string; previous_loop_id: string | null;
  domain_version: string; adopt_result: boolean; show_when_done: boolean;
}
interface RadarViewIntent { id:string; patch:Record<string,any>; baseView?:Record<string,any>; blocked?:boolean }
const PREFERENCE_KEYS=['radar_field','radar_opacity','radar_visible','radar_fps','radar_compare','radar_compare_field','radar_compare_split','radar_reflectivity_floor'];

export interface RadarEventWindow {
  start?: string | null;
  end?: string | null;
}

export interface UseRadarLoop {
  loop: RadarLoop | null;
  candidates: RadarCandidates | null;
  loops: RadarLoopEntry[];
  loading: boolean;
  sitesLoading?: boolean;
  rendering: boolean;
  renderSite?: string | null;
  progress: { current: number; total: number; status?: string } | null;
  error: string | null;
  visible: boolean;
  setVisible: (v: boolean) => void;
  field: RadarFieldKey;
  setField: (f: RadarFieldKey) => void;
  showProduct?: (f: RadarFieldKey) => void;
  opacity: number;
  setOpacity: (v: number) => void;
  compare: boolean;
  setCompare: (value: boolean) => void;
  compareField: RadarFieldKey;
  setCompareField: (value: RadarFieldKey) => void;
  compareSplit: number;
  setCompareSplit: (value: number) => void;
  reflectivityFloor?: RadarReflectivityFloor;
  setReflectivityFloor?: (value: RadarReflectivityFloor) => void;
  reflectivityDisplay?: RadarReflectivityDisplay | null;
  setReflectivityDisplay?: (value: RadarReflectivityDisplay | null) => void;
  displayedFrameIndex: number;
  setDisplayedFrameIndex: (value: number) => void;
  buffering: boolean;
  setBuffering: (value: boolean) => void;
  frameError: string | null;
  setFrameError: (value: string | null) => void;
  frameIndex: number;
  setFrameIndex: (i: number) => void;
  playing: boolean;
  togglePlay: () => void;
  fps: number;
  setFps: (n: number) => void;
  render: (opts?: RenderOptions) => Promise<void>;
  reload: () => Promise<void>;
  activateLoop: (loopId: string) => Promise<void>;
  selectSite: (site: string, domainBounds?: number[] | null) => Promise<boolean>;
  frameUrl: (frameIndex: number, field: RadarFieldKey) => string | null;
  legendUrl: (field: RadarFieldKey) => string | null;
}

export function useRadarLoop(projectKey: string | undefined, eventWindow?: RadarEventWindow, personal?: { initialLoopId?: string | null; preferences?: Record<string, any>; viewRestored?: boolean; canRender?: boolean; contextReady?: boolean; domainVersion?: string; onViewChange?: (patch: Record<string, any>, replay?: { baseView?: Record<string, any> }) => void | Promise<boolean | void | 'conflict'> }): UseRadarLoop {
  const personalRef = useRef(personal); personalRef.current = personal;
  const projectScope = useRef(projectKey); projectScope.current = projectKey;
  const canRenderNow = useCallback(() => personalRef.current?.canRender !== false, []);
  const viewRestored = personal?.viewRestored !== false;
  const hydrated = useRef(false);
  const pinnedRef = useRef<string | null>(null);
  const loadSequence = useRef(0);
  const availabilitySequence=useRef(0);
  const monitor = useRef<{ id: string } | null>(null);
  const resumeChecked = useRef<string | null>(null);
  const [loop, setLoop] = useState<RadarLoop | null>(null);
  const [candidates, setCandidates] = useState<RadarCandidates | null>(null);
  const [loops, setLoops] = useState<RadarLoopEntry[]>([]);
  const [loading, setLoading] = useState(false);
  const [sitesLoading,setSitesLoading]=useState(false);
  const [availabilityError,setAvailabilityError]=useState<string|null>(null);
  const [rendering, setRendering] = useState(false);
  const [renderSite,setRenderSite]=useState<string|null>(null);
  const [progress, setProgress] = useState<{ current: number; total: number; status?: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [visible, setVisibleState] = useState(false);
  const [field, setFieldState] = useState<RadarFieldKey>('reflectivity');
  const [opacity, setOpacityState] = useState(DEFAULT_OPACITY);
  const [compare, setCompareState] = useState(false);
  const [compareField, setCompareFieldState] = useState<RadarFieldKey>('velocity');
  const [compareSplit, setCompareSplitState] = useState(50);
  const [reflectivityFloor, setReflectivityFloorState] = useState<RadarReflectivityFloor>(DEFAULT_REFLECTIVITY_FLOOR);
  const [reflectivityDisplay, setReflectivityDisplay] = useState<RadarReflectivityDisplay | null>(null);
  const [displayedFrameIndex, setDisplayedFrameIndex] = useState(0);
  const [buffering, setBuffering] = useState(false);
  const [frameError, setFrameError] = useState<string | null>(null);
  const [frameIndex, setFrameIndex] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [fps, setFpsState] = useState(DEFAULT_FPS);
  const eventStart = eventWindow?.start || undefined;
  const eventEnd = eventWindow?.end || undefined;
  const preferenceIntent = useRef(0);
  const immediatePreferences = useRef<string | null>(null);
  const livePreferences = useRef<Record<string, any>>({});
  livePreferences.current = { radar_field: field, radar_opacity: opacity, radar_visible: visible,
    radar_fps: fps, radar_compare: compare, radar_compare_field: compareField, radar_compare_split: compareSplit, radar_reflectivity_floor: reflectivityFloor };
  const persistPreferencesNow = useCallback((patch: Record<string, any>, replay?: { baseView?: Record<string, any> }) => {
    if(!projectKey)return;
    preferenceIntent.current += 1;
    const key=`radar:view-intent:${projectKey}`;
    const saved=readJson<RadarViewIntent|null>(key,null);
    const pending=saved?.blocked?null:saved;
    const next:Record<string,any> = { ...(pending?.patch||{}),...livePreferences.current,...(pinnedRef.current?{radar_loop_id:pinnedRef.current}:{}), ...patch };
    livePreferences.current = next;
    immediatePreferences.current = JSON.stringify(Object.fromEntries(PREFERENCE_KEYS.map(name=>[name,next[name]])));
    const intent:RadarViewIntent={id:`${Date.now()}-${preferenceIntent.current}-${Math.random()}`,patch:next,
      baseView:replay?replay.baseView:(personalRef.current?.preferences||{})};
    writeJson(key,intent);
    const saving=replay?personalRef.current?.onViewChange?.(next,replay):personalRef.current?.onViewChange?.(next);
    if(saving&&typeof saving.then==='function')void saving.then(accepted=>{
      if(readJson<RadarViewIntent|null>(key,null)?.id!==intent.id)return;
      if(accepted==='conflict')writeJson(key,{...intent,blocked:true});
      else if(accepted!==false)writeJson(key,null);
    }).catch(()=>{});
  }, [projectKey]);

  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; loadSequence.current += 1; monitor.current = null; };
  }, []);

  // Per-user prefs whenever the project changes.
  useEffect(() => {
    if (!projectKey) return;
    hydrated.current = false;
    const saved=readJson<RadarViewIntent|null>(`radar:view-intent:${projectKey}`,null);
    const pending=saved?.blocked?null:saved;
    pinnedRef.current = saved?.blocked ? personalRef.current?.initialLoopId ?? null
      : pending?.patch?.radar_loop_id || personalRef.current?.initialLoopId || readJson<string | null>(`radar:pin:${projectKey}`, null);
    setVisibleState(readJson<boolean>(`radar:visible:${projectKey}`, false));
    setFieldState(readJson<RadarFieldKey>(`radar:field:${projectKey}`, 'reflectivity'));
    setOpacityState(readJson<number>(`radar:opacity:${projectKey}`, DEFAULT_OPACITY));
    setFpsState(readJson<number>(`radar:fps:${projectKey}`, DEFAULT_FPS));
    setCompareState(readJson<boolean>(`radar:compare:${projectKey}`, false));
    setCompareFieldState(readJson<RadarFieldKey>(`radar:compareField:${projectKey}`, 'velocity'));
    setCompareSplitState(readJson<number>(`radar:compareSplit:${projectKey}`, 50));
    setReflectivityFloorState(normalizeReflectivityFloor(readJson<unknown>(`radar:reflectivityFloor:${projectKey}`, DEFAULT_REFLECTIVITY_FLOOR)));
  }, [projectKey]);

  // Restore once; subsequent personal-view responses may acknowledge an older
  // autosave while the analyst has already selected a different product.
  useEffect(() => {
    if (!viewRestored || hydrated.current) return;
    hydrated.current = true;
    const saved=projectKey?readJson<RadarViewIntent|null>(`radar:view-intent:${projectKey}`,null):null;
    const pending=saved?.blocked?null:saved;
    if(saved?.blocked){
      pinnedRef.current=personalRef.current?.initialLoopId??null;
      if(projectKey)writeJson(`radar:pin:${projectKey}`,pinnedRef.current);
      // Retire rejected fallback values too; they must not return after the
      // safe canonical view is acknowledged and this journal entry clears.
      if(projectKey)Object.entries({visible:false,field:'reflectivity',opacity:DEFAULT_OPACITY,fps:DEFAULT_FPS,
        compare:false,compareField:'velocity',compareSplit:50,reflectivityFloor:DEFAULT_REFLECTIVITY_FLOOR}).forEach(([key,value])=>writeJson(`radar:${key}:${projectKey}`,value));
      setVisibleState(false);setFieldState('reflectivity');setOpacityState(DEFAULT_OPACITY);setFpsState(DEFAULT_FPS);
      setCompareState(false);setCompareFieldState('velocity');setCompareSplitState(50);
      setReflectivityFloorState(DEFAULT_REFLECTIVITY_FLOOR);
    }
    if (pending?.patch?.radar_loop_id) pinnedRef.current=pending.patch.radar_loop_id;
    else if (personalRef.current?.initialLoopId) pinnedRef.current = personalRef.current.initialLoopId;
    const prefs = {...(personalRef.current?.preferences||{}),...(pending?.patch||{})};
    if (!prefs) return;
    if (['reflectivity','velocity','cc','zdr'].includes(prefs.radar_field)) setFieldState(prefs.radar_field);
    if (typeof prefs.radar_opacity === 'number') setOpacityState(Math.max(0, Math.min(1, prefs.radar_opacity)));
    if (typeof prefs.radar_visible === 'boolean') setVisibleState(prefs.radar_visible);
    if (typeof prefs.radar_fps === 'number') setFpsState(Math.max(1, Math.min(12, prefs.radar_fps)));
    if (typeof prefs.radar_compare === 'boolean') setCompareState(prefs.radar_compare);
    if (['reflectivity','velocity','cc','zdr'].includes(prefs.radar_compare_field)) setCompareFieldState(prefs.radar_compare_field);
    if (typeof prefs.radar_compare_split === 'number') setCompareSplitState(Math.max(0, Math.min(100, prefs.radar_compare_split)));
    const floor = normalizeReflectivityFloor(prefs.radar_reflectivity_floor);
    setReflectivityFloorState(floor);
    livePreferences.current = { ...livePreferences.current, radar_reflectivity_floor: floor };
    if(pending)persistPreferencesNow({ ...pending.patch, radar_reflectivity_floor: floor },{baseView:pending.baseView});
  }, [projectKey, viewRestored,persistPreferencesNow]);

  const reload = useCallback(async () => {
    if (!projectKey || !viewRestored) return;
    setLoading(true);
    const sequence = ++loadSequence.current;
    const availability=++availabilitySequence.current;
    setSitesLoading(true);
    // Archive discovery is optional live metadata. Never hold saved evidence
    // behind a slow external availability check when reopening the map.
    radarAPI.sites(projectKey,{start:eventStart,end:eventEnd}).then(response=>{
      if(!mounted.current||availability!==availabilitySequence.current||projectScope.current!==projectKey)return;
      if(response.data?.success){setCandidates(response.data);setAvailabilityError(null);}
    }).catch(failure=>{
      if(mounted.current&&availability===availabilitySequence.current&&projectScope.current===projectKey)
        setAvailabilityError(failure?.response?.data?.error||'Radar availability could not be checked. Saved loops remain available.');
    }).finally(()=>{
      if(mounted.current&&availability===availabilitySequence.current&&projectScope.current===projectKey)setSitesLoading(false);
    });
    try {
      const [loopRes, listRes] = await Promise.allSettled([
        radarAPI.get(projectKey, pinnedRef.current || undefined),
        radarAPI.listLoops(projectKey),
      ]);
      if (!mounted.current || sequence !== loadSequence.current) return;
      if (loopRes.status === 'fulfilled' && loopRes.value.data?.success) {
        setLoop(loopRes.value.data.loop);
        if (!pinnedRef.current && loopRes.value.data.loop) { pinnedRef.current = loopRes.value.data.loop.loop_id; writeJson(`radar:pin:${projectKey}`, pinnedRef.current); personalRef.current?.onViewChange?.({ radar_loop_id: pinnedRef.current }); }
      }
      if (listRes.status === 'fulfilled' && listRes.value.data?.success) setLoops(listRes.value.data.loops || []);
      // Live availability may be unavailable or blocked for an unexecuted
      // draft. That must not discard successfully loaded frozen history.
      if (loopRes.status === 'rejected' || listRes.status === 'rejected') {
        setError('Some saved radar data could not be loaded.');
      } else {
        setError(null);
      }
    } catch (e) {
      if (mounted.current && sequence === loadSequence.current) {
        console.warn('[radar] failed to load radar data', e);
        setError('Could not load radar data.');
      }
    } finally {
      if (mounted.current && sequence === loadSequence.current) setLoading(false);
    }
  }, [projectKey, eventStart, eventEnd, viewRestored]);

  useEffect(() => { reload(); }, [reload]);
  useEffect(() => {
    if (!projectKey || !viewRestored) return;
    const patch = { radar_field: field, radar_opacity: opacity, radar_visible: visible, radar_fps: fps,
      radar_compare: compare, radar_compare_field: compareField, radar_compare_split: compareSplit, radar_reflectivity_floor: reflectivityFloor };
    const savedImmediately = immediatePreferences.current === JSON.stringify(patch);
    immediatePreferences.current = null;
    if (savedImmediately) return;
    const intent = preferenceIntent.current;
    const timer = setTimeout(() => {
      if (intent === preferenceIntent.current && projectScope.current === projectKey) persistPreferencesNow(patch);
    }, 650);
    return () => clearTimeout(timer);
  }, [projectKey, field, opacity, visible, fps, compare, compareField, compareSplit, reflectivityFloor, viewRestored,persistPreferencesNow]);

  // Reset playback when the active loop changes; clamp current frame.
  useEffect(() => {
    setFrameIndex(0);
    setDisplayedFrameIndex(0);
    setFrameError(null);
    setPlaying(false);
    setReflectivityDisplay(null);
  }, [loop?.loop_id]);

  // Never outrun a large image's decode/zoom commit. Each source scan must be
  // visible before the playback clock requests the next one.
  useEffect(() => {
    if (!playing || !loop || loop.frames.length < 2 || buffering || displayedFrameIndex !== frameIndex) return;
    const id = window.setTimeout(() => {
      setFrameIndex((i) => (i + 1) % loop.frames.length);
    }, Math.max(80, Math.round(1000 / Math.max(1, fps))));
    return () => window.clearTimeout(id);
  }, [playing, fps, loop, buffering, displayedFrameIndex, frameIndex]);

  const setVisible = useCallback((v: boolean) => {
    if (projectKey) writeJson(`radar:visible:${projectKey}`, v);
    setVisibleState(v);
    persistPreferencesNow({radar_visible:v});
    if (projectKey) {
      const pending=readJson<PendingRadarRender|null>(`radar:job:${projectKey}`,null);
      if(pending)writeJson(`radar:job:${projectKey}`,{...pending,show_when_done:v});
    }
  }, [projectKey,persistPreferencesNow]);

  const setField = useCallback((f: RadarFieldKey) => {
    if (projectKey) writeJson(`radar:field:${projectKey}`, f);
    setFieldState(f);
    persistPreferencesNow({ radar_field: f });
  }, [projectKey, persistPreferencesNow]);

  const showProduct = useCallback((f: RadarFieldKey) => {
    if (projectKey) { writeJson(`radar:field:${projectKey}`, f); writeJson(`radar:compare:${projectKey}`, false); writeJson(`radar:visible:${projectKey}`,true); }
    setFieldState(f); setCompareState(false); setVisibleState(true);
    persistPreferencesNow({ radar_field: f, radar_compare: false, radar_visible:true });
  }, [projectKey, persistPreferencesNow]);

  const setOpacity = useCallback((v: number) => {
    if (projectKey) writeJson(`radar:opacity:${projectKey}`, v);
    setOpacityState(v);
  }, [projectKey]);

  const setFps = useCallback((n: number) => {
    if (projectKey) writeJson(`radar:fps:${projectKey}`, n);
    setFpsState(n);
    persistPreferencesNow({radar_fps:n});
  }, [projectKey,persistPreferencesNow]);

  const setCompare = useCallback((value: boolean) => { setCompareState(value); if (projectKey) writeJson(`radar:compare:${projectKey}`, value); persistPreferencesNow({ radar_compare: value }); }, [projectKey, persistPreferencesNow]);
  const setCompareField = useCallback((value: RadarFieldKey) => { setCompareFieldState(value); if (projectKey) writeJson(`radar:compareField:${projectKey}`, value); persistPreferencesNow({ radar_compare_field: value }); }, [projectKey, persistPreferencesNow]);
  const setCompareSplit = useCallback((value: number) => { const clamped = Math.max(0, Math.min(100, value)); setCompareSplitState(clamped); if (projectKey) writeJson(`radar:compareSplit:${projectKey}`, clamped); }, [projectKey]);
  const setReflectivityFloor = useCallback((value: RadarReflectivityFloor) => {
    const floor = normalizeReflectivityFloor(value);
    setReflectivityFloorState(floor);
    if (projectKey) writeJson(`radar:reflectivityFloor:${projectKey}`, floor);
    persistPreferencesNow({ radar_reflectivity_floor: floor });
  }, [projectKey, persistPreferencesNow]);
  const togglePlay = useCallback(() => setPlaying((p) => !p), []);

  const cancelResultAdoption = useCallback(() => {
    if (!projectKey) return;
    const pending=readJson<PendingRadarRender|null>(`radar:job:${projectKey}`,null);
    if(pending)writeJson(`radar:job:${projectKey}`,{...pending,adopt_result:false});
  },[projectKey]);
  const openLoop = useCallback(async (loopId: string, fromRender=false) => {
    if (!projectKey) return false;
    if(!fromRender)cancelResultAdoption();
    const sequence = ++loadSequence.current;
    setLoading(true);
    setError(null);
    try {
      const res = await radarAPI.get(projectKey, loopId);
      if (!res.data?.success || !res.data.loop) throw new Error('The selected radar loop could not be opened. Your previous loop is unchanged.');
      if (mounted.current && sequence === loadSequence.current) {
        pinnedRef.current = loopId; writeJson(`radar:pin:${projectKey}`, loopId);
        setLoop(res.data.loop); persistPreferencesNow({ radar_loop_id: loopId });
        return true;
      }
    } catch (e) {
      const message = await apiErrorMessage(e, 'The selected radar loop could not be opened. Your previous loop is unchanged.');
      if (mounted.current && sequence === loadSequence.current) setError(message);
    } finally {
      if (mounted.current && sequence === loadSequence.current) setLoading(false);
    }
    return false;
  }, [projectKey,cancelResultAdoption,persistPreferencesNow]);
  const activateLoop = useCallback(async (loopId: string) => { await openLoop(loopId); }, [openLoop]);

  const selectSite = useCallback(async (site: string, domainBounds?: number[] | null) => {
    if (!projectKey) return false;
    cancelResultAdoption();
    // A new station choice is a new intent even if no saved loop matches it.
    // Invalidate older reads immediately, before looking through history.
    const sequence = ++loadSequence.current;
    setLoading(true); setError(null);
    try {
      const choices = loops.filter((entry) => entry.site === site).slice().reverse();
      for (const entry of choices) {
        const response = await radarAPI.get(projectKey, entry.loop_id);
        if (!mounted.current || sequence !== loadSequence.current) return false;
        const saved = response.data?.loop;
        if (!response.data?.success || !saved || saved.site !== site) continue;
        if (eventStart && Date.parse(saved.window?.requested_start || saved.window?.start || '') !== Date.parse(eventStart)) continue;
        if (eventEnd && Date.parse(saved.window?.requested_end || saved.window?.end || '') !== Date.parse(eventEnd)) continue;
        if (domainBounds && (saved.bbox?.length !== 4 || !saved.bbox.every(Number.isFinite) || domainBounds.some((value, index) => Math.abs(value - saved.bbox[index]) > 1e-6))) continue;
        pinnedRef.current = saved.loop_id;
        writeJson(`radar:pin:${projectKey}`, saved.loop_id);
        setLoop(saved);
        persistPreferencesNow({ radar_loop_id: saved.loop_id });
        return true;
      }
      return false;
    } catch (error) {
      if (mounted.current && sequence === loadSequence.current) setError('Saved radar for this station could not be opened. The displayed loop is unchanged.');
      return false;
    } finally {
      if (mounted.current && sequence === loadSequence.current) setLoading(false);
    }
  }, [projectKey, loops, eventStart, eventEnd,cancelResultAdoption,persistPreferencesNow]);


  const followJob = useCallback(async (entry: PendingRadarRender, selection: number) => {
    if (!projectKey || monitor.current?.id === entry.job_id) return;
    const token={id:entry.job_id};monitor.current=token;resumeChecked.current=entry.job_id;
    setRenderSite(entry.site||null);
    setRendering(true);
    setError(null);
    setProgress(null);
    try {
      const jobId=entry.job_id;
      const deadline = Date.now() + (entry.quality === 'analysis' || entry.quality === 'maximum' ? POLL_HD_JOB_MAX_MS : POLL_JOB_MAX_MS);
      let jobStatus = 'running';
      let operationError: string | null = null;
      let renderedLoopId: string | undefined;
      while (Date.now() < deadline) {
        await sleep(POLL_JOB_MS);
        if (!mounted.current || monitor.current !== token || projectScope.current!==projectKey) return;
        try {
          const jr = await jobsAPI.getStatus(projectKey, jobId);
          const job = jr.data?.job;
          jobStatus = job?.status || jobStatus;
          const p = job?.progress;
          setProgress({ current: p && typeof p.current === 'number' ? p.current : 0,
            total: p && typeof p.total === 'number' ? p.total : 0, status: jobStatus });
          if (['completed', 'failed', 'cancelled'].includes(jobStatus)) {
            renderedLoopId = job?.result?.loop_id;
            if (jobStatus === 'failed') operationError = job?.error || 'Radar render failed. Your saved loop is unchanged.';
            if (jobStatus === 'cancelled') operationError = 'Radar render was cancelled. Your saved loop is unchanged.';
            break;
          }
        } catch (e: any) {
          if(e?.response?.status===404){jobStatus='missing';operationError='The previous radar job is unavailable. Open saved loops to review its output.';break;}
          console.warn('[radar] render poll error', e);
        }
      }
      let opened = false;
      if (jobStatus === 'completed') {
        if (!renderedLoopId) operationError = 'Radar render completed without a loop. Your saved loop is unchanged.';
        else {
          const pending=readJson<PendingRadarRender|null>(`radar:job:${projectKey}`,null);
          if(pending?.job_id===jobId && pending.adopt_result && selection===loadSequence.current
            && pending.previous_loop_id===(pinnedRef.current||null)
            && pending.domain_version===(personalRef.current?.domainVersion||'')) opened=await openLoop(renderedLoopId,true);
        }
      }
      const history = await radarAPI.listLoops(projectKey);
      if (mounted.current && history.data?.success) setLoops(history.data.loops || []);
      if (mounted.current) {
        if (operationError) setError(operationError);
        else if (!['completed','failed','cancelled','missing'].includes(jobStatus)) setError('The radar job is still queued or running. Check Operations; reopening this project will resume monitoring without starting another render.');
        const pending=readJson<PendingRadarRender|null>(`radar:job:${projectKey}`,null);
        if (opened && pending?.show_when_done) setVisible(true);
        if(['completed','failed','cancelled','missing'].includes(jobStatus) && pending?.job_id===jobId)writeJson(`radar:job:${projectKey}`,null);
      }
    } catch (e: any) {
      if (mounted.current) {
        console.warn('[radar] render error', e);
        setError(e?.response?.data?.error || 'Radar render request failed.');
      }
    } finally {
      if (monitor.current===token) {monitor.current=null;if(mounted.current&&projectScope.current===projectKey){setRendering(false);setRenderSite(null);setProgress(null);}}
    }
  }, [projectKey,openLoop,setVisible]);

  useEffect(()=>{
    if(!projectKey||!viewRestored||personal?.contextReady===false||rendering||monitor.current)return;
    const pending=readJson<PendingRadarRender|null>(`radar:job:${projectKey}`,null);
    if(!pending||!/^job_\d{8}_\d{6}_[a-f0-9]{8}$/.test(pending.job_id)||resumeChecked.current===pending.job_id)return;
    void followJob(pending,loadSequence.current);
  },[projectKey,viewRestored,personal?.contextReady,rendering,followJob]);

  const render = useCallback(async (opts?: RenderOptions) => {
    if (!projectKey || rendering || !canRenderNow()) return;
    const selection=loadSequence.current;
    setRendering(true);setError(null);setProgress(null);
    try{
      const response=await radarAPI.render(projectKey,{...(opts||{}),start:opts?.start||eventStart,end:opts?.end||eventEnd});
      if(!mounted.current||projectScope.current!==projectKey)return;
      if(response.data?.success&&response.data.cache_hit&&response.data.loop_id){
        if(selection===loadSequence.current&&await openLoop(response.data.loop_id))setVisible(true);
        const history=await radarAPI.listLoops(projectKey);
        if(mounted.current&&history.data?.success)setLoops(history.data.loops||[]);
      }else if(response.data?.success&&response.data.job_id){
        const entry:PendingRadarRender={job_id:response.data.job_id,quality:opts?.quality,site:opts?.site,previous_loop_id:pinnedRef.current||null,
          domain_version:personalRef.current?.domainVersion||'',adopt_result:true,show_when_done:true};
        writeJson(`radar:job:${projectKey}`,entry);
        await followJob(entry,selection);
      }else if(mounted.current)setError(response.data?.error||'Could not load radar.');
    }catch(error:any){if(mounted.current)setError(error?.response?.data?.error||'Radar load failed. Your saved loop is unchanged.');}
    finally{if(mounted.current&&projectScope.current===projectKey&&!monitor.current){setRendering(false);setRenderSite(null);setProgress(null);}}
  },[projectKey,rendering,canRenderNow,openLoop,setVisible,eventStart,eventEnd,followJob]);

  const frameUrl = useCallback((i: number, f: RadarFieldKey): string | null => {
    if (!projectKey || !loop) return null;
    const frame = loop.frames[i];
    const rel = frame?.pngs?.[f];
    return rel ? radarAPI.assetUrl(projectKey, loop.loop_id, rel) : null;
  }, [projectKey, loop]);

  const legendUrl = useCallback((f: RadarFieldKey): string | null => {
    if (!projectKey || !loop) return null;
    const rel = loop.field_meta?.[f]?.legend;
    return rel ? radarAPI.assetUrl(projectKey, loop.loop_id, rel) : null;
  }, [projectKey, loop]);

  return {
    loop, candidates, loops, loading, sitesLoading, rendering, renderSite, progress, error:error||availabilityError,
    visible, setVisible,
    field, setField, showProduct,
    opacity, setOpacity,
    frameIndex, setFrameIndex,
    compare, setCompare, compareField, setCompareField, compareSplit, setCompareSplit,
    reflectivityFloor, setReflectivityFloor, reflectivityDisplay, setReflectivityDisplay,
    displayedFrameIndex, setDisplayedFrameIndex, buffering, setBuffering, frameError, setFrameError,
    playing, togglePlay,
    fps, setFps,
    render, reload, activateLoop, selectSite,
    frameUrl, legendUrl,
  };
}
