import { browserStorage } from '../../../utils/browserStorage';
/**
 * useDamageData — owns DAT state for the Deployment Map.
 *
 * Loads the active (or a pinned) snapshot + freshness status, polls status on an
 * interval (paused when the tab is hidden), runs a sync (background job, polled),
 * and optionally auto-applies new data. Holds per-user view prefs (layer
 * visibility, EF filter, auto-refresh, pinned snapshot) in localStorage: the
 * active snapshot is project-global (single-worker), but each user's view is
 * their own. DAT data is kept separate from map view-state;
 * applying just swaps the keyed DAT layers, so pan/zoom/filters are preserved.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { damageAPI, jobsAPI } from '../../../services/api';
import { DamageFilters, DamageSnapshot, DamageSnapshotEntry, DamageStatus, DamageVisibility } from '../../../types';
import { EF_LEGEND } from './efScale';
import { apiErrorMessage } from '../../../utils/apiError';

const ALL_EF = EF_LEGEND.map((e) => e.bucket);
const DEFAULT_OPACITY: Record<'points' | 'lines' | 'polygons', number> = { points: 0.9, lines: 0.9, polygons: 0.35 };
const DEFAULT_FILTERS: DamageFilters = { wfo: '', damageType: '', qcOnly: false, hasPhoto: false };
const POLL_JOB_MS = 2000;
const POLL_JOB_MAX_MS = 5 * 60 * 1000;
const STATUS_POLL_MS = 90 * 1000;

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

function readJson<T>(key: string, fallback: T): T {
  try {
    const raw = browserStorage.getItem(key);
    if (raw != null) return JSON.parse(raw) as T;
  } catch {
    /* ignore */
  }
  return fallback;
}
function writeJson(key: string, value: unknown): void {
  try { browserStorage.setItem(key, JSON.stringify(value)); } catch { /* ignore */ }
}

export interface UseDamageData {
  snapshot: DamageSnapshot | null;
  status: DamageStatus | null;
  snapshots: DamageSnapshotEntry[];
  loading: boolean;
  syncing: boolean;
  error: string | null;
  visibility: DamageVisibility;
  setLayerVisible: (layer: keyof DamageVisibility, visible: boolean) => void;
  opacity: Record<keyof DamageVisibility, number>;
  setOpacity: (layer: keyof DamageVisibility, value: number) => void;
  timeMax: number | null;
  setTimeMax: (ms: number | null) => void;
  selectedOids: Set<number>;
  changedOids: Set<number>;
  filters: DamageFilters;
  setFilter: <K extends keyof DamageFilters>(key: K, value: DamageFilters[K]) => void;
  setSelectedOids: (oids: Set<number>) => void;
  toggleSelected: (oid: number) => void;
  clearSelection: () => void;
  efEnabled: Set<string>;
  toggleEf: (bucket: string) => void;
  setAllEf: (enabled: boolean) => void;
  autoRefresh: boolean;
  setAutoRefresh: (enabled: boolean) => void;
  pinnedSnapshotId: string | null;
  loadSnapshot: (snapshotId: string | null) => Promise<void>;
  sync: (window?: { start?: string; end?: string }) => Promise<void>;
  reload: () => Promise<void>;
}

