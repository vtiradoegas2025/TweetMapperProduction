import { requestProjectKey, sharedHeaders, acceptProjectRevision } from './projectAccess';
/**
 * API Client for TweetMapper Backend
 */
import axios from 'axios';
import {
  Project, Domain, Tweet, MapData, LayerConfig, CollectionConfig, ProjectLogSummary,
  DamageSnapshot, DamageStatus, DamageSnapshotEntry,
  RadarCandidates, RadarLoop, RadarLoopEntry, RadarFieldKey, RadarQuality, SortOption,
} from '../types';

const API_BASE_URL = process.env.REACT_APP_API_URL || 'http://localhost:5000/api';

export const api = axios.create({
  withCredentials: true,
  baseURL: API_BASE_URL,
  timeout: 30_000, // 30s default; long operations (downloads) override per-request
  headers: {
    'Content-Type': 'application/json',
  },
});

api.interceptors.request.use((config: any) => {
  const key = requestProjectKey(config);
  if (key) {
    config._projectKey = key;
    config.headers = { ...sharedHeaders(key), ...config.headers };
  }
  return config;
});

// Global response interceptor: surface actionable errors instead of swallowing them
api.interceptors.response.use(
  (response) => {
    const teamKey = String(response.config.url || '').match(/^\/team\/projects\/([^/]+)/)?.[1];
    const key = (response.config as any)._projectKey || (response.headers?.['x-project-revision'] && teamKey ? decodeURIComponent(teamKey) : null);
    if (key) acceptProjectRevision(key, response.headers?.['x-project-revision'] ?? response.data?.project_revision);
    return response;
  },
  (error) => {
    if (error.code === 'ECONNABORTED') {
      console.error('[API] Request timed out:', error.config?.url);
    } else if (!error.response) {
      console.error('[API] Network error (backend may be down):', error.message);
    } else if (error.response.status === 502 || error.response.status === 503) {
      console.error('[API] Backend unavailable:', error.response.status);
    }
    return Promise.reject(error);
  }
);

// Shared config for long-running download requests (5 min timeout)
const DOWNLOAD_REQUEST_CONFIG = { responseType: 'blob' as const, timeout: 300_000 };

// Helper function to trigger file download from blob
const downloadBlob = (blob: Blob, filename: string) => {
  const url = window.URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  window.URL.revokeObjectURL(url);
};

// Projects API
export const projectsAPI = {
  list: () => api.get<{ success: boolean; projects: Project[] }>('/projects'),
  create: (data: { name: string; description?: string }) =>
    api.post<{ success: boolean; project: Project }>('/projects', data),
  get: (id: string) =>
    api.get<{ success: boolean; project: Project }>(`/projects/${id}`),
  update: (id: string, data: Partial<Project>) =>
    api.put<{ success: boolean; project: Project }>(`/projects/${id}`, data),
  delete: (id: string, deleteFiles: boolean = true) =>
    api.delete<{ success: boolean; message: string }>(`/projects/${id}?delete_files=${deleteFiles}`),
};

// Domains API
export const domainsAPI = {
  get: (projectId: string) =>
    api.get<{ success: boolean; domain: Domain }>(`/domains/projects/${projectId}/domain`),
  set: (projectId: string, data: Domain) =>
    api.post<{ success: boolean; message: string; domain: Domain }>(`/domains/projects/${projectId}/domain`, data),
  upload: (file: File, projectKey?: string) => {
    const formData = new FormData();
    formData.append('file', file);
    if (projectKey) {
      formData.append('project_key', projectKey);
    }
    return api.post<{ success: boolean; geojson: GeoJSON.FeatureCollection; layer_name: string }>(
      '/domains/upload',
      formData,
      {
        headers: { 'Content-Type': 'multipart/form-data' },
      }
    );
  },
  saveLayers: (data: { selected: GeoJSON.FeatureCollection; selected_layer_keys: string[]; project_key?: string }) =>
    api.post<{ success: boolean; count: number }>('/domains/save-layers', data),
  export: (data: { geojson: GeoJSON.FeatureCollection; collection_config?: CollectionConfig; project_key?: string }) =>
    api.post<{ success: boolean; message: string; domain: Domain; executed_at?: string }>('/domains/export', data),
};

