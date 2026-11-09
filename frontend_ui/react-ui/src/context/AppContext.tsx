/**
 * Global Application Context
 * Manages application-wide state
 */
import React, { createContext, useContext, useReducer, ReactNode, useEffect, useCallback, useRef } from 'react';
import { browserStorage } from '../utils/browserStorage';
import { Project, Domain, Tweet, MapData, CollectionConfig, TweetFilters } from '../types';
import { workspaceAPI, PersonalView } from '../services/workspace';
import type { MapState } from '../services/api';
import { forgetPersonalViewWrites, knownInterruptedViewWrite, personalViewContainsPatch, personalViewDocumentId, personalViewWriteKey, recordPersonalViewWrite, samePersonalView } from '../utils/personalViewWrites';

export interface Layer {
  key: string;
  name: string;
  geojson: GeoJSON.FeatureCollection;
  visible: boolean;
  filename?: string;
}

export interface DomainState {
  layers: Layer[];
  selectedLayers: Set<string>;
  visibleLayers: Set<string>;
  collectionConfig: CollectionConfig | null;
  loadedFilename: string | null;
  executedAt: string | null; // ISO timestamp when domain was executed
}

interface MapViewSettings {
  filters: TweetFilters;
  showDomainLayers: boolean;
  showTweetLayers: boolean;
  basemap?: string;
}

export interface LivePreview { kind: 'stream' | 'job'; jobId?: string }

interface AppState {
  currentProject: Project | null;
  activeCollectionId: string | null;
  personalView: PersonalView | null;
  livePreview: LivePreview | null;
  activeDomain: Domain | null;
  domainStateLoaded: boolean;
  domainState: DomainState | null;
  tweets: Tweet[];
  tweetsLoaded: boolean;
  mapData: MapData | null;
  mapViewSettings: MapViewSettings | null;
  savedMapState: MapState | null;
  savedMapStateLoaded: boolean;
  error: { message: string; source?: string } | null;
}

type AppAction = (
  | { type: 'SET_PROJECT'; payload: Project | null }
  | { type: 'SET_ACTIVE_COLLECTION'; payload: string | null; expectedCollectionId?: string | null; reload?: boolean }
  | { type: 'SET_PERSONAL_VIEW'; payload: PersonalView }
  | { type: 'SET_LIVE_PREVIEW'; payload: LivePreview | null }
  | { type: 'SET_DOMAIN'; payload: Domain | null }
  | { type: 'SET_DOMAIN_STATE'; payload: DomainState }
  | { type: 'UPDATE_DOMAIN_LAYERS'; payload: Layer[] }
  | { type: 'UPDATE_SELECTED_LAYERS'; payload: Set<string> }
  | { type: 'UPDATE_VISIBLE_LAYERS'; payload: Set<string> }
  | { type: 'UPDATE_COLLECTION_CONFIG'; payload: CollectionConfig }
  | { type: 'SET_EXECUTED_AT'; payload: string | null }
  | { type: 'SET_TWEETS'; payload: Tweet[]; collectionId?: string | null }
  | { type: 'LOAD_TWEETS'; payload: Tweet[]; collectionId?: string | null }
  | { type: 'APPEND_TWEETS'; payload: Tweet[] }
  | { type: 'SET_MAP'; payload: MapData | null }
  | { type: 'SET_ERROR'; payload: { message: string; source?: string }; collectionId?: string | null; onlyIfUnloaded?: boolean }
  | { type: 'CLEAR_ERROR' }
  | { type: 'CLEAR_STATE' }
  | { type: 'SET_MAP_VIEW_SETTINGS'; payload: MapViewSettings }
  | { type: 'SET_SAVED_MAP_STATE'; payload: MapState | null }
) & { projectKey?: string | null };

const initialState: AppState = {
  currentProject: null,
  activeCollectionId: null,
  personalView: null,
  livePreview: null,
  activeDomain: null,
  domainStateLoaded: false,
  domainState: null,
  tweets: [],
  tweetsLoaded: false,
  mapData: null,
  mapViewSettings: null,
  savedMapState: null,
  savedMapStateLoaded: false,
  error: null,
};