export function useDamageData(projectKey: string | undefined, personal?: { initialSnapshotId?: string | null; preferences?: Record<string, any>; viewRestored?: boolean; canSync?: boolean; onViewChange?: (patch: Record<string, any>) => void }): UseDamageData {
  const personalRef = useRef(personal); personalRef.current = personal;
  const canSyncNow = useCallback(() => personalRef.current?.canSync !== false, []);
  const canSync = personal?.canSync !== false;
  const viewRestored = personal?.viewRestored !== false;
  const hydrated = useRef(false);
  const [snapshot, setSnapshot] = useState<DamageSnapshot | null>(null);
  const [status, setStatus] = useState<DamageStatus | null>(null);
  const [snapshots, setSnapshots] = useState<DamageSnapshotEntry[]>([]);
  const [loading, setLoading] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [visibility, setVisibility] = useState<DamageVisibility>({ points: true, lines: true, polygons: true });
  const [opacity, setOpacityState] = useState<Record<keyof DamageVisibility, number>>(DEFAULT_OPACITY);
  const [filters, setFilters] = useState<DamageFilters>(DEFAULT_FILTERS);
  const [timeMax, setTimeMax] = useState<number | null>(null);
  const [selectedOids, setSelectedOids] = useState<Set<number>>(() => new Set());
  const [changedOids, setChangedOids] = useState<Set<number>>(() => new Set());
  const [efEnabled, setEfEnabled] = useState<Set<string>>(() => new Set(ALL_EF));
  const [autoRefresh, setAutoRefreshState] = useState(false);
  const [pinnedSnapshotId, setPinnedSnapshotId] = useState<string | null>(null);

  const mounted = useRef(true);
  const loadSequence = useRef(0);
  const pinnedRef = useRef<string | null>(null);
  const lastAutoRefreshSignature = useRef<string | null>(null);
  const changedTimer = useRef<number | null>(null);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      loadSequence.current += 1;
      if (changedTimer.current != null) window.clearTimeout(changedTimer.current);
    };
  }, []);

  // Load per-user prefs whenever the project changes.
  useEffect(() => {
    if (!projectKey) return;
    hydrated.current = false;
    setVisibility({ points: true, lines: true, polygons: true, ...readJson(`dat:vis:${projectKey}`, {}) });
    setOpacityState({ ...DEFAULT_OPACITY, ...readJson(`dat:opacity:${projectKey}`, {}) });
    setFilters({ ...DEFAULT_FILTERS, ...readJson(`dat:filters:${projectKey}`, {}) });
    const ef = readJson<string[]>(`dat:ef:${projectKey}`, ALL_EF);
    setEfEnabled(new Set(Array.isArray(ef) ? ef : ALL_EF));
    setAutoRefreshState(readJson<boolean>(`dat:auto:${projectKey}`, false));
    const pin = personalRef.current?.initialSnapshotId || readJson<string | null>(`dat:pin:${projectKey}`, null);
    pinnedRef.current = pin;
    setPinnedSnapshotId(pin);
  }, [projectKey]);

  // Personal-view responses after hydration acknowledge our own autosaves.
  // Reapplying them would replace newer local filters with an older save.
  useEffect(() => {
    if (!viewRestored || hydrated.current) return;
    hydrated.current = true;
    const initialId = personalRef.current?.initialSnapshotId;
    if (initialId) { pinnedRef.current = initialId; setPinnedSnapshotId(initialId); }
    const prefs = personalRef.current?.preferences;
    if (!prefs) return;
    if (prefs.visibility) setVisibility(prefs.visibility);
    if (prefs.opacity) setOpacityState(prefs.opacity);
    if (prefs.filters) setFilters({ ...DEFAULT_FILTERS, ...prefs.filters });
    if (Array.isArray(prefs.ef)) setEfEnabled(new Set(prefs.ef));
    if (Array.isArray(prefs.selected)) setSelectedOids(new Set(prefs.selected));
    if (prefs.timeMax == null || typeof prefs.timeMax === 'number') setTimeMax(prefs.timeMax ?? null);
  }, [projectKey, viewRestored]);
  const preferenceState = JSON.stringify({ visibility, opacity, filters, ef: Array.from(efEnabled), selected: Array.from(selectedOids), timeMax });
  useEffect(() => {
    if (!viewRestored) return;
    const timer = setTimeout(() => personalRef.current?.onViewChange?.({ damage_preferences: JSON.parse(preferenceState) }), 650);
    return () => clearTimeout(timer);
  }, [preferenceState, viewRestored]);

  const reload = useCallback(async () => {
    if (!projectKey || !viewRestored) return;
    const sequence = ++loadSequence.current;
    setLoading(true);
    try {
      const [snapRes, statusRes, listRes] = await Promise.allSettled([
        damageAPI.get(projectKey, pinnedRef.current || undefined),
        damageAPI.status(projectKey, pinnedRef.current || undefined),
        damageAPI.listSnapshots(projectKey),
      ]);
      if (!mounted.current || sequence !== loadSequence.current) return;
      if (snapRes.status === 'fulfilled' && snapRes.value.data?.success) {
        setSnapshot(snapRes.value.data.snapshot);
        // Default to a concrete per-browser pin. A project-global promotion by
        // another analyst must not change this browser on its next map visit.
        if (!pinnedRef.current && snapRes.value.data.snapshot?.snapshot_id) {
          const loadedId = snapRes.value.data.snapshot.snapshot_id;
          pinnedRef.current = loadedId;
          setPinnedSnapshotId(loadedId);
          writeJson(`dat:pin:${projectKey}`, loadedId);
          personalRef.current?.onViewChange?.({ dat_snapshot_id: loadedId });
        }
      }
      if (statusRes.status === 'fulfilled' && statusRes.value.data?.success) setStatus(statusRes.value.data.status);
      if (listRes.status === 'fulfilled' && listRes.value.data?.success) setSnapshots(listRes.value.data.snapshots || []);
      if (snapRes.status === 'rejected' || listRes.status === 'rejected') {
        setError('Some saved damage data could not be loaded.');
      } else if (statusRes.status === 'rejected') {
        setError('Could not check for damage updates. Showing saved data.');
      } else {
        setError(null);
      }
    } catch (e: any) {
      if (mounted.current && sequence === loadSequence.current) {
        console.warn('[DAT] failed to load damage data', e);
        setError('Could not load damage data.');
      }
    } finally {
      if (mounted.current && sequence === loadSequence.current) setLoading(false);
    }
  }, [projectKey, viewRestored]);

  useEffect(() => { reload(); }, [reload]);

  // Preserve filters and selection across apply. Only discard selections whose
  // object IDs were actually removed from the new frozen snapshot.
  useEffect(() => {
    if (!snapshot) return;
    const currentIds = new Set(
      (snapshot.layers?.points?.features || [])
        .map((feature) => Number((feature.properties as any)?.objectid))
        .filter(Number.isFinite)
    );
    setSelectedOids((previous) => new Set(Array.from(previous).filter((oid) => currentIds.has(oid))));
  }, [snapshot]);

  const clearSelection = useCallback(() => setSelectedOids(new Set()), []);
  const toggleSelected = useCallback((oid: number) => {
    setSelectedOids((prev) => {
      const next = new Set(prev);
      if (next.has(oid)) next.delete(oid); else next.add(oid);
      return next;
    });
  }, []);

  // Poll freshness on an interval; pause while the tab is hidden, and refresh
  // immediately when it becomes visible (matches the streaming-stop pattern).
  useEffect(() => {
    if (!projectKey) return;
    const pollStatus = async () => {
      if (document.visibilityState !== 'visible') return;
      const sequence = loadSequence.current;
      const pin = pinnedRef.current;
      try {
        const r = await damageAPI.status(projectKey, pin || undefined);
        if (mounted.current && sequence === loadSequence.current && pin === pinnedRef.current && r.data?.success) setStatus(r.data.status);
      } catch (e) {
        /* transient; next tick retries */
      }
    };
    const timer = window.setInterval(pollStatus, STATUS_POLL_MS);
    const onVisible = () => { if (document.visibilityState === 'visible') pollStatus(); };
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [projectKey]);

  const setLayerVisible = useCallback((layer: keyof DamageVisibility, visible: boolean) => {
    setVisibility((prev) => {
      const next = { ...prev, [layer]: visible };
      if (projectKey) writeJson(`dat:vis:${projectKey}`, next);
      return next;
    });
  }, [projectKey]);

  const setOpacity = useCallback((layer: keyof DamageVisibility, value: number) => {
    setOpacityState((prev) => {
      const next = { ...prev, [layer]: value };
      if (projectKey) writeJson(`dat:opacity:${projectKey}`, next);
      return next;
    });
  }, [projectKey]);

  const setFilter = useCallback(<K extends keyof DamageFilters>(key: K, value: DamageFilters[K]) => {
    setFilters((prev) => {
      const next = { ...prev, [key]: value };
      if (projectKey) writeJson(`dat:filters:${projectKey}`, next);
      return next;
    });
  }, [projectKey]);

  const toggleEf = useCallback((bucket: string) => {
    setEfEnabled((prev) => {
      const next = new Set(prev);
      if (next.has(bucket)) next.delete(bucket); else next.add(bucket);
      if (projectKey) writeJson(`dat:ef:${projectKey}`, Array.from(next));
      return next;
    });
  }, [projectKey]);

  const setAllEf = useCallback((enabled: boolean) => {
    const next = enabled ? new Set(ALL_EF) : new Set<string>();
    if (projectKey) writeJson(`dat:ef:${projectKey}`, Array.from(next));
    setEfEnabled(next);
  }, [projectKey]);

  const setAutoRefresh = useCallback((enabled: boolean) => {
    if (projectKey) writeJson(`dat:auto:${projectKey}`, enabled);
    setAutoRefreshState(enabled);
  }, [projectKey]);

  // Per-user pin: view a specific snapshot (client-side; does not change the
  // project-global active snapshot). A null request resolves active once, then
  // pins this browser to the concrete returned id.
  const loadSnapshot = useCallback(async (snapshotId: string | null) => {
    if (!projectKey) return;
    const sequence = ++loadSequence.current;
    setLoading(true);
    setError(null);
    try {
      const res = await damageAPI.get(projectKey, snapshotId || undefined);
      if (!res.data?.success || (snapshotId && !res.data.snapshot)) throw new Error('The selected DAT snapshot could not be opened. Your previous snapshot is unchanged.');
      if (mounted.current && sequence === loadSequence.current) {
        setSnapshot(res.data.snapshot);
        const resolvedId = res.data.snapshot?.snapshot_id || null;
        pinnedRef.current = resolvedId;
        setPinnedSnapshotId(resolvedId);
        writeJson(`dat:pin:${projectKey}`, resolvedId);
        personalRef.current?.onViewChange?.({ dat_snapshot_id: resolvedId });
        setStatus(null);
        damageAPI.status(projectKey, resolvedId || undefined).then((response) => {
          if (mounted.current && sequence === loadSequence.current && response.data?.success) setStatus(response.data.status);
        }).catch(() => { /* frozen evidence remains readable when live checks fail */ });
      }
    } catch (e) {
      const message = await apiErrorMessage(e, 'The selected DAT snapshot could not be opened. Your previous snapshot is unchanged.');
      if (mounted.current && sequence === loadSequence.current) setError(message);
    } finally {
      if (mounted.current && sequence === loadSequence.current) setLoading(false);
    }
  }, [projectKey]);

  const sync = useCallback(async (eventWindow?: { start?: string; end?: string }) => {
    if (!projectKey || syncing || !canSync) return;
    const selection = loadSequence.current;
    const refreshHistory = async () => {
      const history = await damageAPI.listSnapshots(projectKey);
      if (mounted.current && history.data?.success) setSnapshots(history.data.snapshots || []);
    };
    setSyncing(true);
    setError(null);
    try {
      const res = await damageAPI.sync(projectKey, {
        start: eventWindow?.start || undefined,
        end: eventWindow?.end || undefined,
      });
      if (!res.data?.success || !res.data.job_id) {
        setError(res.data?.error || 'Could not start DAT sync.');
        return;
      }
      const jobId = res.data.job_id;
      const deadline = Date.now() + POLL_JOB_MAX_MS;
      let jobStatus = 'running';
      let newSnapshotId: string | undefined;
      while (Date.now() < deadline) {
        await sleep(POLL_JOB_MS);
        if (!mounted.current) return;
        try {
          const jr = await jobsAPI.getStatus(projectKey, jobId);
          jobStatus = jr.data?.job?.status || jobStatus;
          if (['completed', 'failed', 'cancelled'].includes(jobStatus)) {
            newSnapshotId = jr.data?.job?.result?.snapshot_id;
            if (jobStatus === 'failed') setError(jr.data?.job?.error || 'DAT sync failed. The current snapshot is unchanged.');
            if (jobStatus === 'cancelled') setError('DAT sync was cancelled. The current snapshot is unchanged.');
            break;
          }
        } catch (e) {
          console.warn('[DAT] sync poll error', e);
        }
      }
      if (jobStatus !== 'completed') {
        if (!['failed', 'cancelled'].includes(jobStatus)) {
          setError('DAT sync timed out. The current snapshot is unchanged; check job history before retrying.');
        }
        return;
      }
      if (!newSnapshotId) {
        setError('DAT sync completed without a snapshot. The current snapshot is unchanged.');
        return;
      }
      if (selection !== loadSequence.current || !canSyncNow()) { await refreshHistory(); return; }

      // Sync creates immutable evidence and advances only this analyst's pin.
      const loaded = await damageAPI.get(projectKey, newSnapshotId);
      if (!loaded.data?.success || !loaded.data.snapshot) throw new Error('The new snapshot could not be loaded.');
      let diff: import('../../../types').DamageDiff | undefined;
      if (snapshot?.snapshot_id) {
        try { diff = (await damageAPI.diff(projectKey, snapshot.snapshot_id, newSnapshotId)).data.diff; } catch { /* saved evidence remains usable */ }
      }
      if (!mounted.current) return;
      if (selection !== loadSequence.current || !canSyncNow()) { await refreshHistory(); return; }
      loadSequence.current += 1;
      pinnedRef.current = newSnapshotId;
      setPinnedSnapshotId(newSnapshotId);
      writeJson(`dat:pin:${projectKey}`, newSnapshotId);
      personalRef.current?.onViewChange?.({ dat_snapshot_id: newSnapshotId });
      setSnapshot(loaded.data.snapshot);
      const changed = new Set<number>([
        ...(diff?.layers?.points?.added || []), ...(diff?.layers?.points?.updated || []), ...(diff?.attachment_updated || []),
      ]);
      setChangedOids(changed);
      if (changedTimer.current != null) window.clearTimeout(changedTimer.current);
      changedTimer.current = window.setTimeout(() => {
        if (mounted.current) setChangedOids(new Set());
      }, 6000);
      await reload();
    } catch (e: any) {
      if (mounted.current) {
        console.warn('[DAT] sync error', e);
        setError(e?.response?.data?.error || 'DAT sync request failed.');
      }
    } finally {
      if (mounted.current) setSyncing(false);
    }
  }, [projectKey, syncing, reload, snapshot?.snapshot_id, canSync, canSyncNow]);

  // Auto-apply is an explicit per-browser opt-in. It advances this browser's pin
  // without moving any other browser off its current snapshot.
  useEffect(() => {
    if (canSync && autoRefresh && status?.has_new && !status.checking && !syncing && snapshot) {
      const signature = JSON.stringify({
        new_counts: status.new_counts || {},
        removed_counts: status.removed_counts || {},
        total_new: status.total_new || 0,
        total_removed: status.total_removed || 0,
        total_updated: status.total_updated || 0,
        attachment_changed_counts: status.attachment_changed_counts || {},
        checked_content_at: status.checked_content_at || null,
      });
      if (lastAutoRefreshSignature.current === signature) return;
      lastAutoRefreshSignature.current = signature;
      sync();
    }
  }, [autoRefresh, status, syncing, snapshot, sync, canSync]);

  useEffect(() => {
    if (!status?.has_new) lastAutoRefreshSignature.current = null;
  }, [status?.has_new]);

  return {
    snapshot, status, snapshots, loading, syncing, error,
    visibility, setLayerVisible,
    opacity, setOpacity,
    filters, setFilter,
    timeMax, setTimeMax,
    selectedOids, changedOids, setSelectedOids, toggleSelected, clearSelection,
    efEnabled, toggleEf, setAllEf,
    autoRefresh, setAutoRefresh,
    pinnedSnapshotId, loadSnapshot,
    sync, reload,
  };
}