// Tweets API
export const tweetsAPI = {
  // Convenience method to get all tweets (use with caution for large collections)
  getAllTweets: (projectKey: string, collectionId?: string, tweetType: 'raw' | 'filtered' = 'filtered') =>
    api.get<{ 
      success: boolean; 
      tweets: Tweet[];
      collection_id: string | null;
      tweet_type: string;
      count: number;
    }>(`/tweets/${projectKey}`, {
      params: { 
        collection_id: collectionId,
        type: tweetType,
        all: 'true'
      }
    }),
  
  // List all collections for a project
  listCollections: (projectKey: string) =>
    api.get<{
      success: boolean;
      collections: Array<{
        id: string;
        created_at: string;
        counts: { raw: number; filtered: number };
        config_summary: string;
        // Backend tracks active via active_collection_id (below), not per-entry;
        // this is never emitted by _build_collection_entry, so it's optional.
        is_active?: boolean;
      }>;
      active_collection_id: string | null;
      count: number;
    }>(`/tweets/${projectKey}/collections`),
  
  // Activate a collection
  activateCollection: (projectKey: string, collectionId: string) =>
    api.post<{
      success: boolean;
      active_collection_id: string;
      message: string;
    }>(`/tweets/${projectKey}/collections/${collectionId}/activate`),
  
  // Async collection (background job)
  collectAsync: (config: any) =>
    api.post<{
      success: boolean;
      job_id?: string;
      message: string;
      error?: string;
      active_job_id?: string;
    }>('/tweets/collect/async', { config }),
};

// Jobs API
export interface Job {
  job_id: string;
  project_key: string;
  type: string;
  status: 'pending' | 'running' | 'completed' | 'failed' | 'cancelled';
  config: any;
  progress: {
    current: number;
    total: number;
    message: string;
  };
  result?: any;
  error?: string;
  worker_active?: boolean;
  actor_id?: string;
  actor_name?: string;
  created_at: string;
  started_at?: string;
  completed_at?: string;
}

export const jobsAPI = {
  // Get active (pending/running) jobs
  getActive: (projectKey: string, type?: string) =>
    api.get<{ success: boolean; jobs: Job[]; count: number }>(`/jobs/${projectKey}/active`, {
      params: { type }
    }),
  
  // Get job status (for polling)
  getStatus: (projectKey: string, jobId: string) =>
    api.get<{ success: boolean; job: Job }>(`/jobs/${projectKey}/${jobId}`),

  // Get in-progress filtered tweet preview for active collection jobs
  getPreview: (projectKey: string, jobId: string, limit: number = 500) =>
    api.get<{
      success: boolean;
      job_id: string;
      status: string;
      tweets: Tweet[];
      counts: {
        raw: number;
        filtered: number;
        preview: number;
        preview_limit: number;
        [key: string]: number;
      };
    }>(`/jobs/${projectKey}/${jobId}/preview`, {
      params: { limit }
    }),
  
  // Cancel a job
  cancel: (projectKey: string, jobId: string) =>
    api.post<{ success: boolean; job: Job; message: string }>(`/jobs/${projectKey}/${jobId}/cancel`),
  
};

// Streaming API (real-time WebSocket via SSE)
export interface StreamingSession {
  project_key: string;
  session_id: string;
  query: string;
  is_connected: boolean;
  is_running: boolean;
  is_finalizing?: boolean;
  actor_id?: string;
  actor_name?: string;
  tweets_received: number;
  tweets_filtered: number;
  created_at: string;
  error: string | null;
  // Set once the in-progress streaming session is finalized into a permanent
  // collection (on stop or natural termination). Null while the session is
  // still running or if persistence was unavailable at session start.
  collection_id: string | null;
  persistence_enabled: boolean;
}