function appReducer(state: AppState, action: AppAction): AppState {
  // Async work keeps the dispatch from the project that started it. A late
  // response must not populate a different project's state after navigation.
  if (action.projectKey !== undefined && action.projectKey !== (state.currentProject?.key ?? null)) {
    return state;
  }
  switch (action.type) {
    case 'SET_PROJECT': {
      // When switching to a different project, clear project-scoped state
      // so stale tweets/map/domain from the previous project don't leak through.
      // Same-project re-sets (e.g. manifest refresh) preserve state.
      const switching = action.payload?.key !== state.currentProject?.key;
      if (switching) {
        return {
          ...state,
          currentProject: action.payload,
          activeCollectionId: null,
          personalView: null,
          livePreview: null,
          tweets: [],
          tweetsLoaded: false,
          mapData: null,
          mapViewSettings: null,
          savedMapState: null,
          savedMapStateLoaded: false,
          activeDomain: null,
          domainStateLoaded: false,
          domainState: null,
          error: null,
        };
      }
      return { ...state, currentProject: action.payload };
    }
    case 'SET_ACTIVE_COLLECTION':
      if (action.expectedCollectionId !== undefined && (state.activeCollectionId !== action.expectedCollectionId || state.livePreview)) return state;
      if (state.activeCollectionId === action.payload && !action.reload) return state;
      return { ...state, activeCollectionId: action.payload, tweets: [], tweetsLoaded: false, error: state.error?.source === 'TweetControls' ? null : state.error,
        mapData: state.mapData ? { ...state.mapData, tweet_count: 0, geojson: { ...state.mapData.geojson, features: state.mapData.geojson.features.filter((feature) => feature.properties?.layer_type !== 'tweet') } } : null,
      };
    case 'SET_LIVE_PREVIEW':
      return { ...state, livePreview: action.payload };
    case 'SET_PERSONAL_VIEW':
      return { ...state, personalView: action.payload };
    case 'SET_DOMAIN':
      return {
        ...state, activeDomain: action.payload, domainStateLoaded: true,
        domainState: state.domainState ? {
          ...state.domainState,
          collectionConfig: action.payload?.collection_config || state.domainState.collectionConfig,
          executedAt: action.payload?.executed_at || null,
        } : null,
      };
    case 'SET_DOMAIN_STATE':
      return { ...state, domainState: state.domainStateLoaded ? {
        ...action.payload,
        executedAt: state.activeDomain?.executed_at || null,
      } : action.payload };
    case 'UPDATE_DOMAIN_LAYERS':
      return {
        ...state,
        domainState: state.domainState
          ? { ...state.domainState, layers: action.payload }
          : { layers: action.payload, selectedLayers: new Set(), visibleLayers: new Set(), collectionConfig: null, loadedFilename: null, executedAt: null },
      };
    case 'UPDATE_SELECTED_LAYERS':
      return {
        ...state,
        domainState: state.domainState
          ? { ...state.domainState, selectedLayers: action.payload }
          : { layers: [], selectedLayers: action.payload, visibleLayers: new Set(), collectionConfig: null, loadedFilename: null, executedAt: null },
      };
    case 'UPDATE_VISIBLE_LAYERS':
      return {
        ...state,
        domainState: state.domainState
          ? { ...state.domainState, visibleLayers: action.payload }
          : { layers: [], selectedLayers: new Set(), visibleLayers: action.payload, collectionConfig: null, loadedFilename: null, executedAt: null },
      };
    case 'UPDATE_COLLECTION_CONFIG':
      return {
        ...state,
        domainState: state.domainState
          ? { ...state.domainState, collectionConfig: action.payload }
          : { layers: [], selectedLayers: new Set(), visibleLayers: new Set(), collectionConfig: action.payload, loadedFilename: null, executedAt: null },
      };
    case 'SET_EXECUTED_AT':
      return {
        ...state,
        domainState: state.domainState
          ? { ...state.domainState, executedAt: action.payload }
          : { layers: [], selectedLayers: new Set(), visibleLayers: new Set(), collectionConfig: null, loadedFilename: null, executedAt: action.payload },
      };
    case 'SET_TWEETS':
      if (action.collectionId !== undefined && (action.collectionId !== state.activeCollectionId || state.livePreview)) return state;
      // The map frame stores domain/viewport data. Markers come from tweets,
      // so replacing a preview must not unmount the map and reset its view.
      return { ...state, tweets: action.payload, tweetsLoaded: true };
    case 'LOAD_TWEETS':
      // Restore tweets (e.g. after page refresh) without clearing mapData.
      if (state.tweetsLoaded || state.livePreview || (action.collectionId !== undefined && action.collectionId !== state.activeCollectionId)) return state;
      return { ...state, tweets: action.payload, tweetsLoaded: true };
    case 'APPEND_TWEETS': {
      // Merge new tweets with existing, deduplicating by id
      const existingIds = new Set(state.tweets.map(t => t.id));
      const newTweets = action.payload.filter((tweet) => {
        if (existingIds.has(tweet.id)) return false;
        existingIds.add(tweet.id);
        return true;
      });
      return { ...state, tweets: [...state.tweets, ...newTweets], tweetsLoaded: true };
    }
    case 'SET_MAP':
      return { ...state, mapData: action.payload };
    case 'SET_MAP_VIEW_SETTINGS':
      return { ...state, mapViewSettings: action.payload };
    case 'SET_SAVED_MAP_STATE':
      return { ...state, savedMapState: action.payload, savedMapStateLoaded: true };
    case 'SET_ERROR':
      if (action.collectionId !== undefined && (action.collectionId !== state.activeCollectionId || state.livePreview || (action.onlyIfUnloaded && state.tweetsLoaded))) return state;
      return { ...state, error: action.payload };
    case 'CLEAR_ERROR':
      return { ...state, error: null };
    case 'CLEAR_STATE':
      return initialState;
    default:
      return state;
  }
}

