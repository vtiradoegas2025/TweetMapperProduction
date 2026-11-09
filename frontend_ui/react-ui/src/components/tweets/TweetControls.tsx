/**
 * Tweet Controls Component
 * Configure tweet collection settings
 */
import React, { useState, useMemo, useEffect, useCallback, useRef } from 'react';
import { useIdentity, useProjectTeam } from '../../context/TeamContext';
import { browserStorage } from '../../utils/browserStorage';
import { tweetsAPI, jobsAPI, streamingAPI, Job, StreamingSession } from '../../services/api';
import { useApp, Layer } from '../../context/AppContext';
import { collectionWindowError } from '../domains/collectionWindow';
import { Toast } from '../common/Toast';
import { DEFAULT_TWEET_CONTROLS_CONFIG, TweetControlsConfig, TweetSearchMode } from './defaults';
import './TweetControls.css';

// Polling interval for archive-mode job status (5 seconds). Realtime
// collection now goes through SSE streaming, not job polling.
const JOB_POLL_INTERVAL = 5000;
// If a realtime stream connects but delivers NO raw tweets within this window,
// it is treated as dead (e.g. the WebSocket protocol isn't actually delivering)
// and we silently fall back to near-real-time polling. A genuinely quiet stream
// falls back too — harmless, since polling shows the same and recovers if dead.
const STREAM_SILENCE_FALLBACK_MS = 30_000;

// Collection type
interface TweetCollection {
  id: string;
  created_at: string;
  counts: {
    raw: number;
    filtered: number;
  };
  config_summary: string;
  is_active?: boolean;
}

// Weather preset configurations
const WEATHER_PRESETS = {
  hashtags: [
    { label: '#tornado', value: 'tornado' },
    { label: '#severeweather', value: 'severeweather' },
    { label: '#hail', value: 'hail' },
    { label: '#okwx', value: 'okwx' },
    { label: '#txwx', value: 'txwx' },
    { label: '#kswx', value: 'kswx' },
    { label: '#mowx', value: 'mowx' },
    { label: '#damage', value: 'damage' },
  ],
  terms: [
    { label: 'tornado', value: 'tornado' },
    { label: 'storm damage', value: 'storm damage' },
    { label: 'hail damage', value: 'hail damage' },
    { label: 'EF', value: 'EF' },
    { label: 'twister', value: 'twister' },
    { label: 'funnel cloud', value: 'funnel cloud' },
  ],
};

// Guided mode preset categories — compiled into hashtags/terms at collect time
const GUIDED_PRESETS_CONFIG: Record<string, {
  label: string;
  icon: string;
  description: string;
  hashtags: string[];
  terms: string[];
}> = {
  damage: {
    label: 'Damage Reports',
    icon: '🏚️',
    description: 'Structural and property damage from severe weather events',
    hashtags: ['stormdamage', 'tornadodamage', 'haildamage', 'winddamage', 'severeweather'],
    terms: [
      'storm damage', 'tornado damage', 'wind damage', 'hail damage',
      'structural damage', 'roof off', 'total loss',
      'storm destroyed', 'tornado destroyed', 'wind destroyed',
      'storm debris', 'tornado debris', 'wind debris',
      'trees down', 'power lines down', 'powerlines down',
      'building collapsed', 'house destroyed', 'homes destroyed',
      'neighborhood destroyed', 'roof ripped', 'roof gone',
      'leveled by tornado', 'flattened by storm',
      'NWS damage', 'weather damage', 'severe damage',
    ],
  },
  tornado: {
    label: 'Tornado Reports',
    icon: '🌪️',
    description: 'Tornado sightings, warnings, and EF-scale storm reports',
    hashtags: ['tornado', 'tornadowarning', 'tornadoemergency', 'severeweather'],
    terms: [
      'tornado', 'funnel cloud', 'twister',
      'tornado warning', 'tornado emergency',
      'tornado on the ground', 'tornado confirmed', 'tornado reported',
      'tornado touched down', 'tornado spotted', 'large tornado',
      'violent tornado', 'wedge tornado', 'multiple vortex',
      'EF0', 'EF1', 'EF2', 'EF3', 'EF4', 'EF5',
      'wall cloud', 'mesocyclone', 'supercell',
      'NWS confirmed tornado', 'storm report tornado',
    ],
  },
};

// Helper to get localStorage key for a project
const getTweetConfigKey = (projectKey: string) => `tweetmapper_tweet_config_${projectKey}`;

const DEFAULT_CONFIG: TweetControlsConfig = DEFAULT_TWEET_CONTROLS_CONFIG;