export const streamingAPI = {
  start: (projectKey: string, config: any) =>
    api.post<{ success: boolean; message: string; session: StreamingSession }>(
      `/streaming/${projectKey}/start`,
      { config }
    ),

  stop: (projectKey: string) =>
    api.post<{ success: boolean; message: string; session: StreamingSession }>(
      `/streaming/${projectKey}/stop`
    ),

  status: (projectKey: string) =>
    api.get<{ success: boolean; active: boolean; session: StreamingSession | null }>(
      `/streaming/${projectKey}/status`
    ),

  /**
   * Returns the SSE EventSource URL for subscribing to live tweets.
   * The caller is responsible for creating and managing the EventSource instance.
   */
  eventsUrl: (projectKey: string): string =>
    `${API_BASE_URL}/streaming/${projectKey}/events`,

  /**
   * Fire-and-forget stop request that survives page unload / tab close.
   *
   * Uses navigator.sendBeacon so the browser queues the request for
   * delivery even when the page is being torn down. Standard fetch /
   * axios calls are cancelled in that scenario, which would leave the
   * backend session running until the watchdog reaps it. This shaves
   * the abandon-to-reap window from minutes to milliseconds.
   *
   * Returns true if the beacon was queued, false if the browser doesn't
   * support sendBeacon (very old browsers or non-browser environments).
   */
  stopBeacon: (projectKey: string): boolean => {
    if (typeof navigator === 'undefined' || !navigator.sendBeacon) {
      return false;
    }
    return navigator.sendBeacon(`${API_BASE_URL}/streaming/${projectKey}/stop`);
  },
};

// Maps API
export interface MapDisplayFilters {
  min_likes?: number;
  location_class?: string[];
  show_media_only?: boolean;
  photos_only?: boolean;
  videos_only?: boolean;
  verified_only?: boolean;
  keyword?: string;
  sort_by?: SortOption;
}

export interface MapState {
  center?: [number, number];
  zoom?: number;
  basemap?: string;
  collection_id?: string;
  tweet_type?: 'raw' | 'filtered';
  display_filters?: MapDisplayFilters;
  domain_visible?: boolean;
  tweets_visible?: boolean;
  saved_at?: string;
  tweet_count?: number;
  domain_feature_count?: number;
}

export const mapsAPI = {
  generate: (config: {
    project_key: string;
    domain_geojson?: GeoJSON.FeatureCollection;
    tweets?: Tweet[];
    layer_config?: LayerConfig;
    display_filters?: MapDisplayFilters;
    basemap?: string;
    center?: [number, number];
    zoom?: number;
    collection_id?: string;
    tweet_type?: 'raw' | 'filtered';
  }) =>
    api.post<{ 
      success: boolean; 
      map: MapData & {
        collection_id?: string;
        tweet_type?: string;
      };
    }>('/maps/generate', config),
  // Save map state (for exports)
  saveState: (config: {
    project_key: string;
    center?: [number, number];
    zoom?: number;
    basemap?: string;
    display_filters?: MapDisplayFilters;
    collection_id?: string;
    tweet_type?: 'raw' | 'filtered';
    domain_visible?: boolean;
    tweets_visible?: boolean;
  }) =>
    api.post<{ success: boolean; message: string; state: MapState }>('/maps/save-state', config),
  
  // Get saved map state
  getState: (projectKey: string) =>
    api.get<{ success: boolean; state: MapState | null; message?: string }>(`/maps/state/${encodeURIComponent(projectKey)}`),

  // User-drawn vector annotations (the whole FeatureCollection is replaced on save).
  getAnnotations: (projectKey: string) =>
    api.get<{ success: boolean; annotations: GeoJSON.FeatureCollection }>(
      `/maps/annotations/${encodeURIComponent(projectKey)}`
    ),
  saveAnnotations: (projectKey: string, annotations: GeoJSON.FeatureCollection) =>
    api.put<{ success: boolean; annotations: GeoJSON.FeatureCollection }>(
      `/maps/annotations/${encodeURIComponent(projectKey)}`,
      { annotations }
    ),
};