interface AppContextType {
  state: AppState;
  dispatch: React.Dispatch<AppAction>;
  loadDomainState: (projectKey: string) => Promise<void>;
  saveDomainState: (projectKey: string) => Promise<void>;
  savePersonalView: (patch: PersonalView, replay?: { baseView?: PersonalView }) => Promise<PersonalView>;
}

const AppContext = createContext<AppContextType | null>(null);

export const useApp = () => {
  const context = useContext(AppContext);
  if (!context) {
    throw new Error('useApp must be used within AppProvider');
  }
  return context;
};

interface AppProviderProps {
  children: ReactNode;
}

export const AppProvider: React.FC<AppProviderProps> = ({ children }) => {
  const [state, reducerDispatch] = useReducer(appReducer, initialState);
  const currentProjectKey = state.currentProject?.key;
  const dispatch = useCallback((action: AppAction) => {
    reducerDispatch(action.type === 'SET_PROJECT' ? action : {
      ...action,
      projectKey: action.projectKey !== undefined ? action.projectKey : currentProjectKey ?? null,
    });
  }, [currentProjectKey]);

  // ProjectView resolves the route's project. Cached selections must not race
  // a shared/bookmarked URL or a user's explicit project selection.

  // Save current project key to localStorage when it changes
  useEffect(() => {
    if (state.currentProject) {
      browserStorage.setItem('currentProjectKey', state.currentProject.key);
    } else {
      browserStorage.removeItem('currentProjectKey');
    }
  }, [state.currentProject]);

  // Load domain state from localStorage when project changes
  useEffect(() => {
    if (!currentProjectKey) {
      // Clear domain state when no project is selected
      dispatch({ type: 'SET_DOMAIN_STATE', payload: {
        layers: [],
        selectedLayers: new Set(),
        visibleLayers: new Set(),
        collectionConfig: null,
        loadedFilename: null,
        executedAt: null,
      }});
      return;
    }

    const savedState = browserStorage.getItem(`domainState_${currentProjectKey}`);
    if (savedState) {
      try {
        const parsed = JSON.parse(savedState);
        const domainState: DomainState = {
          layers: parsed.layers || [],
          selectedLayers: new Set(parsed.selectedLayers || []),
          visibleLayers: new Set(parsed.visibleLayers || []),
          collectionConfig: parsed.collectionConfig || null,
          loadedFilename: parsed.loadedFilename || null,
          executedAt: parsed.executedAt || null,
        };
        dispatch({ type: 'SET_DOMAIN_STATE', payload: domainState });
      } catch (e) {
        console.error('Failed to load domain state from localStorage', e);
        // Clear state on error
        dispatch({ type: 'SET_DOMAIN_STATE', payload: {
          layers: [],
          selectedLayers: new Set(),
          visibleLayers: new Set(),
          collectionConfig: null,
          loadedFilename: null,
          executedAt: null,
        }});
      }
    } else {
      // No saved state for this project, clear domain state
      dispatch({ type: 'SET_DOMAIN_STATE', payload: {
        layers: [],
        selectedLayers: new Set(),
        visibleLayers: new Set(),
        collectionConfig: null,
        loadedFilename: null,
        executedAt: null,
      }});
    }

    // Refresh canonical context without discarding editable browser layer drafts.
    loadDomainState(currentProjectKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentProjectKey]);

  const personalViews = useRef(new Map<string, { view: PersonalView; revision: number; queue: Promise<unknown>; blocked?: boolean }>());
  const viewDocument = useRef<string | null>(null);
  if (!viewDocument.current) viewDocument.current = personalViewDocumentId();
  const savePersonalView = useCallback(async (patch: PersonalView, replay?: { baseView?: PersonalView }) => {
    if (!currentProjectKey) throw new Error('Select a project first.');
    const key = currentProjectKey;
    let entry = personalViews.current.get(key);
    if (!entry) { entry = { view: {}, revision: 0, queue: Promise.resolve() }; personalViews.current.set(key, entry); }
    const target = entry;
    const writeKey = personalViewWriteKey(key);
    const operation = target.queue.catch(() => {}).then(async () => {
      const conflict = () => Object.assign(new Error('Your personal view changed in another tab. Reload before saving more changes.'), { code: 'personal_view_conflict' });
      if (target.blocked) throw conflict();
      if (replay !== undefined) {
        // Even an already-matching snapshot needs a CAS barrier: an older
        // interrupted own PUT may still commit after this restore read.
        if (!personalViewContainsPatch(target.view, patch) && !samePersonalView(target.view, replay?.baseView)
          && !knownInterruptedViewWrite(writeKey, viewDocument.current!, target.view, target.revision)) {
          target.blocked = true;
          throw conflict();
        }
      }
      let view = { ...target.view, ...patch };
      let sentRevision = target.revision;
      let sentId: string | undefined;
      const recoveredIds: string[] = [];
      const send = async (payload: PersonalView, revision: number) => {
        const sent = recordPersonalViewWrite(writeKey, viewDocument.current!, revision, payload);
        sentId = sent.id; sentRevision = revision;
        try { return await workspaceAPI.saveView(key, payload, revision); }
        catch (failure: any) {
          // A rejected client write did not commit. Transport/server failures
          // stay recorded because their outcome can be uncertain at reload.
          if (failure?.response?.status >= 400 && failure.response.status < 500) forgetPersonalViewWrites(writeKey, [sent.id]);
          throw failure;
        }
      };
      let response;
      try {
        try { response = await send(view, target.revision); }
        catch (failure: any) {
          if (failure?.response?.status !== 412) throw failure;
          const latest = await workspaceAPI.view(key).catch(() => null);
          const fresh = latest?.data;
          const interrupted = fresh?.success && fresh.view && knownInterruptedViewWrite(writeKey, viewDocument.current!, fresh.view, fresh.revision ?? -1);
          if (!interrupted || !fresh?.view) throw failure;
          // Only the exact next revision of a known prior-page PUT permits a
          // single rebase. Any other tab/device write retains normal blocking.
          recoveredIds.push(interrupted.id);
          view = { ...fresh.view, ...patch };
          response = await send(view, fresh.revision!);
        }
      } catch (error: any) { if (error?.response?.status === 412) target.blocked = true; throw error; }
      target.view = response.data.view;
      target.revision = response.data.revision ?? sentRevision + 1;
      forgetPersonalViewWrites(writeKey, [...recoveredIds, ...(sentId ? [sentId] : [])]);
      dispatch({ type: 'SET_PERSONAL_VIEW', payload: target.view, projectKey: key });
      return target.view;
    });
    target.queue = operation;
    return operation;
  }, [currentProjectKey, dispatch]);

  // Personal views have their own revision and never activate project defaults.
  useEffect(() => {
    if (!currentProjectKey) return;
    const key = currentProjectKey;
    let disposed = false;
    const restore = async () => {
      const readViews = () => Promise.allSettled([workspaceAPI.view(key), workspaceAPI.state(key), import('../services/api').then(({ mapsAPI }) => mapsAPI.getState(key))]);
      let results: Awaited<ReturnType<typeof readViews>>;
      while (true) {
        const existing = personalViews.current.get(key);
        const queue = existing?.queue;
        if (queue) {
          await queue.catch(() => {});
          if (disposed) return;
          if (personalViews.current.get(key) !== existing || existing?.queue !== queue) continue;
        }
        results = await readViews();
        if (disposed) return;
        // A save can also start while the GET is in flight. Never replace its
        // target/queue with a stale snapshot; settle it and read again instead.
        if (personalViews.current.get(key) !== existing || existing?.queue !== queue) continue;
        break;
      }
      const personal = results[0].status === 'fulfilled' ? results[0].value.data : null;
      const publishedCandidate = results[1].status === 'fulfilled' ? results[1].value.data.published_view : null;
      const published = publishedCandidate && Object.keys(publishedCandidate).length ? publishedCandidate : null;
      const legacy = results[2].status === 'fulfilled' ? results[2].value.data.state : null;
      const own = personal?.view && Object.keys(personal.view).length > 0 ? personal.view : null;
      const view: PersonalView = own || published || legacy || {};
      personalViews.current.set(key, { view, revision: personal?.revision || 0, queue: Promise.resolve() });
      dispatch({ type: 'SET_PERSONAL_VIEW', payload: view, projectKey: key });
      dispatch({ type: 'SET_SAVED_MAP_STATE', payload: Object.keys(view).length ? view : null, projectKey: key });
      const collectionId = view.collection_id || state.currentProject?.active_collection_id || null;
      dispatch({ type: 'SET_ACTIVE_COLLECTION', payload: collectionId, projectKey: key });
      try {
        const { tweetsAPI } = await import('../services/api');
        const response = collectionId ? await tweetsAPI.getAllTweets(key, collectionId) : await tweetsAPI.getAllTweets(key);
        if (disposed || !response.data.success) return;
        const resolvedId = collectionId || response.data.collection_id || null;
        if (resolvedId !== collectionId) dispatch({ type: 'SET_ACTIVE_COLLECTION', payload: resolvedId, expectedCollectionId: collectionId, projectKey: key });
        dispatch({ type: 'LOAD_TWEETS', payload: response.data.tweets || [], collectionId: resolvedId, projectKey: key });
      } catch (error: any) {
        if (!disposed && error?.response?.status !== 404) console.warn('Could not restore the selected collection:', error);
      }
    };
    restore();
    return () => { disposed = true; };
    // The selected project starts one restore; later personal selections own their state.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentProjectKey]);

  // Save domain state to localStorage whenever it changes (scoped by project)
  useEffect(() => {
    if (state.domainState && state.currentProject) {
      const toSave = {
        layers: state.domainState.layers,
        selectedLayers: Array.from(state.domainState.selectedLayers),
        visibleLayers: Array.from(state.domainState.visibleLayers),
        collectionConfig: state.domainState.collectionConfig,
        loadedFilename: state.domainState.loadedFilename,
        executedAt: state.domainState.executedAt,
      };
      browserStorage.setItem(`domainState_${state.currentProject.key}`, JSON.stringify(toSave));
    }
  }, [state.domainState, state.currentProject]);

  const loadDomainState = async (projectKey: string) => {
    try {
      const { domainsAPI } = await import('../services/api');
      const response = await domainsAPI.get(projectKey);
      if (response.data.success && response.data.domain) {
        const domain = response.data.domain;
        dispatch({
          type: 'SET_DOMAIN',
          payload: domain,
          projectKey,
        });
      }
    } catch (error: any) {
      // A browser cache cannot establish execution on a missing backend domain.
      // Keep its editable layers, but require an explicit save and execution.
      if (error?.response?.status === 404) {
        dispatch({ type: 'SET_DOMAIN', payload: null, projectKey });
        return;
      }
      console.error('Failed to load domain state', error);
      dispatch({ type: 'SET_ERROR', payload: { message: `Failed to load domain: ${error.message || 'Unknown error'}`, source: 'AppContext' } });
    }
  };

  const saveDomainState = async (projectKey: string) => {
    if (!state.domainState) return;
    
    try {
      const { domainsAPI } = await import('../services/api');
      const selected = state.domainState.layers.filter((layer) =>
        state.domainState!.visibleLayers.has(layer.key)
      );
      const selectedGeojson: GeoJSON.FeatureCollection = {
        type: 'FeatureCollection',
        features: selected.flatMap((layer) => layer.geojson.features),
      };
      
      const response = await domainsAPI.set(projectKey, {
        geojson: selectedGeojson,
        full_geojson: { type: 'FeatureCollection', features: state.domainState.layers.flatMap((layer) => layer.geojson.features) },
        selected_layer_keys: Array.from(state.domainState.visibleLayers),
        collection_config: state.domainState.collectionConfig || undefined,
      });
      if (response.data.success) dispatch({ type: 'SET_DOMAIN', payload: response.data.domain, projectKey });
    } catch (error: any) {
      console.error('Failed to save domain state', error);
      dispatch({ type: 'SET_ERROR', payload: { message: `Failed to save domain: ${error.message || 'Unknown error'}`, source: 'AppContext' } });
    }
  };

  return (
    <AppContext.Provider value={{ state, dispatch, loadDomainState, saveDomainState, savePersonalView }}>
      {children}
    </AppContext.Provider>
  );
};