export const TweetControls: React.FC = () => {
  const { state, dispatch, savePersonalView } = useApp();
  const team = useProjectTeam();
  const { actor } = useIdentity();
  const sharedEditAllowed = !team || (team.isOwner && team.hasLease);
  const [configLoaded, setConfigLoaded] = useState(false);
  const [config, setConfig] = useState(DEFAULT_CONFIG);
  const [hashtagInput, setHashtagInput] = useState('');
  const [termInput, setTermInput] = useState('');
  const [blockedUserInput, setBlockedUserInput] = useState('');
  const [locationInput, setLocationInput] = useState('');
  const [collecting, setCollecting] = useState(false);
  const mountedRef = useRef(true);
  const startInFlightRef = useRef(false);
  const stopInFlightRef = useRef(false);
  const collectionRequestRef = useRef(0);
  const selectionRequestRef = useRef(0);
  const contentIntentRef = useRef(0);
  const currentProjectRef = useRef(state.currentProject?.key); currentProjectRef.current = state.currentProject?.key;
  const switchingRef = useRef(false);
  const [switchingCollection, setSwitchingCollection] = useState(false);
  const [collectionsLoaded, setCollectionsLoaded] = useState(false);
  const pollGenerationRef = useRef(0);
  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; collectionRequestRef.current += 1; pollGenerationRef.current += 1; };
  }, []);

  // Load config from localStorage when project changes
  useEffect(() => {
    if (!state.currentProject?.key) {
      setConfigLoaded(false);
      return;
    }

    const savedConfig = browserStorage.getItem(getTweetConfigKey(state.currentProject.key));
    if (savedConfig) {
      try {
        const parsed = JSON.parse(savedConfig);
        const merged = { ...DEFAULT_CONFIG, ...parsed };
        // Migration: old 'guided' configs without guidedPresets → 'advanced'
        if (parsed.queryMode === 'guided' && !parsed.guidedPresets) {
          if (parsed.hashtags?.length > 0 || parsed.extraTerms?.length > 0 || parsed.locationKeywords?.length > 0) {
            merged.queryMode = 'advanced';
          } else {
            merged.guidedPresets = DEFAULT_CONFIG.guidedPresets;
          }
        }
        setConfig(merged);
      } catch (e) {
        console.error('Failed to parse saved tweet config:', e);
        setConfig(DEFAULT_CONFIG);
      }
    } else {
      // Only reset to defaults for genuinely new projects
      setConfig(DEFAULT_CONFIG);
    }
    setConfigLoaded(true);
  }, [state.currentProject?.key]);

  // Save config to localStorage when it changes (but only after initial load)
  useEffect(() => {
    if (!state.currentProject?.key || !configLoaded) return;

    browserStorage.setItem(getTweetConfigKey(state.currentProject.key), JSON.stringify(config));
  }, [config, state.currentProject?.key, configLoaded]);
  const [message, setMessage] = useState<{ type: 'success' | 'error'; text: string } | null>(null);

  // Collection state
  const [collections, setCollections] = useState<TweetCollection[]>([]);
  const [activeCollectionId, setActiveCollectionId] = useState<string | null>(state.activeCollectionId || null);
  const activeCollectionIdRef = useRef(activeCollectionId);
  activeCollectionIdRef.current = activeCollectionId;
  const [loadingCollections, setLoadingCollections] = useState(false);

  // Background job state for archive (historical) collection. Realtime
  // collection runs through the SSE streaming path below and does NOT
  // create a Job — it lives in _StreamingSession on the backend instead.
  const [activeJob, setActiveJob] = useState<Job | null>(null);
  const followingJob = useRef(!actor);
  const [observedStream, setObservedStream] = useState<StreamingSession | null>(null);
  const followingStream = useRef(!actor);
  const unfollowRef = useRef<() => Promise<void>>(async () => {});
  const [followVersion, setFollowVersion] = useState(0);
  const streamRunning = isRunningStream(observedStream);
  const pollIntervalRef = useRef<NodeJS.Timeout | null>(null);

  // Streaming state (SSE) — the preferred realtime path; auto-falls back to polling.
  const eventSourceRef = useRef<EventSource | null>(null);
  // Dead-stream guard: count of raw tweets the stream has delivered, and the
  // watchdog timer that falls back to polling if it stays at 0.
  const streamTweetCountRef = useRef(0);
  const streamWatchdogRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [isStreaming, setIsStreaming] = useState(false);
  const [streamingStats, setStreamingStats] = useState<{
    tweetsReceived: number;
    tweetsFiltered: number;
    isConnected: boolean;
  } | null>(null);

  // Initial-check guard. The mount-time async checks (jobs, streaming
  // session, collections) all race against the first paint — without this
  // the user can click Collect before any of them resolve, fire a
  // duplicate /start, and hit "session already active". Starts true so
  // the button is disabled while we figure out the real state, then
  // flips false once every check has settled.
  const [checkingInitialState, setCheckingInitialState] = useState(true);

  // Usage info tooltip
  const [showUsageInfo, setShowUsageInfo] = useState(false);
  // Search mode help tooltip
  const [showModeHelp, setShowModeHelp] = useState(false);

  // Get domain state
  const domainState = state.domainState;
  const collectionConfig = state.activeDomain
    ? state.activeDomain.collection_config
    : domainState?.collectionConfig;
  const executedAt = state.activeDomain
    ? state.activeDomain.executed_at
    : state.domainStateLoaded ? undefined : domainState?.executedAt;
  const visibleLayers = useMemo(
    () => domainState?.visibleLayers ?? new Set<string>(),
    [domainState?.visibleLayers]
  );
  const layers = useMemo(
    () => domainState?.layers ?? [],
    [domainState?.layers]
  );

  // Check if domain is properly configured
  const isDomainExecuted = state.domainStateLoaded !== false && !!executedAt && !!collectionConfig?.start_time;

  // Lock rules depend on collection mode:
  //   Archive — user can run multiple collections (different queries, time
  //             windows, etc.). Lock only while a job is actively running.
  //   Realtime (streaming) — one-shot: once tweets are collected the form
  //             locks to prevent accidental re-triggers.
  // checkingInitialState always locks until mount-time checks resolve.
  const hasSavedCollection = collections.length > 0;
  const isArchiveMode = collectionConfig?.mode === 'archive';
  const isCollectionLocked =
    checkingInitialState
    || !collectionsLoaded
    || !configLoaded
    || switchingCollection
    || !!activeJob
    || isStreaming
    || streamRunning
    || (hasSavedCollection && !isArchiveMode);

  // Calculate bounds from visible layers
  const domainBounds = useMemo(() => {
    if (state.activeDomain?.geojson?.features?.length) {
      return calculateBounds(state.activeDomain.geojson);
    }
    const visibleLayersList = layers.filter((layer: Layer) => visibleLayers.has(layer.key));
    if (visibleLayersList.length === 0) return {};

    // Combine all features from visible layers
    const allFeatures: GeoJSON.Feature[] = visibleLayersList.flatMap((layer: Layer) => layer.geojson.features);
    if (allFeatures.length === 0) return {};

    const geojson: GeoJSON.FeatureCollection = {
      type: 'FeatureCollection',
      features: allFeatures,
    };

    return calculateBounds(geojson);
  }, [layers, visibleLayers, state.activeDomain?.geojson]);

  const hasRequiredDomainBounds = useMemo(
    () => hasCompleteBounds(domainBounds),
    [domainBounds]
  );

  // Fetch collections when project changes
  useEffect(() => {
    if (state.savedMapStateLoaded === false) return;
    const fetchCollections = async () => {
      if (!state.currentProject?.key) {
        setCollections([]);
        setActiveCollectionId(null);
        return;
      }

      const request = ++collectionRequestRef.current;
      const projectKey = state.currentProject.key;
      const intent = contentIntentRef.current;
      setLoadingCollections(true);
      setCollectionsLoaded(false);
      try {
        const response = await tweetsAPI.listCollections(state.currentProject.key);
        if (!mountedRef.current || request !== collectionRequestRef.current || currentProjectRef.current !== projectKey) return;
        if (!response.data.success) throw new Error('Could not load saved collections.');
        if (response.data.success) {
          setCollections(response.data.collections || []);
          if (intent !== contentIntentRef.current || followingJob.current || followingStream.current) { setCollectionsLoaded(true); return; }
          const selectedId = state.activeCollectionId || response.data.active_collection_id;
          activeCollectionIdRef.current = selectedId;
          setActiveCollectionId(selectedId);
          dispatch({ type: 'SET_ACTIVE_COLLECTION', payload: selectedId });

          // If there's an active collection, load all tweets for full map/export fidelity
          if (selectedId) {
            try {
              const tweetsResponse = await tweetsAPI.getAllTweets(
                state.currentProject.key,
                selectedId,
                'filtered'
              );
              if (!mountedRef.current || request !== collectionRequestRef.current || currentProjectRef.current !== projectKey || intent !== contentIntentRef.current || followingJob.current || followingStream.current) return;
              if (tweetsResponse.data.success) {
                dispatch({ type: 'SET_TWEETS', collectionId: selectedId, payload: tweetsResponse.data.tweets || [] });
              } else {
                console.error('Failed to load tweets: success=false', tweetsResponse.data);
                setMessage({ type: 'error', text: 'Failed to load tweets for the active collection.' });
              }
            } catch (tweetsError: any) {
              if (!mountedRef.current || request !== collectionRequestRef.current || currentProjectRef.current !== projectKey || intent !== contentIntentRef.current || followingJob.current || followingStream.current) return;
              console.error('Failed to load tweets:', tweetsError);
              setMessage({ type: 'error', text: `Failed to load tweets: ${tweetsError.message || 'Network error'}` });
            }
          }
          setCollectionsLoaded(true);
        }
      } catch (error) {
        if (!mountedRef.current || request !== collectionRequestRef.current || currentProjectRef.current !== projectKey || intent !== contentIntentRef.current) return;
        console.error('Failed to fetch collections:', error);
        setMessage({ type: 'error', text: 'Could not load saved collections. Reload before starting a collection.' });
      } finally {
        if (mountedRef.current && request === collectionRequestRef.current && currentProjectRef.current === projectKey) setLoadingCollections(false);
      }
    };

    fetchCollections();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [state.currentProject?.key, dispatch, state.savedMapStateLoaded]);

  // Promote a streaming session's saved collection_id into the active
  // collection: activate it server-side, refresh the local list, and load
  // the persisted tweets so the map shows what's actually on disk (not the
  // in-memory streaming buffer, which can drift after disconnects).
  const refreshCollectionsAndActivate = useCallback(async (newCollectionId: string | null, selectResult = true) => {
    if (!state.currentProject?.key) return;
    const projectKey = state.currentProject.key;

    const request = ++collectionRequestRef.current;
    const intent = contentIntentRef.current;
    const listResp = await tweetsAPI.listCollections(projectKey);
    if (!mountedRef.current || request !== collectionRequestRef.current || currentProjectRef.current !== projectKey) return;
    if (!listResp.data.success) throw new Error('Could not reload saved collections.');
    setCollections(listResp.data.collections || []);
    setCollectionsLoaded(true);
    if (!selectResult) return;
    if (intent !== contentIntentRef.current) return;
    const resolvedId = newCollectionId || activeCollectionIdRef.current || listResp.data.active_collection_id;
    activeCollectionIdRef.current = resolvedId || null;
    setActiveCollectionId(resolvedId || null);
    dispatch({ type: 'SET_ACTIVE_COLLECTION', payload: resolvedId || null });
    if (resolvedId && savePersonalView) savePersonalView({ collection_id: resolvedId }).catch(() => { if (mountedRef.current && currentProjectRef.current === projectKey && intent === contentIntentRef.current) setMessage({ type: 'error', text: 'The saved collection is available, but your personal selection could not be remembered.' }); });
    setCollectionsLoaded(true);
    if (resolvedId) {
      const tweetsResp = await tweetsAPI.getAllTweets(projectKey, resolvedId, 'filtered');
      if (!mountedRef.current || request !== collectionRequestRef.current || currentProjectRef.current !== projectKey || intent !== contentIntentRef.current) return;
      if (!tweetsResp.data.success) throw new Error('Could not load the saved collection tweets.');
      dispatch({ type: 'SET_TWEETS', collectionId: resolvedId, payload: tweetsResp.data.tweets || [] });
    } else {
      dispatch({ type: 'SET_TWEETS', collectionId: null, payload: [] });
    }
  }, [state.currentProject?.key, dispatch, savePersonalView]);

  // Stop the active streaming session and finalize the saved collection.
  // Defined before startStreaming so startStreaming can list it as a
  // dependency without violating react-hooks/exhaustive-deps.
  const stopStreaming = useCallback(async (
    hint?: { collectionId?: string | null; tweetsFiltered?: number | null; alreadyStopped?: boolean; error?: string | null } | null
  ) => {
    if (stopInFlightRef.current) return;
    stopInFlightRef.current = true;
    eventSourceRef.current?.close();
    eventSourceRef.current = null;
    if (streamWatchdogRef.current) clearTimeout(streamWatchdogRef.current);
    streamWatchdogRef.current = null;
    let resolvedCollectionId = hint?.collectionId || null;
    let resolvedCount = hint?.tweetsFiltered ?? null;
    try {
      if (state.currentProject?.key && !hint?.alreadyStopped) {
        const response = await streamingAPI.stop(state.currentProject.key);
        if (!response.data.success) throw new Error('The server did not confirm the stream stopped.');
        resolvedCollectionId = response.data.session?.collection_id || resolvedCollectionId;
        resolvedCount = response.data.session?.tweets_filtered ?? resolvedCount;
      }
      if (!mountedRef.current) return;
      setIsStreaming(false);
      setObservedStream(null);
      setStreamingStats(null);
      setCollecting(false);
      dispatch({ type: 'SET_LIVE_PREVIEW', payload: null });
      await refreshCollectionsAndActivate(followingStream.current ? resolvedCollectionId : null, followingStream.current);
      if (!mountedRef.current) return;
      setMessage(hint?.error ? { type: 'error', text: `Stream error: ${hint.error}` } : {
        type: 'success',
        text: resolvedCollectionId
          ? `Streaming ended. Saved ${resolvedCount == null ? '' : `${resolvedCount} `}tweets to a new collection.`
          : 'Streaming stopped. No new collection was saved.',
      });
    } catch (error: any) {
      if (mountedRef.current) {
        setMessage({ type: 'error', text: `Could not finish stopping the stream: ${error.response?.data?.error || error.message}. Retry Stop or reload the project.` });
      }
      throw error;
    } finally {
      stopInFlightRef.current = false;
    }
  }, [state.currentProject?.key, refreshCollectionsAndActivate, dispatch]);

  // Start a real-time streaming session (SSE from backend WebSocket bridge)
  const startStreaming = useCallback(() => {
    if (!state.currentProject?.key) return;
    contentIntentRef.current += 1;
    const projectKey = state.currentProject.key;

    const url = streamingAPI.eventsUrl(projectKey);
    eventSourceRef.current?.close();
    const es = new EventSource(url, { withCredentials: true });
    eventSourceRef.current = es;
    streamTweetCountRef.current = 0;
    followingStream.current = true;
    dispatch({ type: 'SET_LIVE_PREVIEW', payload: { kind: 'stream' } });
    setIsStreaming(true);
    setStreamingStats({ tweetsReceived: 0, tweetsFiltered: 0, isConnected: false });

    es.addEventListener('tweet', (event: MessageEvent) => {
      if (!mountedRef.current || eventSourceRef.current !== es) return;
      try {
        const tweet = JSON.parse(event.data);
        streamTweetCountRef.current += 1;
        if (followingStream.current) dispatch({ type: 'APPEND_TWEETS', payload: [tweet] });
        setStreamingStats(prev => prev ? {
          ...prev,
          tweetsFiltered: prev.tweetsFiltered + 1,
        } : prev);
      } catch (err) {
        console.warn('Failed to parse streaming tweet event:', err);
      }
    });

    es.addEventListener('heartbeat', (event: MessageEvent) => {
      if (!mountedRef.current || eventSourceRef.current !== es) return;
      try {
        const hb = JSON.parse(event.data);
        streamTweetCountRef.current = Math.max(streamTweetCountRef.current, hb.tweets_received ?? 0);
        setStreamingStats({
          tweetsReceived: hb.tweets_received ?? 0,
          tweetsFiltered: hb.tweets_filtered ?? 0,
          isConnected: hb.is_connected ?? false,
        });
      } catch { /* heartbeat parse failure is non-critical */ }
    });

    es.addEventListener('status', (event: MessageEvent) => {
      if (!mountedRef.current || eventSourceRef.current !== es) return;
      try {
        const status = JSON.parse(event.data);
        if (status.status === 'stopped' || status.error) {
          // collection_id is set by the backend once the in-progress
          // streaming session has been finalized into a permanent collection.
          // Pass it (and the persisted tweet count) through so stopStreaming
          // can switch the UI to it without relying on possibly-stale React state.
          stopStreaming({
            collectionId: status.collection_id ?? null,
            tweetsFiltered: status.tweets_filtered ?? null,
            alreadyStopped: status.status === 'stopped',
            error: status.error || null,
          }).catch(() => {});
        } else {
          streamTweetCountRef.current = Math.max(streamTweetCountRef.current, status.tweets_received ?? 0);
          setStreamingStats({
            tweetsReceived: status.tweets_received ?? 0,
            tweetsFiltered: status.tweets_filtered ?? 0,
            isConnected: status.is_connected ?? false,
          });
        }
      } catch { /* status parse failure is non-critical */ }
    });

    es.addEventListener('error', (event: Event) => {
      if (!mountedRef.current || eventSourceRef.current !== es || !(event as MessageEvent).data) return;
      try {
        const message = JSON.parse((event as MessageEvent).data).error;
        if (message) {
          unfollowRef.current().catch(() => {});
          setMessage({ type: 'error', text: `Live preview unavailable: ${message}. The shared collection continues.` });
        }
      } catch { /* transient errors are retried by EventSource */ }
    });

    es.onerror = () => {
      if (!mountedRef.current || eventSourceRef.current !== es) return;
      // EventSource auto-reconnects on transient errors.
      // If it transitions to CLOSED, the stream ended.
      if (es.readyState === EventSource.CLOSED) {
        unfollowRef.current().catch(() => {});
        setMessage({ type: 'error', text: 'The live preview disconnected. The shared collection was not stopped; check Operations for its status.' });
      }
    };
  }, [state.currentProject?.key, dispatch, stopStreaming]);

  // Poll job status for archive (historical) collection. Realtime
  // collection runs through SSE streaming and never creates a job, so
  // this is archive-only.
  const startPolling = useCallback((jobId: string) => {
    if (pollIntervalRef.current) clearInterval(pollIntervalRef.current);
    const generation = ++pollGenerationRef.current;
    let requestInFlight = false;
    const current = () => mountedRef.current && generation === pollGenerationRef.current;
    pollIntervalRef.current = setInterval(async () => {
      if (!state.currentProject?.key || requestInFlight || !current()) return;
      requestInFlight = true;
      try {
        const response = await jobsAPI.getStatus(state.currentProject.key, jobId);
        if (!current() || !response.data.success) return;
        const job = response.data.job;
        setActiveJob(job);
        const terminal = ['completed', 'failed', 'cancelled'].includes(job.status);
        // Cancellation is requested before its worker finishes persisting.
        if (terminal && !job.worker_active) {
          if (pollIntervalRef.current) clearInterval(pollIntervalRef.current);
          pollIntervalRef.current = null;
          setCollecting(false);
          if (followingJob.current) dispatch({ type: 'SET_LIVE_PREVIEW', payload: null });
          try {
            if (job.result?.collection_id) await refreshCollectionsAndActivate(followingJob.current ? job.result.collection_id : null, followingJob.current);
            if (!current()) return;
            if (job.status === 'failed') {
              setMessage({ type: 'error', text: job.error || 'Collection failed' });
            } else if (job.status === 'cancelled') {
              setMessage({ type: 'success', text: job.result?.collection_id
                ? 'Collection stopped and its saved results are ready.'
                : 'Collection stopped. No new collection was saved.' });
            } else if (!job.result?.collection_id) {
              setMessage({ type: 'error', text: 'Collection finished without a saved collection. Check project logs before retrying.' });
            } else {
              setMessage({ type: 'success', text: `Collected ${job.result?.counts?.filtered || 0} tweets successfully!` });
            }
          } catch (error: any) {
            if (current()) setMessage({ type: 'error', text: `Collection ended but saved results could not be loaded: ${error.message}` });
          } finally {
            if (current()) setActiveJob(null);
          }
        } else if (job.status === 'running' && followingJob.current && job.config?.mode === 'realtime') {
          const intent = contentIntentRef.current;
          const preview = await jobsAPI.getPreview(state.currentProject.key, jobId);
          if (current() && followingJob.current && intent === contentIntentRef.current && preview.data?.success) dispatch({ type: 'SET_TWEETS', payload: preview.data.tweets || [] });
        }
      } catch (error) {
        if (current()) console.error('Failed to poll job status:', error);
      } finally {
        requestInFlight = false;
      }
    }, JOB_POLL_INTERVAL);
  }, [state.currentProject?.key, dispatch, refreshCollectionsAndActivate]);

  // Check for active jobs / streaming sessions on mount. Both archive
  // jobs and streaming sessions outlive the React component, so when the
  // user navigates back to TweetControls we have to ask the backend what
  // is currently running and reattach. Without this, the React state
  // resets to "idle" and the user can press Collect again, which then
  // fails with "session already active" because the backend still owns it.
  //
  // checkingInitialState gates the Collect button while these checks are
  // in flight — the alternative is a race where the user clicks Collect
  // before the status response lands and we issue a duplicate /start.
  useEffect(() => {
    const projectKey = state.currentProject?.key;
    let disposed = false;
    if (!projectKey) {
      setCheckingInitialState(false);
      return;
    }

    setCheckingInitialState(true);

    const checkActiveJobs = async () => {
      try {
        const response = await jobsAPI.getActive(projectKey, 'tweet_collection');
        if (disposed) return;
          if (response.data.success && response.data.jobs.length > 0) {
            // Resume polling for the most recent active job
            const job = response.data.jobs[0];
            setActiveJob(job);
            setCollecting(true);
            followingJob.current = !actor || (state.livePreview?.kind === 'job' && state.livePreview.jobId === job.job_id);
            startPolling(job.job_id);
          }
      } catch (error) {
        console.error('Failed to check for active jobs:', error);
      }
    };

    const checkActiveStream = async () => {
      try {
        const response = await streamingAPI.status(projectKey);
        if (disposed) return;
        if (response.data.success && response.data.session?.is_finalizing) {
          setCollecting(true);
          setIsStreaming(true);
          await stopStreaming({ error: response.data.session.error });
        } else if (response.data.success && response.data.active && response.data.session) {
          // Reattach: open a fresh SSE subscriber against the still-running
          // backend session. The backend supports multiple concurrent
          // subscribers per session, and a new subscriber clears the
          // idle-grace timer so the watchdog won't reap us.
          const session = response.data.session;
          setObservedStream(session);
          if (!actor || state.livePreview?.kind === 'stream') startStreaming();
          setCollecting(true);
          setStreamingStats({
            tweetsReceived: session.tweets_received ?? 0,
            tweetsFiltered: session.tweets_filtered ?? 0,
            isConnected: session.is_connected ?? false,
          });
        }
      } catch (error) {
        console.error('Failed to check for active streaming session:', error);
      }
    };

    // Run both checks in parallel; once both have settled (success or
    // failure), unblock the Collect button. allSettled — not all — so a
    // single failed check doesn't leave the user permanently locked.
    Promise.allSettled([checkActiveJobs(), checkActiveStream()]).finally(() => {
      if (!disposed) setCheckingInitialState(false);
    });

    // Cleanup on unmount or when the active project changes. We close the
    // local SSE connection but DO NOT tell the backend to stop the
    // session — the user is likely just navigating within the SPA and
    // expects to come back to a still-running stream. The backend's
    // idle-grace watchdog will reap orphaned sessions after
    // STREAMING_IDLE_TIMEOUT_SECONDS (default 10 minutes); the pagehide
    // listener below catches real tab/window close.
    return () => {
      disposed = true;
      pollGenerationRef.current += 1;
      if (streamWatchdogRef.current) clearTimeout(streamWatchdogRef.current);
      streamWatchdogRef.current = null;
      if (pollIntervalRef.current) {
        clearInterval(pollIntervalRef.current);
      }
      if (eventSourceRef.current) {
        eventSourceRef.current.close();
        eventSourceRef.current = null;
      }
    };
  // Follow state is read once when a session attaches; opening another tab cannot opt in a viewer.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [state.currentProject?.key, startPolling, startStreaming, stopStreaming, actor?.id]);

  const viewedProjectKey = state.currentProject?.key;
  // Closing a viewer must never stop another analyst's shared collection.
  // Server result/deadline/idle limits bound collectors independently of tabs.
  useEffect(() => {
    if (!viewedProjectKey || !observedStream || isStreaming) return;
    const timer = setInterval(async () => {
      try {
        const response = await streamingAPI.status(viewedProjectKey);
        if (!mountedRef.current) return;
        const session = response.data.session;
        setObservedStream(session);
        if (session) setStreamingStats({ tweetsReceived: session.tweets_received, tweetsFiltered: session.tweets_filtered, isConnected: session.is_connected });
        if (!response.data.active && !session?.is_finalizing) { await refreshCollectionsAndActivate(null, false); setCollecting(false); setObservedStream(null); setMessage({ type: 'success', text: 'The shared collection ended. Select its saved result when ready.' }); }
      } catch { /* next status refresh retries */ }
    }, 15000);
    return () => clearInterval(timer);
  }, [viewedProjectKey, observedStream, isStreaming, refreshCollectionsAndActivate]);

  const detachPreview = () => {
    const intent = ++contentIntentRef.current;
    followingJob.current = false; followingStream.current = false;
    eventSourceRef.current?.close(); eventSourceRef.current = null;
    if (streamWatchdogRef.current) clearTimeout(streamWatchdogRef.current);
    streamWatchdogRef.current = null;
    if (mountedRef.current) { setIsStreaming(false); setFollowVersion((value) => value + 1); }
    dispatch({ type: 'SET_LIVE_PREVIEW', payload: null });
    return intent;
  };
  const unfollow = async () => {
    const intent = detachPreview();
    const projectKey = state.currentProject?.key;
    const selected = activeCollectionIdRef.current;
    if (projectKey) {
      dispatch({ type: 'SET_ACTIVE_COLLECTION', payload: selected, reload: true });
      try {
        const response = await tweetsAPI.getAllTweets(projectKey, selected || undefined, 'filtered');
        if (intent !== contentIntentRef.current || currentProjectRef.current !== projectKey || followingJob.current || followingStream.current || activeCollectionIdRef.current !== selected) return;
        if (!response.data.success) throw new Error('Could not restore the selected collection.');
        const resolved = selected || response.data.collection_id || null;
        if (resolved !== selected) dispatch({ type: 'SET_ACTIVE_COLLECTION', payload: resolved, expectedCollectionId: selected });
        dispatch({ type: 'SET_TWEETS', collectionId: resolved, payload: response.data.tweets || [] });
      } catch {
        if (intent === contentIntentRef.current && currentProjectRef.current === projectKey) dispatch({ type: 'SET_ERROR', collectionId: selected, onlyIfUnloaded: true, payload: { message: 'The selected saved collection could not be restored. Choose it again or reload to retry.', source: 'TweetControls' } });
      }
    }
  };

  unfollowRef.current = unfollow;

  // Cancel active streaming session or background archive job
  const handleCancelJob = async () => {
    if (!state.currentProject?.key) return;

    try {
      // Stop streaming if active
      if (isStreaming || streamRunning) {
        await stopStreaming();
        return;
      }
      // Cancel background archive job if active
      if (activeJob) {
        const response = await jobsAPI.cancel(state.currentProject.key, activeJob.job_id);
        if (!response.data.success) {
          setMessage({ type: 'error', text: response.data.message || 'Failed to cancel job' });
          return;
        }
      }
      setMessage({ type: 'success', text: 'Stopping collection. Waiting for saved results...' });
    } catch (error: any) {
      setMessage({ type: 'error', text: `Failed to cancel: ${error.message}` });
    }
  };

  // Switch active collection
  const handleSwitchCollection = async (collectionId: string) => {
    if (!state.currentProject?.key || switchingRef.current || (collectionId === activeCollectionId && !state.livePreview && !followingJob.current && !followingStream.current && state.tweetsLoaded !== false)) return;
    switchingRef.current = true;
    setSwitchingCollection(true);
    collectionRequestRef.current += 1;
    const request = ++selectionRequestRef.current;
    const projectKey = state.currentProject.key;
    const intent = detachPreview();
    const current = () => request === selectionRequestRef.current && intent === contentIntentRef.current && currentProjectRef.current === projectKey;
    try {
      activeCollectionIdRef.current = collectionId;
      setActiveCollectionId(collectionId);
      dispatch({ type: 'SET_ACTIVE_COLLECTION', payload: collectionId, reload: true });
      let remembered = true;
      const persistence = savePersonalView?.({ collection_id: collectionId }).catch(() => {
        remembered = false;
        if (current()) dispatch({ type: 'SET_ERROR', collectionId, payload: { message: 'Your collection is available, but the personal selection could not be remembered. Save it again before leaving.', source: 'TweetControls' } });
      });
      const response = await tweetsAPI.getAllTweets(projectKey, collectionId, 'filtered');
      if (!current()) return;
      if (!response.data.success) throw new Error('Could not load collection tweets.');
      dispatch({ type: 'LOAD_TWEETS', collectionId, payload: response.data.tweets || [] });
      await persistence;
      if (mountedRef.current && current() && remembered) setMessage({ type: 'success', text: 'Your selected collection was updated. Other analysts’ views are unchanged.' });
    } catch (error: any) {
      if (!current()) return;
      const message = `Failed to switch collection: ${error.response?.data?.error || error.message}`;
      if (mountedRef.current) setMessage({ type: 'error', text: message });
      dispatch({ type: 'SET_ERROR', collectionId, onlyIfUnloaded: true, payload: { message, source: 'TweetControls' } });
    } finally {
      switchingRef.current = false;
      if (mountedRef.current) setSwitchingCollection(false);
    }
  };

  const handleCollect = async () => {
    if (!sharedEditAllowed) { setMessage({ type: 'error', text: 'The project owner must acquire shared editing before starting a collection.' }); return; }
    if (startInFlightRef.current || collecting || activeJob || isStreaming || isCollectionLocked) return;
    if (!state.currentProject) {
      setMessage({ type: 'error', text: 'Please select a project first' });
      return;
    }

    // Hard guard for streaming/realtime mode: once a collection is saved the
    // form locks — user must create a new project to collect again. Archive
    // mode allows additional collections (different queries, time windows).
    if (hasSavedCollection && !isArchiveMode) {
      setMessage({
        type: 'error',
        text: 'This project already has a saved streaming collection. Create a new project to collect again.',
      });
      return;
    }

    // Validate domain is executed
    if (!isDomainExecuted) {
      setMessage({ type: 'error', text: 'Please execute a domain first. Go to Domain Selection tab, configure the time window, select layers, and click Execute Domain.' });
      return;
    }

    // Validate time configuration from domain
    if (!collectionConfig?.start_time) {
      setMessage({ type: 'error', text: 'Domain missing start time. Please go to Domain Selection and reconfigure.' });
      return;
    }

    if (!hasRequiredDomainBounds) {
      setMessage({
        type: 'error',
        text: 'Domain bounds are required for collection. Ensure at least one executed domain layer is visible, then retry.',
      });
      return;
    }

    const windowError = collectionWindowError(collectionConfig);
    if (windowError) {
      setMessage({ type: 'error', text: windowError });
      return;
    }

    if (config.queryMode === 'guided' && config.guidedPresets.length === 0) {
      setMessage({ type: 'error', text: 'Please select at least one category (Damage or Tornado).' });
      return;
    }

    if (config.queryMode === 'raw' && !config.rawQuery.trim()) {
      setMessage({ type: 'error', text: 'Raw query cannot be empty when Search Mode is set to Raw Query.' });
      return;
    }

    startInFlightRef.current = true;
    setCollecting(true);

    // Last-line-of-defense check: even if every React-side guard says it's
    // safe to start, the backend may still own a session this client
    // doesn't know about (browser crash, separate tab, watchdog hasn't
    // reaped yet). Ask before issuing /start so we reattach instead of
    // colliding with "session already active".
    try {
      const liveStatus = await streamingAPI.status(state.currentProject.key);
      if (!mountedRef.current) { startInFlightRef.current = false; return; }
      if (liveStatus.data.success && liveStatus.data.session?.is_finalizing) {
        setIsStreaming(true);
        await stopStreaming({ error: liveStatus.data.session.error });
        startInFlightRef.current = false;
        return;
      }
      if (liveStatus.data.success && liveStatus.data.active && liveStatus.data.session) {
        const session = liveStatus.data.session;
        startStreaming();
        setCollecting(true);
        setStreamingStats({
          tweetsReceived: session.tweets_received ?? 0,
          tweetsFiltered: session.tweets_filtered ?? 0,
          isConnected: session.is_connected ?? false,
        });
        setMessage({
          type: 'success',
          text: 'Reattached to the existing streaming session for this project.',
        });
        startInFlightRef.current = false;
        return;
      }
    } catch (statusErr) {
      // Non-fatal: if the status check fails we still try to start so a
      // transient network glitch doesn't permanently block the user.
      console.warn('Pre-start streaming status check failed:', statusErr);
    }

    setCollecting(true);
    setMessage(null);
    try {
      // Compile effective query terms based on search mode.
      // Both 'guided' (presets) and 'advanced' (manual) map to backend
      // query_mode='guided'; the difference is where the terms come from.
      let effectiveHashtags: string[] = [];
      let effectiveTerms: string[] = [];
      let effectiveLocationKeywords: string[] = [];
      let backendQueryMode: string = 'guided';

      if (config.queryMode === 'guided') {
        for (const presetKey of config.guidedPresets) {
          const preset = GUIDED_PRESETS_CONFIG[presetKey];
          if (preset) {
            effectiveHashtags.push(...preset.hashtags);
            effectiveTerms.push(...preset.terms);
          }
        }
        effectiveHashtags = Array.from(new Set(effectiveHashtags));
        effectiveTerms = Array.from(new Set(effectiveTerms));
      } else if (config.queryMode === 'advanced') {
        effectiveHashtags = config.hashtags;
        effectiveTerms = config.extraTerms;
        effectiveLocationKeywords = config.locationKeywords;
      } else {
        backendQueryMode = 'raw';
      }

      const tweetCollectionConfig = {
        project_key: state.currentProject.key,
        max_results: config.maxResults,
        searches_per_minute: config.searchesPerMinute,
        hashtags: effectiveHashtags,
        extra_terms: effectiveTerms,
        location_keywords: effectiveLocationKeywords,
        blocked_users: config.blockedUsers,
        query_mode: backendQueryMode,
        raw_query: config.queryMode === 'raw' ? config.rawQuery.trim() : '',
        guided_presets: config.queryMode === 'guided' ? config.guidedPresets : undefined,
        min_likes: config.minLikes,
        verified_only: config.verifiedOnly,
        media_required: config.queryMode === 'guided' || config.mediaRequired,
        severe_weather_only: config.severeWeatherOnly,
        start_time: collectionConfig.start_time,
        end_time: collectionConfig.end_time || undefined,
        mode: collectionConfig.mode || 'realtime',
        archive_window_days: collectionConfig.archive_window_days || 30,
        domain_bounds: domainBounds,
      };

      const isRealtimeMode = tweetCollectionConfig.mode === 'realtime';

      // Start the background polling job. Used for archive collection AND as the
      // automatic fallback when realtime WebSocket streaming can't connect.
      const runPollingCollection = async (viaRealtimeFallback: boolean) => {
        contentIntentRef.current += 1;
        followingJob.current = true;
        const response = await tweetsAPI.collectAsync(tweetCollectionConfig);
        if (!mountedRef.current) return;
        if (response.data.success && response.data.job_id) {
          dispatch({ type: 'SET_LIVE_PREVIEW', payload: { kind: 'job', jobId: response.data.job_id } });
          setActiveJob({
            job_id: response.data.job_id,
            project_key: state.currentProject!.key,
            type: 'tweet_collection',
            status: 'pending',
            config: tweetCollectionConfig,
            progress: { current: 0, total: config.maxResults, message: 'Starting collection...' },
            created_at: new Date().toISOString(),
          });
          startPolling(response.data.job_id);
          setMessage({
            type: 'success',
            text: viaRealtimeFallback
              ? 'Live streaming is unavailable right now — collecting in near-real-time instead. New tweets will appear on the map as they are found.'
              : 'Tweet collection started. You can close this tab and it will continue in the background.',
          });
        } else if (response.data.active_job_id) {
          setMessage({ type: 'error', text: 'A collection is already running. Please wait for it to complete or cancel it.' });
          setCollecting(false);
        } else {
          setMessage({ type: 'error', text: response.data.error || 'Failed to start collection' });
          setCollecting(false);
        }
      };

      // Realtime → try WebSocket streaming first; if the socket can't connect
      // (e.g. the API key lacks the streaming entitlement, so /start returns a
      // failure), fall back automatically to near-real-time polling. The user
      // never chooses — it's seamless.
      if (isRealtimeMode) {
        try {
          const streamResponse = await streamingAPI.start(
            state.currentProject.key,
            tweetCollectionConfig
          );
          if (!mountedRef.current) return;
          if (streamResponse.data.success) {
            setObservedStream(streamResponse.data.session || null);
            dispatch({ type: 'SET_TWEETS', payload: [] });
            startStreaming();
            setMessage({ type: 'success', text: 'Live stream connected — waiting for tweets. If none arrive shortly, we will switch to near-real-time polling.' });
            // Dead-stream guard: if the socket connected but delivers no raw
            // tweets within the window (e.g. the protocol isn't actually
            // delivering), tear the stream down and fall back to polling.
            if (streamWatchdogRef.current) clearTimeout(streamWatchdogRef.current);
            streamWatchdogRef.current = setTimeout(async () => {
              streamWatchdogRef.current = null;
              if (!eventSourceRef.current || streamTweetCountRef.current > 0) return;
              eventSourceRef.current.close();
              eventSourceRef.current = null;
              setIsStreaming(false);
              setStreamingStats(null);
              const pk = state.currentProject?.key;
              try {
                if (pk) {
                  const stopped = await streamingAPI.stop(pk);
                  if (!stopped.data.success) throw new Error('Stream stop was not confirmed.');
                }
              } catch {
                if (mountedRef.current) {
                  startStreaming();
                  setMessage({ type: 'error', text: 'Could not stop the silent stream. Polling was not started; use Stop to retry.' });
                }
                return;
              }
              try {
                if (mountedRef.current) await runPollingCollection(true);
              } catch (error: any) {
                if (mountedRef.current) {
                  setCollecting(false);
                  setMessage({ type: 'error', text: `The stream stopped, but polling could not start: ${error.response?.data?.error || error.message}` });
                }
              }
            }, STREAM_SILENCE_FALLBACK_MS);
            return;
          }
          // 2xx but not connected → fall back to polling.
          await runPollingCollection(true);
        } catch (error: any) {
          // Invalid config, authorization, and an existing session must not
          // silently change collection mode. Only unavailability can fall back.
          const status = error?.response?.status;
          if (status && ![502, 503, 504].includes(status)) throw error;
          await runPollingCollection(true);
        }
        return;
      }

      // Archive mode → background async job + status polling.
      await runPollingCollection(false);
    } catch (error: any) {
      setMessage({ type: 'error', text: `Failed to start collection: ${error.response?.data?.error || error.message}` });
      setCollecting(false);
    } finally {
      startInFlightRef.current = false;
    }
  };

  // Hashtag handlers
  const addHashtag = () => {
    const value = hashtagInput.trim().replace(/^#/, ''); // Remove leading # if present
    if (value && !config.hashtags.includes(value)) {
      setConfig({ ...config, hashtags: [...config.hashtags, value] });
      setHashtagInput('');
    }
  };

  const removeHashtag = (hashtag: string) => {
    setConfig({ ...config, hashtags: config.hashtags.filter((h) => h !== hashtag) });
  };

  const addPresetHashtag = (value: string) => {
    if (!config.hashtags.includes(value)) {
      setConfig({ ...config, hashtags: [...config.hashtags, value] });
    }
  };

  // Term handlers
  const addTerm = () => {
    if (termInput.trim() && !config.extraTerms.includes(termInput.trim())) {
      setConfig({ ...config, extraTerms: [...config.extraTerms, termInput.trim()] });
      setTermInput('');
    }
  };

  const removeTerm = (term: string) => {
    setConfig({ ...config, extraTerms: config.extraTerms.filter((t) => t !== term) });
  };

  const addPresetTerm = (value: string) => {
    if (!config.extraTerms.includes(value)) {
      setConfig({ ...config, extraTerms: [...config.extraTerms, value] });
    }
  };

  // Blocked users handlers
  const addBlockedUser = () => {
    const value = blockedUserInput.trim().replace(/^@/, ''); // Remove leading @ if present
    if (value && !config.blockedUsers.includes(value)) {
      setConfig({ ...config, blockedUsers: [...config.blockedUsers, value] });
      setBlockedUserInput('');
    }
  };

  const removeBlockedUser = (user: string) => {
    setConfig({ ...config, blockedUsers: config.blockedUsers.filter((u) => u !== user) });
  };

  // Location keywords handlers
  const addLocation = () => {
    if (locationInput.trim() && !config.locationKeywords.includes(locationInput.trim())) {
      setConfig({ ...config, locationKeywords: [...config.locationKeywords, locationInput.trim()] });
      setLocationInput('');
    }
  };

  const removeLocation = (location: string) => {
    setConfig({ ...config, locationKeywords: config.locationKeywords.filter((l) => l !== location) });
  };

  // Format date for display
  const formatDate = (isoString: string | undefined) => {
    if (!isoString) return 'Not set';
    try {
      const date = new Date(isoString);
      return date.toLocaleString('en-US', {
        month: 'short',
        day: 'numeric',
        year: 'numeric',
        hour: 'numeric',
        minute: '2-digit',
        hour12: true,
      });
    } catch {
      return isoString;
    }
  };

  return (
    <div className="tweet-controls">
      <h2>Tweet Collection Settings</h2>

      {/* Domain Status */}
      {!isDomainExecuted && (
        <div className="domain-warning">
          <span>⚠️</span>
          <span>No domain executed. Go to Domain Selection tab to configure and execute a domain before collecting tweets.</span>
        </div>
      )}

      {isDomainExecuted && (
        <div className="domain-info domain-info--compact">
          <span className="domain-info-title">Domain Configuration</span>
          <div className="domain-details">
            <span><strong>Mode:</strong> {collectionConfig?.mode || 'realtime'}</span>
            <span><strong>Start:</strong> {formatDate(collectionConfig?.start_time)}</span>
            {collectionConfig?.end_time && (
              <span><strong>End:</strong> {formatDate(collectionConfig.end_time)}</span>
            )}
            <span><strong>Executed features:</strong> {state.activeDomain?.geojson.features.length || visibleLayers.size}</span>
          </div>
          {!isArchiveMode && <p>Realtime collects new matching tweets from now. Use Archive for a past time window.</p>}
        </div>
      )}

      {!hasRequiredDomainBounds && (
        <div className="domain-info">
          <p><strong>Action needed:</strong> save and execute a domain with valid coordinates before collecting.</p>
        </div>
      )}

      {hasSavedCollection && !isArchiveMode && (
        <div className="collection-locked-notice">
          <span className="collection-locked-icon">🔒</span>
          <div className="collection-locked-content">
            <strong>Collection locked.</strong>
            <span>
              This project has a saved streaming collection. Settings are
              read-only to prevent accidental resets. Create a new project
              to run another collection with different parameters.
            </span>
          </div>
        </div>
      )}

      {!sharedEditAllowed && <p className="workspace-notice">You can browse saved collections independently. Starting a collection requires the project owner’s shared editing session.</p>}
      {collections.length > 0 && (
        <div className="collection-selector">
          <h3>Tweet Collections ({collections.length})</h3>
          <div className="collection-list">
            {loadingCollections ? (
              <p className="loading">Loading collections...</p>
            ) : (
              collections.map((collection) => (
                <div
                  key={collection.id}
                  className={`collection-item ${collection.id === activeCollectionId ? 'active' : ''}`}
                  aria-disabled={switchingCollection}
                  onClick={() => handleSwitchCollection(collection.id)}
                >
                  <div className="collection-header">
                    <span className="collection-id">{collection.id}</span>
                    {collection.id === activeCollectionId && (
                      <span className="active-badge">Active</span>
                    )}
                  </div>
                  <div className="collection-meta">
                    <span className="collection-counts">
                      {collection.counts.filtered} tweets ({collection.counts.raw} raw)
                    </span>
                    <span className="collection-date">
                      {formatDate(collection.created_at)}
                    </span>
                  </div>
                  <div className="collection-config">
                    {collection.config_summary}
                  </div>
                </div>
              ))
            )}
          </div>
        </div>
      )}

      {/* Editable form controls — locked once a saved collection exists.
          The native <fieldset disabled> attribute disables every form
          control (input/select/textarea/button) inside it without any
          per-element disabled props, and the matching CSS dims them. */}
      <fieldset className="tweet-form-fieldset" disabled={isCollectionLocked || collecting || !sharedEditAllowed}>
      {/* Search mode */}
      <div className="control-group">
        <div className="search-mode-label">
          <label>Search Mode:</label>
          <div className="search-mode-help-container">
            <button
              type="button"
              className="search-mode-help-btn"
              onClick={() => setShowModeHelp(prev => !prev)}
              title="What do these modes do?"
            >
              ?
            </button>
            {showModeHelp && (
              <div className="search-mode-help-tooltip">
                <div className="search-mode-help-header">
                  <span>Search Modes</span>
                  <button type="button" onClick={() => setShowModeHelp(false)}>×</button>
                </div>
                <div className="search-mode-help-body">
                  <div className="search-mode-help-item">
                    <strong>Guided</strong>
                    <p>Select preset categories (Damage, Tornado) and TweetMapper builds the query for you. Only collects tweets with photos or videos.</p>
                  </div>
                  <div className="search-mode-help-item">
                    <strong>Advanced</strong>
                    <p>Manually add hashtags, search terms, and location keywords. Full control over all filters including media requirements.</p>
                  </div>
                  <div className="search-mode-help-item">
                    <strong>Raw Query</strong>
                    <p>Write a Twitter search query directly using full query syntax. For experienced users who need exact control.</p>
                  </div>
                </div>
              </div>
            )}
          </div>
        </div>
        <select
          value={config.queryMode}
          onChange={(e) =>
            setConfig({
              ...config,
              queryMode: e.target.value as TweetSearchMode,
            })
          }
        >
          <option value="guided">Guided</option>
          <option value="advanced">Advanced</option>
          <option value="raw">Raw Query</option>
        </select>
      </div>

      {/* Guided mode: preset category cards */}
      {config.queryMode === 'guided' && (
        <div className="control-group">
          <label>What are you looking for?</label>
          <div className="guided-presets-grid">
            {Object.entries(GUIDED_PRESETS_CONFIG).map(([key, preset]) => (
              <button
                key={key}
                type="button"
                className={`preset-card ${config.guidedPresets.includes(key) ? 'active' : ''}`}
                onClick={() => {
                  const newPresets = config.guidedPresets.includes(key)
                    ? config.guidedPresets.filter(p => p !== key)
                    : [...config.guidedPresets, key];
                  setConfig({ ...config, guidedPresets: newPresets });
                }}
              >
                <div className="preset-card-header">
                  <span className="preset-card-icon">{preset.icon}</span>
                  <span className="preset-card-title">{preset.label}</span>
                  {config.guidedPresets.includes(key) && <span className="preset-card-check">✓</span>}
                </div>
                <p className="preset-card-description">{preset.description}</p>
              </button>
            ))}
          </div>
          {config.guidedPresets.length === 0 && (
            <p className="preset-warning">Select at least one category to collect tweets.</p>
          )}
        </div>
      )}

      {config.queryMode === 'raw' && (
        <div className="control-group">
          <label>Raw Query:</label>
          <textarea
            placeholder='Example: ("tornado warning" OR #okwx) (Moore OR Norman)'
            value={config.rawQuery}
            onChange={(e) => setConfig({ ...config, rawQuery: e.target.value })}
            rows={4}
          />
        </div>
      )}
      </fieldset>

      {/* Collection Selector */}

      {/* Editable form controls (continued) — second fieldset so the
          Collection Selector above can stay interactive even when the
          rest of the form is locked. */}
      <fieldset className="tweet-form-fieldset" disabled={isCollectionLocked || collecting || !sharedEditAllowed}>
      {config.queryMode === 'advanced' && (
        <>
          {/* Weather Presets */}
          <div className="control-group">
            <label>Weather Presets (Quick Add):</label>
            <div className="preset-section">
              <div className="preset-row">
                <span className="preset-label">Hashtags:</span>
                <div className="preset-buttons">
                  {WEATHER_PRESETS.hashtags.map((preset) => (
                    <button
                      key={preset.value}
                      className={`preset-btn ${config.hashtags.includes(preset.value) ? 'active' : ''}`}
                      onClick={() => addPresetHashtag(preset.value)}
                      disabled={config.hashtags.includes(preset.value)}
                    >
                      {preset.label}
                    </button>
                  ))}
                </div>
              </div>
              <div className="preset-row">
                <span className="preset-label">Terms:</span>
                <div className="preset-buttons">
                  {WEATHER_PRESETS.terms.map((preset) => (
                    <button
                      key={preset.value}
                      className={`preset-btn ${config.extraTerms.includes(preset.value) ? 'active' : ''}`}
                      onClick={() => addPresetTerm(preset.value)}
                      disabled={config.extraTerms.includes(preset.value)}
                    >
                      {preset.label}
                    </button>
                  ))}
                </div>
              </div>
            </div>
          </div>

          {/* Hashtags */}
          <div className="control-group">
            <label>Hashtags:</label>
            <div className="tag-input">
              <input
                type="text"
                placeholder="Add hashtag (without #)"
                value={hashtagInput}
                onChange={(e) => setHashtagInput(e.target.value)}
                onKeyPress={(e) => e.key === 'Enter' && addHashtag()}
              />
              <button onClick={addHashtag}>Add</button>
            </div>
            <div className="tag-list">
              {config.hashtags.map((hashtag) => (
                <span key={hashtag} className="tag tag-hashtag">
                  #{hashtag}
                  <button onClick={() => removeHashtag(hashtag)}>×</button>
                </span>
              ))}
            </div>
          </div>

          {/* Location Keywords */}
          <div className="control-group">
            <label>Location Keywords:</label>
            <div className="tag-input">
              <input
                type="text"
                placeholder="Add city, state, or region (e.g., Oklahoma, Moore)"
                value={locationInput}
                onChange={(e) => setLocationInput(e.target.value)}
                onKeyPress={(e) => e.key === 'Enter' && addLocation()}
              />
              <button onClick={addLocation}>Add</button>
            </div>
            <div className="tag-list">
              {config.locationKeywords.map((location) => (
                <span key={location} className="tag tag-location">
                  📍 {location}
                  <button onClick={() => removeLocation(location)}>×</button>
                </span>
              ))}
            </div>
          </div>

          {/* Extra Search Terms */}
          <div className="control-group">
            <label>Extra Search Terms:</label>
            <div className="tag-input">
              <input
                type="text"
                placeholder="Add search term"
                value={termInput}
                onChange={(e) => setTermInput(e.target.value)}
                onKeyPress={(e) => e.key === 'Enter' && addTerm()}
              />
              <button onClick={addTerm}>Add</button>
            </div>
            <div className="tag-list">
              {config.extraTerms.map((term) => (
                <span key={term} className="tag">
                  {term}
                  <button onClick={() => removeTerm(term)}>×</button>
                </span>
              ))}
            </div>
          </div>
        </>
      )}

      {/* Blocked Users */}
      <div className="control-group">
        <label>Blocked Users:</label>
        <div className="tag-input">
          <input
            type="text"
            placeholder="Add username to exclude (without @)"
            value={blockedUserInput}
            onChange={(e) => setBlockedUserInput(e.target.value)}
            onKeyPress={(e) => e.key === 'Enter' && addBlockedUser()}
          />
          <button onClick={addBlockedUser}>Add</button>
        </div>
        <div className="tag-list">
          {config.blockedUsers.map((user) => (
            <span key={user} className="tag tag-blocked">
              @{user}
              <button onClick={() => removeBlockedUser(user)}>×</button>
            </span>
          ))}
        </div>
      </div>

      {/* Filters */}
      <div className="control-group">
        <label>Filters:</label>
        <div className="filter-checkboxes">
          <label className="checkbox-label">
            <input
              type="checkbox"
              checked={config.verifiedOnly}
              onChange={(e) => setConfig({ ...config, verifiedOnly: e.target.checked })}
            />
            Verified accounts only
          </label>
          {config.queryMode === 'guided' ? (
            <span className="filter-note">📷 Photos & videos only (required in Guided mode)</span>
          ) : (
            <label className="checkbox-label">
              <input
                type="checkbox"
                checked={config.mediaRequired}
                onChange={(e) => setConfig({ ...config, mediaRequired: e.target.checked })}
              />
              Media required (photos/videos)
            </label>
          )}
          <label className="checkbox-label">
            <input
              type="checkbox"
              checked={config.severeWeatherOnly}
              onChange={(e) => setConfig({ ...config, severeWeatherOnly: e.target.checked })}
            />
            Severe weather relevance only
          </label>
        </div>
      </div>

      {/* Numeric Controls */}
      <div className="control-row">
        <div className="control-group half">
          <label>Min Likes:</label>
          <input
            type="number"
            value={config.minLikes}
            onChange={(e) => setConfig({ ...config, minLikes: parseInt(e.target.value) || 0 })}
          />
        </div>
        <div className="control-group half">
          <label>Max Fetched Tweets:</label>
          <input
            type="number"
            min="1"
            value={config.maxResults}
            onChange={(e) => setConfig({ ...config, maxResults: Math.max(1, parseInt(e.target.value) || 1) })}
          />
        </div>
      </div>

      {!isArchiveMode && (
      <div className="control-group">
        <label>Searches Per Minute:</label>
        <input
          type="number"
          min="1"
          value={config.searchesPerMinute}
          onChange={(e) => setConfig({ ...config, searchesPerMinute: Math.max(1, parseInt(e.target.value) || 1) })}
        />
      </div>
      )}
      </fieldset>

      {/* Collect Button with Usage Info */}
      <div className="collect-section">
        {/* Live streaming panel (realtime mode). Streaming runs as a server-side
            session, not a Job, so it has its own panel separate from activeJob. */}
        {(isStreaming || streamRunning) && (
          <div className="job-progress-section">
            <div className="job-progress-header">
              <span className="job-status">
                {streamingStats?.isConnected ? '🔴 Live Streaming' : '⏳ Connecting…'}
              </span>
              <button
                className="btn-cancel-job"
                onClick={handleCancelJob}
                title="Stop streaming"
                disabled={!!actor && !actor.is_admin && observedStream?.actor_id !== actor.id && (!!observedStream?.actor_id || !team?.isOwner)}
              >
                ✕ Stop
              </button>
            </div>
            <div className="job-progress-message">
              Received {streamingStats?.tweetsReceived ?? 0} tweets
              {' · '}
              {streamingStats?.tweetsFiltered ?? 0} matched filters
            </div>
            <div className="workspace-actions">
              {isStreaming ? <button onClick={unfollow}>Stop following preview</button> : <button onClick={() => { dispatch({ type: 'SET_TWEETS', payload: [] }); startStreaming(); }}>Follow live preview in my view</button>}
              <span className="workspace-muted">{observedStream?.actor_name ? `Started by ${observedStream.actor_name}` : 'Shared collection'}</span>
            </div>
            <div className="job-progress-note">
              The shared collection continues when a viewer closes a tab. Use Stop and wait for saving to end it.
            </div>
          </div>
        )}

        {/* Background archive job panel. Realtime collection no longer creates
            jobs, so activeJob always represents an archive collection. */}
        {activeJob && (
          <div className="job-progress-section">
            <div className="job-progress-header">
              <span className="job-status">
                {activeJob.status === 'pending' ? '⏳ Starting…' :
                 activeJob.status === 'running' ? '🔄 Collecting…' : activeJob.worker_active ? 'Saving results…' : '✓ Complete'}
              </span>
              <button
                className="btn-cancel-job"
                onClick={handleCancelJob}
                title="Cancel collection"
                disabled={!!actor && !actor.is_admin && (activeJob.actor_id || activeJob.config?._actor?.id) !== actor.id && (!!(activeJob.actor_id || activeJob.config?._actor?.id) || !team?.isOwner)}
              >
                ✕ Cancel
              </button>
            </div>
            <div className="job-progress-message">
              {activeJob.progress?.message || 'Processing...'}
            </div>
            {activeJob.progress?.total > 0 && (
              <div className="job-progress-bar-container">
                <div
                  className="job-progress-bar"
                  style={{ width: `${Math.min(100, (activeJob.progress.current / activeJob.progress.total) * 100)}%` }}
                />
              </div>
            )}
            <div className="workspace-actions">
              {followingJob.current ? <button onClick={unfollow}>Stop following preview</button> : <button onClick={() => { contentIntentRef.current += 1; followingJob.current = true; setFollowVersion(followVersion + 1); dispatch({ type: 'SET_LIVE_PREVIEW', payload: { kind: 'job', jobId: activeJob.job_id } }); }}>Follow this collection in my view</button>}
              <span className="workspace-muted">{activeJob.actor_name || 'Shared collection'}</span>
            </div>
            <div className="job-progress-note">
              You can close this tab. Collection continues on the server.
            </div>
          </div>
        )}

        {/* Always show collect button (disabled when streaming, a job is
            running, this project already has a saved collection, or the
            mount-time status checks haven't resolved yet) */}
        <button
          className="btn-primary btn-collect"
          onClick={handleCollect}
          disabled={collecting || !isDomainExecuted || isCollectionLocked || !sharedEditAllowed}
        >
          {checkingInitialState || !collectionsLoaded
            ? '⏳ Checking session…'
            : hasSavedCollection && !isArchiveMode
              ? '🔒 Collection Saved'
              : collecting
                ? '✓ Tweet Collection Started!'
                : activeJob || isStreaming
                  ? 'Collection Running...'
                  : hasSavedCollection && isArchiveMode
                    ? 'Collect More Tweets'
                    : 'Collect Tweets'}
        </button>

        <div className="usage-info-container">
          <button
            className="usage-info-btn"
            onClick={() => setShowUsageInfo(!showUsageInfo)}
            title="API Usage Info"
          >
            ℹ️
          </button>

          {showUsageInfo && (
            <div className="usage-info-tooltip">
              <div className="usage-info-header">
                <span>Twitter API Usage</span>
                <button onClick={() => setShowUsageInfo(false)}>×</button>
              </div>
              <div className="usage-info-content">
                <p className="usage-info-intro">
                  TweetMapper uses <strong>twitterAPI.io</strong> for tweet collection.
                </p>

                <div className="usage-estimate">
                  <strong>Collection limit:</strong>
                  <p>Up to {config.maxResults.toLocaleString()} fetched tweets across this collection. Fewer may match your filters.</p>
                  <p>API calls can incur provider charges. Check your provider account for current prices and usage.</p>
                </div>
                <div className="usage-note">
                  <strong>Request rate:</strong> up to {config.searchesPerMinute} searches per minute in polling mode.
                </div>
              </div>
            </div>
          )}
        </div>
      </div>

      {state.tweets.length > 0 && !isStreaming && !activeJob && (
        <div className="tweet-stats">
          <p>Collected: {state.tweets.length} tweets</p>
        </div>
      )}
      <Toast message={message} onClose={() => setMessage(null)} />
    </div>
  );
};

function hasCompleteBounds(bounds: {
  north?: number;
  south?: number;
  east?: number;
  west?: number;
} | {}): boolean {
  if (!bounds || typeof bounds !== 'object') return false;
  const candidate = bounds as Record<string, unknown>;
  const required = ['north', 'south', 'east', 'west'];
  return required.every((key) => Number.isFinite(Number(candidate[key])));
}

function calculateBounds(geojson: GeoJSON.FeatureCollection): {
  north: number;
  south: number;
  east: number;
  west: number;
} | {} {
  let minLat = Infinity;
  let maxLat = -Infinity;
  let minLon = Infinity;
  let maxLon = -Infinity;

  const updateBounds = (coord: unknown) => {
    if (!Array.isArray(coord) || coord.length < 2) return;
    const lon = Number(coord[0]);
    const lat = Number(coord[1]);
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return;
    if (lat < -90 || lat > 90 || lon < -180 || lon > 180) return;
    minLat = Math.min(minLat, lat);
    maxLat = Math.max(maxLat, lat);
    minLon = Math.min(minLon, lon);
    maxLon = Math.max(maxLon, lon);
  };

  const walkCoordinates = (coords: unknown) => {
    if (!Array.isArray(coords)) return;

    // Coordinate pair: [lon, lat]
    if (coords.length >= 2 && typeof coords[0] === 'number' && typeof coords[1] === 'number') {
      updateBounds(coords);
      return;
    }

    // Nested coordinates (LineString, Polygon, MultiPolygon, etc.)
    coords.forEach(walkCoordinates);
  };

  const walkGeometry = (geometry: GeoJSON.Geometry | null | undefined) => {
    if (!geometry) return;

    if (geometry.type === 'GeometryCollection') {
      geometry.geometries?.forEach(walkGeometry);
      return;
    }

    if ('coordinates' in geometry) {
      walkCoordinates(geometry.coordinates);
    }
  };

  geojson.features.forEach((feature) => {
    walkGeometry(feature?.geometry);
  });

  // Return empty bounds when no valid coordinates are present.
  if (!Number.isFinite(minLat) || !Number.isFinite(maxLat) || !Number.isFinite(minLon) || !Number.isFinite(maxLon)) {
    return {};
  }

  return {
    north: maxLat,
    south: minLat,
    east: maxLon,
    west: minLon,
  };
}

function isRunningStream(session: StreamingSession | null): boolean { return !!session && (session.is_running || !!session.is_finalizing); }