// Damage Assessment Toolkit (DAT) API
export const damageAPI = {
  diff: (projectKey: string, from: string, to: string) => api.get<{ success: boolean; diff: import('../types').DamageDiff }>(`/damage/${encodeURIComponent(projectKey)}/diff`, { params: { from_snapshot_id: from, to_snapshot_id: to } }),
  // Start a background sync job (poll via jobsAPI.getStatus). 409 if one runs,
  // 400 if the project has no executed domain.
  sync: (projectKey: string, body: { start?: string; end?: string; max_features?: number } = {}) =>
    api.post<{ success: boolean; job_id?: string; message?: string; error?: string; active_job_id?: string }>(
      `/damage/${encodeURIComponent(projectKey)}/sync`,
      body
    ),

  // Active snapshot (or a specific one): metadata + 3 layer FeatureCollections + attachments.
  get: (projectKey: string, snapshotId?: string) =>
    api.get<{ success: boolean; snapshot: DamageSnapshot | null }>(
      `/damage/${encodeURIComponent(projectKey)}`,
      { params: snapshotId ? { snapshot_id: snapshotId } : undefined }
    ),

  // Freshness: has new DAT arrived since the active snapshot (cached server-side).
  status: (projectKey: string, snapshotId?: string) =>
    api.get<{ success: boolean; status: DamageStatus }>(
      `/damage/${encodeURIComponent(projectKey)}/status`,
      { params: snapshotId ? { snapshot_id: snapshotId } : undefined }
    ),

  listSnapshots: (projectKey: string) =>
    api.get<{ success: boolean; snapshots: DamageSnapshotEntry[]; active_snapshot_id: string | null; count: number }>(
      `/damage/${encodeURIComponent(projectKey)}/snapshots`
    ),

  applySnapshot: (projectKey: string, snapshotId: string, fromSnapshotId?: string) =>
    api.post<{
      success: boolean;
      active_snapshot_id?: string;
      snapshot?: DamageSnapshot;
      diff?: import('../types').DamageDiff;
      error?: string;
    }>(`/damage/${encodeURIComponent(projectKey)}/apply`, {
      snapshot_id: snapshotId,
      from_snapshot_id: fromSnapshotId || undefined,
    }),
};

export const radarAPI = {
  // Candidate WSR-88D sites for the domain + event window (availability-annotated).
  sites: (projectKey: string, window?: { start?: string; end?: string }) =>
    api.get<{ success: boolean } & RadarCandidates>(
      `/radar/${encodeURIComponent(projectKey)}/sites`,
      { params: { start: window?.start || undefined, end: window?.end || undefined } }
    ),

  // Start a background render job (poll via jobsAPI.getStatus). 409 if one is
  // running, 400 for no domain / bad site, 503 at capacity.
  render: (
    projectKey: string,
    body: { site?: string; start?: string; end?: string; fields?: RadarFieldKey[]; tilt?: number; max_frames?: number; quality?: RadarQuality; force_refresh?: boolean } = {}
  ) =>
    api.post<{ success: boolean; job_id?: string; loop_id?: string; cache_hit?: boolean; reused_job?: boolean; message?: string; error?: string; active_job_id?: string }>(
      `/radar/${encodeURIComponent(projectKey)}/render`,
      body
    ),

  // Active loop manifest (or a specific one).
  get: (projectKey: string, loopId?: string) =>
    api.get<{ success: boolean; loop: RadarLoop | null }>(
      `/radar/${encodeURIComponent(projectKey)}`,
      { params: loopId ? { loop_id: loopId } : undefined }
    ),

  listLoops: (projectKey: string) =>
    api.get<{ success: boolean; loops: RadarLoopEntry[]; active_loop_id: string | null; count: number }>(
      `/radar/${encodeURIComponent(projectKey)}/loops`
    ),

  activateLoop: (projectKey: string, loopId: string) =>
    api.post<{ success: boolean; active_loop_id?: string; error?: string }>(
      `/radar/${encodeURIComponent(projectKey)}/loops/${encodeURIComponent(loopId)}/activate`
    ),

  // Absolute URL of a frame/legend PNG (relPath like "frames/000_velocity.png";
  // its slash is intentional — the backend route uses a <path:> converter).
  assetUrl: (projectKey: string, loopId: string, relPath: string) =>
    `${API_BASE_URL}/radar/${encodeURIComponent(projectKey)}/asset/${encodeURIComponent(loopId)}/${relPath}`,
};

