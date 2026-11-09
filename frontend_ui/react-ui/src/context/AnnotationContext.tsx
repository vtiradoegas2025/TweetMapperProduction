import { createContext, ReactNode, useCallback, useContext, useEffect, useRef, useState } from 'react';
import { AnnotationHistory, AnnotationLayer, workspaceAPI } from '../services/workspace';
import { LayerSaveQueue, LayerSaveStatus } from '../services/layerSaveQueue';
import { AnnotationDraft, annotationDrafts, annotationTabId, removeAnnotationDraft, removeMatchingAnnotationDraft, storeAnnotationDraft } from '../utils/annotationDrafts';
import { useIdentity, useProjectTeam } from './TeamContext';
import { canonicalJSON } from '../utils/canonicalJSON';
import { browserStorage } from '../utils/browserStorage';
import { useApp } from './AppContext';
import { apiErrorMessage } from '../utils/apiError';

interface AnnotationWorkspace {
  layers: AnnotationLayer[]; activeId: string | null; activeLayer: AnnotationLayer | null;
  visible: Set<string>; draft: GeoJSON.FeatureCollection | null; editing: boolean; canEdit: boolean;
  loading: boolean; ending: boolean; status: LayerSaveStatus; error: string | null; recovery: AnnotationDraft | null;
  history: AnnotationHistory[]; showHistory: boolean; renderVersion: number;
  select: (id: string) => void; toggleVisible: (id: string) => void;
  startEditing: () => void; finishEditing: () => Promise<void>; stopEditing: () => void;
  change: (features: GeoJSON.FeatureCollection) => void; retry: () => Promise<void>;
  create: (name: string) => Promise<void>; saveCopy: () => Promise<void>; reloadLatest: () => Promise<void>;
  restoreDraft: () => void; discardDraft: () => Promise<void>; downloadDraft: () => void;
  loadHistory: () => Promise<void>; restoreHistory: (id: string) => Promise<void>;
}
const AnnotationContext = createContext<AnnotationWorkspace | null>(null);
export const useAnnotationWorkspace = () => useContext(AnnotationContext);
export function AnnotationProvider({ projectKey, children }: { projectKey: string; children: ReactNode }) {
  const { actor } = useIdentity();
  const app = useApp();
  const team = useProjectTeam();
  const [layers, setLayers] = useState<AnnotationLayer[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [visible, setVisible] = useState<Set<string>>(new Set());
  const [drafts, setDrafts] = useState<Record<string, GeoJSON.FeatureCollection>>({});
  const [editing, setEditing] = useState(false);
  const [loading, setLoading] = useState(true);
  const [ending, setEnding] = useState(false);
  const [statuses, setStatuses] = useState<Record<string, LayerSaveStatus>>({});
  const [error, setError] = useState<string | null>(null);
  const [recovery, setRecovery] = useState<AnnotationDraft | null>(null);
  const [history, setHistory] = useState<AnnotationHistory[]>([]);
  const [showHistory, setShowHistory] = useState(false);
  const [renderVersion, setRenderVersion] = useState(0);
  const initializedVisibility = useRef(false);
  const localVisibilityChanged = useRef(false);
  const personalViewRef = useRef(app.state.personalView); personalViewRef.current = app.state.personalView;
  const queues = useRef(new Map<string, LayerSaveQueue>());
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mounted = useRef(true);
  const tab = useRef(annotationTabId());
  const timestamp = useRef(0);
  const visibleRef = useRef(visible); visibleRef.current = visible;
  const draftsRef = useRef(drafts); draftsRef.current = drafts;
  const layersRef = useRef(layers); layersRef.current = layers;
  const activeRef = useRef(activeId); activeRef.current = activeId;
  const permissionRef = useRef(false);
  const activeLayer = layers.find((layer) => layer.id === activeId) || null;
  const status = activeId ? statuses[activeId] || 'saved' : 'saved';
  const writable = !!actor && !!activeLayer && (activeLayer.shared ? !!team?.isOwner && !!team.hasLease : activeLayer.owner_id === actor.id || actor.is_admin);
  const canEdit = writable && status !== 'conflict' && !recovery;
  permissionRef.current = canEdit;
  const draftKey = (layerId: string) => `${actor?.id}:${projectKey}:${layerId}:${tab.current}`;
  const rememberDraft = (layer: AnnotationLayer, features: GeoJSON.FeatureCollection) => {
    if (!actor) return;
    timestamp.current = Math.max(Date.now(), timestamp.current + 1);
    storeAnnotationDraft({ key: draftKey(layer.id), actorId: actor.id, projectKey, layerId: layer.id, tabId: tab.current, baseRevision: layer.revision, features, updatedAt: timestamp.current }).catch(() => {
      if (mounted.current) setError('Local recovery is unavailable. Download your draft before leaving if a server save fails.');
    });
  };
  const queueFor = (layer: AnnotationLayer) => {
    let queue = queues.current.get(layer.id);
    if (queue) return queue;
    queue = new LayerSaveQueue(layer, async (base, features) => {
      const response = await workspaceAPI.saveLayer(projectKey, base, features);
      return response.data.layer;
    }, (nextStatus, savedLayer, failure) => {
      if (nextStatus === 'saved') {
        removeMatchingAnnotationDraft(draftKey(savedLayer.id), savedLayer.features);
        if (canonicalJSON(draftsRef.current[savedLayer.id]) === canonicalJSON(savedLayer.features)) {
          const next = { ...draftsRef.current }; delete next[savedLayer.id]; draftsRef.current = next;
          if (mounted.current) setDrafts(next);
        }
      }
      if (!mounted.current) return;
      setStatuses((previous) => ({ ...previous, [savedLayer.id]: nextStatus }));
      if (nextStatus === 'saved' || nextStatus === 'unsaved') setLayers((previous) => previous.map((item) => item.id === savedLayer.id && item.revision <= savedLayer.revision ? savedLayer : item));
      if (failure) apiErrorMessage(failure, 'Your annotation draft could not be saved.').then((message) => { if (mounted.current) setError(nextStatus === 'conflict' ? `${message} Your draft is retained. Save it as a personal copy or load the latest saved layer.` : `${message} Your draft is retained; retry when ready.`); });
      if (nextStatus === 'unsaved' && draftsRef.current[savedLayer.id]) rememberDraft(savedLayer, draftsRef.current[savedLayer.id]);
    });
    queues.current.set(layer.id, queue);
    return queue;
  };
  const refresh = useCallback(async () => {
    try {
      const response = await workspaceAPI.layers(projectKey);
      if (!mounted.current) return;
      setLayers((previous) => response.data.layers.map((incoming) => {
        const existing = previous.find((item) => item.id === incoming.id);
        return existing && existing.revision > incoming.revision ? existing : incoming;
      }));
      if (!initializedVisibility.current) {
        let cached: string[] | null = null;
        try { cached = JSON.parse(browserStorage.getItem(`annotations:visible:${projectKey}`) || 'null'); } catch { /* defaults below */ }
        const preferred = personalViewRef.current?.annotation_layer_ids;
        const next = new Set(Array.isArray(preferred) ? preferred : Array.isArray(cached) ? cached : response.data.layers.map((layer) => layer.id));
        visibleRef.current = next; setVisible(next);
        initializedVisibility.current = true;
      }
      setActiveId((previous) => previous || response.data.layers.find((layer) => layer.owner_id === actor?.id && !layer.shared)?.id || null);
    } catch (failure) { if (mounted.current) setError(await apiErrorMessage(failure, 'Annotation layers could not be loaded.')); }
    finally { if (mounted.current) setLoading(false); }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectKey, actor?.id]);
  useEffect(() => {
    mounted.current = true; refresh();
    const poll = setInterval(() => { if (document.visibilityState === 'visible') refresh(); }, 15000);
    return () => { mounted.current = false; clearInterval(poll); if (timer.current) clearTimeout(timer.current); };
  }, [refresh]);
  const rememberedVisibility = JSON.stringify(app.state.personalView?.annotation_layer_ids ?? null);
  useEffect(() => {
    if (!localVisibilityChanged.current && Array.isArray(app.state.personalView?.annotation_layer_ids)) {
      const next = new Set(app.state.personalView!.annotation_layer_ids);
      initializedVisibility.current = true; visibleRef.current = next; setVisible(next);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rememberedVisibility]);
  useEffect(() => {
    if (!activeLayer || !actor) return;
    let disposed = false;
    setShowHistory(false); setHistory([]); setRecovery(null); setError(null);
    const queue = queues.current.get(activeLayer.id);
    if (!queue?.pending) annotationDrafts(actor.id, projectKey, activeLayer.id).then((records) => {
      if (disposed) return;
      const draft = records.find((record) => canonicalJSON(record.features) !== canonicalJSON(activeLayer.features));
      if (draft) setRecovery(draft);
    });
    return () => { disposed = true; };
    // Only a layer selection offers recovery; autosave revisions must not reopen it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeId, actor?.id]);
  const setTeamEditingLayer = team?.setEditingLayer;
  useEffect(() => { setTeamEditingLayer?.(editing ? activeId : null); return () => setTeamEditingLayer?.(null); }, [editing, activeId, setTeamEditingLayer]);
  const change = (features: GeoJSON.FeatureCollection) => {
    const layer = layersRef.current.find((item) => item.id === activeRef.current);
    if (!layer) return;
    if (!mounted.current) { rememberDraft(layer, features); return; }
    setDrafts((previous) => ({ ...previous, [layer.id]: features }));
    draftsRef.current = { ...draftsRef.current, [layer.id]: features };
    const queue = queueFor(layer); queue.submit(features); rememberDraft(queue.layer, features);
    if (timer.current) clearTimeout(timer.current);
    if (permissionRef.current) timer.current = setTimeout(() => queue.flush().catch(() => {}), 800);
  };
  const finishEditing = async () => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    setEnding(true);
    try { if (activeLayer) await queueFor(activeLayer).flush(); }
    catch { /* retained draft and visible queue error */ }
    finally { setEnding(false); setEditing(false); }
  };
  const select = (id: string) => { if (timer.current) clearTimeout(timer.current); setEditing(false); setActiveId(id); setRenderVersion((previous) => previous + 1); };
  const rememberVisibility = async (next: Set<string>) => {
    initializedVisibility.current = true; localVisibilityChanged.current = true;
    visibleRef.current = next; setVisible(next);
    browserStorage.setItem(`annotations:visible:${projectKey}`, JSON.stringify(Array.from(next)));
    try { await app.savePersonalView?.({ annotation_layer_ids: Array.from(next) }); }
    catch { if (mounted.current) setError('Layer visibility changed here but could not be remembered.'); }
  };
  const create = async (name: string) => {
    const response = await workspaceAPI.createLayer(projectKey, name);
    setLayers((previous) => [...Array.from(previous), response.data.layer]); select(response.data.layer.id);
    await rememberVisibility(new Set([...Array.from(visibleRef.current), response.data.layer.id]));
  };
  const saveCopy = async () => {
    if (!activeLayer) return;
    const features = recovery?.features || draftsRef.current[activeLayer.id] || activeLayer.features;
    try {
      const created = await workspaceAPI.createLayer(projectKey, `${activeLayer.name.slice(0, 65)} — recovered copy`);
      const saved = await workspaceAPI.saveLayer(projectKey, created.data.layer, features);
      setLayers((previous) => [...Array.from(previous), saved.data.layer]); setRecovery(null); setError(null); select(saved.data.layer.id);
      await rememberVisibility(new Set([...Array.from(visibleRef.current), saved.data.layer.id]));
    } catch (failure) { setError(await apiErrorMessage(failure, 'Could not save a personal copy. Your draft is still retained.')); }
  };
  const reloadLatest = async () => {
    if (timer.current) clearTimeout(timer.current);
    setEditing(false);
    try {
      await refresh();
      const response = await workspaceAPI.layers(projectKey);
      const latest = response.data.layers.find((layer) => layer.id === activeId);
      if (!latest) return;
      queues.current.delete(latest.id);
      setDrafts((previous) => { const next = { ...previous }; delete next[latest.id]; return next; });
      setStatuses((previous) => ({ ...previous, [latest.id]: 'saved' })); setRecovery(null); setEditing(false); setError(null); setRenderVersion((previous) => previous + 1);
    } catch (failure) { setError(await apiErrorMessage(failure, 'Could not load the latest saved layer.')); }
  };
  const restoreDraft = () => {
    if (!recovery || !activeLayer) return;
    const recovered = recovery; setRecovery(null);
    const queue = queueFor(activeLayer);
    change(recovered.features);
    if (recovered.baseRevision !== activeLayer.revision) { queue.blocked = true; if (timer.current) clearTimeout(timer.current); setStatuses((previous) => ({ ...previous, [activeLayer.id]: 'conflict' })); setError('A newer saved layer exists. Your recovered draft can be downloaded or saved as a personal copy.'); }
    setRenderVersion((previous) => previous + 1);
  };
  const downloadDraft = () => {
    if (!activeLayer) return;
    const fc = recovery?.features || draftsRef.current[activeLayer.id] || activeLayer.features;
    const url = URL.createObjectURL(new Blob([JSON.stringify(fc, null, 2)], { type: 'application/geo+json' }));
    const link = document.createElement('a'); link.href = url; link.download = `${activeLayer.name.replace(/[^a-z0-9]/gi, '_')}_draft.geojson`; document.body.appendChild(link); link.click(); link.remove(); URL.revokeObjectURL(url);
  };
  const loadHistory = async () => { if (!activeLayer) return; try { const response = await workspaceAPI.history(projectKey, activeLayer.id); setHistory(response.data.history); setShowHistory(true); } catch (failure) { setError(await apiErrorMessage(failure, 'Could not load saved versions.')); } };
  const restoreHistory = async (id: string) => { if (!activeLayer || !writable) return; if (timer.current) clearTimeout(timer.current); setEditing(false); try { const response = await workspaceAPI.restoreLayer(projectKey, activeLayer, id); queues.current.delete(activeLayer.id); setLayers((previous) => previous.map((layer) => layer.id === activeLayer.id ? response.data.layer : layer)); setDrafts((previous) => { const next = { ...previous }; delete next[activeLayer.id]; return next; }); setStatuses((previous) => ({ ...previous, [activeLayer.id]: 'saved' })); setEditing(false); setRenderVersion((previous) => previous + 1); await loadHistory(); } catch (failure) { setError(await apiErrorMessage(failure, 'This version could not be restored.')); } };
  return <AnnotationContext.Provider value={{ layers, activeId, activeLayer, visible, draft: activeId ? drafts[activeId] || null : null, editing, canEdit, loading, ending, status, error, recovery, history, showHistory, renderVersion,
    select, toggleVisible: (id) => {
      const next = new Set(visibleRef.current); if (next.has(id)) next.delete(id); else next.add(id);
      rememberVisibility(next);
    }, startEditing: () => { if (canEdit) { if (activeId && !visibleRef.current.has(activeId)) rememberVisibility(new Set([...Array.from(visibleRef.current), activeId])); setEditing(true); } }, finishEditing, stopEditing: () => setEditing(false), change,
    retry: async () => { if (!activeLayer || !writable) return; setError(null); try { await queueFor(activeLayer).retry(); } catch { /* queue supplies visible error */ } }, create, saveCopy, reloadLatest, restoreDraft,
    discardDraft: async () => { if (recovery && recovery.tabId === tab.current) await removeAnnotationDraft(recovery.key); setRecovery(null); }, downloadDraft, loadHistory, restoreHistory,
  }}>{children}</AnnotationContext.Provider>;
}