export interface WarningArchiveWindow {
  start: string | null;
  end: string | null;
  source: 'client' | 'collection_config' | 'none';
  mode: 'point' | 'interval';
  requested_start?: string | null;
  requested_end?: string | null;
  truncated?: boolean;
  unknown_validity_count?: number;
}

export const warningsAPI = {
  get: (projectKey: string, window?: { start?: string | null; end?: string | null }) =>
    api.get<{
      success: boolean;
      warnings: GeoJSON.FeatureCollection;
      count: number;
      window: WarningArchiveWindow;
      provider: { name: string; url: string };
      message?: string | null;
    }>(
      `/warnings/${encodeURIComponent(projectKey)}`,
      { params: { start: window?.start || undefined, end: window?.end || undefined } }
    ),
};

// Export API
export const exportAPI = {
  geoserver: (data: {
    geojson: GeoJSON.FeatureCollection;
    layer_name: string;
    title?: string;
    description?: string;
    project_key?: string;
  }) =>
    api.post<{ success: boolean; layer_name: string; layer_url: string; error?: string }>('/export/geoserver', data),

  // Publish a single tweet collection to GeoServer as its own vector layer.
  // The backend derives a default layer_name from project_key + collection_id
  // when one isn't supplied. On success it records the publication on the
  // matching tweet_collections[] entry in manifest.json.
  geoserverTweets: (data: {
    project_key: string;
    collection_id: string;
    layer_name?: string;
    title?: string;
    description?: string;
  }) =>
    api.post<{
      success: boolean;
      collection_id?: string;
      layer_name?: string;
      layer_url?: string;
      manifest_updated?: boolean;
      error?: string;
    }>('/export/geoserver/tweets', data),
  
  // Download methods (trigger file downloads)
  downloadGeoJSON: async (data: { geojson: GeoJSON.FeatureCollection; filename: string }) => {
    const response = await api.post('/export/geojson', {
      geojson: data.geojson,
      filename: data.filename,
      download: true
    }, DOWNLOAD_REQUEST_CONFIG);
    downloadBlob(response.data, `${data.filename}.geojson`);
    return response;
  },
  
  downloadJSON: async (data: { data: any; filename: string }) => {
    const response = await api.post('/export/json', {
      data: data.data,
      filename: data.filename,
      download: true
    }, DOWNLOAD_REQUEST_CONFIG);
    downloadBlob(response.data, `${data.filename}.json`);
    return response;
  },
  
  downloadKML: async (data: { geojson: GeoJSON.FeatureCollection; filename: string; name?: string }) => {
    const response = await api.post('/export/kml', {
      geojson: data.geojson,
      filename: data.filename,
      name: data.name || data.filename
    }, DOWNLOAD_REQUEST_CONFIG);
    downloadBlob(response.data, `${data.filename}.kml`);
    return response;
  },
  
  downloadKMZ: async (data: { geojson: GeoJSON.FeatureCollection; filename: string; name?: string }) => {
    const response = await api.post('/export/kmz', {
      geojson: data.geojson,
      filename: data.filename,
      name: data.name || data.filename
    }, DOWNLOAD_REQUEST_CONFIG);
    downloadBlob(response.data, `${data.filename}.kmz`);
    return response;
  },
  
  // Tweet export methods
  downloadTweets: async (data: {
    tweets: Tweet[];
    location_class: string;
    format: 'geojson' | 'json';
    filename: string;
    include_media?: boolean;
  }) => {
    const response = await api.post('/export/tweets', {
      tweets: data.tweets,
      location_class: data.location_class,
      format: data.format,
      filename: data.filename,
      include_media: data.include_media ?? true,
      download: true
    }, DOWNLOAD_REQUEST_CONFIG);
    const extension = data.format === 'geojson' ? 'geojson' : 'json';
    downloadBlob(response.data, `${data.filename}.${extension}`);
    return response;
  },
  
  downloadProjectBundle: async (
    projectKey: string,
    options: { include_dat_attachment_binaries?: boolean } = {}
  ) => {
    // Encode project key for URL safety
    const encodedKey = encodeURIComponent(projectKey);
    const params = new URLSearchParams();
    if (options.include_dat_attachment_binaries) params.append('include_dat_attachment_binaries', 'true');
    const qs = params.toString();
    const response = await api.get(`/export/project/${encodedKey}/bundle${qs ? `?${qs}` : ''}`, DOWNLOAD_REQUEST_CONFIG);
    // Filename is set by the server, but we provide a fallback
    const timestamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 23);
    downloadBlob(response.data, `${projectKey}_export_${timestamp}.zip`);
    return response;
  },

  // Download the active DAT snapshot as a ZIP (geojson/csv/gpkg/attachments/
  // metadata + combined tweets+damage), exported frozen for post-analysis.
  downloadProjectDamage: async (
    projectKey: string,
    snapshotId?: string | null,
    options: { include_attachment_binaries?: boolean } = {}
  ) => {
    const encodedKey = encodeURIComponent(projectKey);
    const params = new URLSearchParams();
    if (snapshotId) params.append('snapshot_id', snapshotId);
    if (options.include_attachment_binaries) params.append('include_attachment_binaries', 'true');
    const qs = params.toString();
    const response = await api.get(`/export/project/${encodedKey}/damage${qs ? `?${qs}` : ''}`, DOWNLOAD_REQUEST_CONFIG);
    const timestamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
    downloadBlob(response.data, `${projectKey}_damage_${timestamp}.zip`);
    return response;
  },

  // Download the active or pinned rendered radar loop as a ZIP (manifest,
  // frame PNGs, legend PNGs, index, README).
  downloadProjectRadar: async (projectKey: string, loopId?: string | null) => {
    const encodedKey = encodeURIComponent(projectKey);
    const params = loopId ? `?loop_id=${encodeURIComponent(loopId)}` : '';
    const response = await api.get(`/export/project/${encodedKey}/radar${params}`, DOWNLOAD_REQUEST_CONFIG);
    const timestamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
    downloadBlob(response.data, `${projectKey}_radar_${timestamp}.zip`);
    return response;
  },

  getProjectLogSummary: (
    projectKey: string,
    options: {
      since?: string;
      until?: string;
      errors_only?: boolean;
    } = {}
  ) => {
    const encodedKey = encodeURIComponent(projectKey);
    return api.get<{ success: boolean; summary: ProjectLogSummary }>(
      `/export/project/${encodedKey}/logs/summary`,
      {
        params: {
          since: options.since,
          until: options.until,
          errors_only: options.errors_only ? 'true' : undefined,
        },
      }
    );
  },

  downloadProjectLogs: async (
    projectKey: string,
    options: {
      format?: 'zip' | 'jsonl';
      since?: string;
      until?: string;
      errors_only?: boolean;
    } = {}
  ) => {
    const encodedKey = encodeURIComponent(projectKey);
    const params = new URLSearchParams();
    params.append('format', options.format || 'zip');
    if (options.since) params.append('since', options.since);
    if (options.until) params.append('until', options.until);
    if (options.errors_only) params.append('errors_only', 'true');

    const response = await api.get(`/export/project/${encodedKey}/logs?${params.toString()}`, DOWNLOAD_REQUEST_CONFIG);

    const timestamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
    const ext = (options.format || 'zip') === 'jsonl' ? 'jsonl' : 'zip';
    downloadBlob(response.data, `${projectKey}_logs_${timestamp}.${ext}`);
    return response;
  },
};
