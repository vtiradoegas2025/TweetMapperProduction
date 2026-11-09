/**
 * TypeScript type definitions for TweetMapper
 */

interface DomainFile {
  name: string;
  size: number;
  size_formatted: string;
  modified_at: string;
  extension: string;
}

interface GeoserverPublication {
  published: boolean;
  layer_name: string;
  layer_url: string;
  published_at: string;
}

export interface TweetCollectionEntry {
  id: string;
  created_at: string;
  // Counts written by tweet_storage.save_collection. raw/filtered are
  // always present; the dropped_* fields are populated when the upstream
  // call passed in apply_collection_filters' rich filter_counts. Older
  // collections from before that wiring won't have them, so they're all
  // optional and the UI must default-to-zero before displaying.
  counts: {
    raw?: number;
    filtered?: number;
    fetched?: number;
    after_filters?: number;
    dropped_blocked_users?: number;
    dropped_non_relevant?: number;
    dropped_likes?: number;
    dropped_unverified?: number;
    dropped_without_media?: number;
    dropped_out_of_bounds?: number;
    dropped_invalid_coordinates?: number;
    dropped_duplicates?: number;
    unique_written?: number;
    [key: string]: number | undefined;
  };
  config_summary: string;
  // New structured fields written by tweet_storage._build_collection_entry.
  // These are present on collections saved after the streaming/manifest
  // refactor; older entries may have any of these missing — defensively
  // default in the UI when reading.
  source?: 'streaming' | 'archive' | 'polling_realtime';
  mode?: 'realtime' | 'archive';
  query_used?: string | null;
  time_range?: { start: string | null; end: string | null } | null;
  geoserver?: GeoserverPublication | null;
  is_active?: boolean;
}

interface ExportRecord {
  type: 'tweets' | 'domain';
  collection_id: string | null;
  layer_name: string;
  layer_url: string;
  published_at: string;
}

export interface Project {
  owner_id?: string | null;
  owner_name?: string;
  can_edit_shared?: boolean;
  id: string;
  name: string;
  date: string;
  status: string;
  key: string;
  description?: string;
  manifest?: any;
  map_state?: any;
  domain?: any;
  domain_selection?: any;
  // New metadata fields
  domain_count?: number;
  has_domain?: boolean;
  geoserver_exported?: boolean;
  // Number of tweet collections that have been published to GeoServer.
  // Independent of geoserver_exported because the latter is also true
  // when only the domain map (not any tweets) has been published.
  published_collection_count?: number;
  created_at?: string;
  updated_at?: string;
  storage?: 'local' | 'cloud';
  domain_files?: DomainFile[];
  // Tweet collection fields
  tweet_collections?: TweetCollectionEntry[];
  tweet_collection_count?: number;
  active_collection_id?: string | null;
  exports?: ExportRecord[];
}

export interface Domain {
  geojson: GeoJSON.FeatureCollection;
  selected_layer_keys: string[];
  collection_config?: CollectionConfig;
  // Full GeoJSON with ALL layers (not just selected)
  full_geojson?: GeoJSON.FeatureCollection;
  // Original filename that was uploaded
  loaded_filename?: string;
  // Timestamp when domain was executed (locks the domain)
  executed_at?: string;
}

export interface CollectionConfig {
  start_time?: string;
  end_time?: string;
  mode?: 'realtime' | 'archive';
  archive_window_days?: number;
}

export interface TweetMedia {
  type: 'photo' | 'video' | 'animated_gif';
  url?: string;
  preview_image_url?: string;
  width?: number;
  height?: number;
  duration_ms?: number;  // For video
  alt_text?: string;
}

export interface Tweet {
  id: string;
  text: string;
  geo?: {
    coordinates?: {
      coordinates?: [number, number];
    };
  };
  public_metrics?: {
    like_count?: number;
    retweet_count?: number;
    reply_count?: number;
    quote_count?: number;
  };
  location_class?: 'exact' | 'approximate' | 'unknown';
  author?: {
    username?: string;
    name?: string;
    profile_image_url?: string;
    verified?: boolean;
  };
  created_at?: string;
  media?: TweetMedia[];
}

export type SortOption = 'none' | 'likes_desc' | 'likes_asc' | 'date_desc' | 'date_asc';

export interface TweetFilters {
  locationClasses: {
    exact: boolean;
    approximate: boolean;
    unknown: boolean;
  };
  mediaOnly: boolean;
  photosOnly: boolean;
  videosOnly: boolean;
  minLikes: number;
  verifiedOnly: boolean;
  keyword: string;
  sortBy: SortOption;
}

export interface MapData {
  id: string;
  project_key: string;
  geojson: GeoJSON.FeatureCollection;
  center: [number, number];
  zoom: number;
  basemap: string;
  tweet_count: number;
  domain_feature_count: number;
  created_at?: string;
}

export interface LayerConfig {
  min_likes?: number;
  tweet_layers?: {
    [key: string]: boolean;
  };
}

export interface ProjectLogSummary {
  project_key: string;
  generated_at: string;
  window: {
    from: string | null;
    to: string | null;
  };
  counts: {
    total: number;
    actions: number;
    errors: number;
  };
  by_operation: Record<string, number>;
  by_status: Record<string, number>;
  retention: {
    max_days: number;
    max_total_bytes: number;
  };
}

export interface TweetStats {
  total: number;
  exact: number;
  approximate: number;
  unknown: number;
  mappable: number;
  withMedia: number;
  withPhotos: number;
  withVideos: number;
}

// --- Damage Assessment Toolkit (DAT) ---

export type DamageLayerName = 'points' | 'lines' | 'polygons';

interface DamageWindow {
  field?: string;
  start?: string | null;
  end?: string | null;
}

interface DamageSnapshotMeta {
  snapshot_id: string;
  created_at?: string;
  counts?: Partial<Record<DamageLayerName, number>>;
  total?: number;
  truncated?: Partial<Record<DamageLayerName, boolean>>;
  window?: DamageWindow;
  ef_distribution?: Record<string, number>;
  attachment_count?: number;
  bbox?: number[];
  domain_bounds?: { west: number; east: number; south: number; north: number };
  [key: string]: any;
}

export interface DamageAttachmentInfo {
  id: number | string;
  name?: string;
  content_type?: string;
  size?: number;
  url: string;
}

export interface DamageSnapshot {
  snapshot_id: string;
  metadata: DamageSnapshotMeta;
  layers: Record<DamageLayerName, GeoJSON.FeatureCollection>;
  // Keyed by point objectid (as a string).
  attachments: Record<string, DamageAttachmentInfo[]>;
  sync_state?: Record<string, any>;
}

interface DamageLayerDiff {
  added: number[];
  updated: number[];
  removed: number[];
}

export interface DamageDiff {
  complete?: boolean;
  comparison_warnings?: string[];
  from_snapshot_id?: string | null;
  to_snapshot_id: string;
  attachment_updated?: number[];
  details?: Record<string, Record<string, { changed_fields: string[]; geometry_changed: boolean; properties?: Record<string, { before: any; after: any }> }>>;
  details_truncated?: boolean;
  attachment_changes?: Record<string, { added: string[]; updated: string[]; removed: string[] }>;
  layers: Record<DamageLayerName, DamageLayerDiff>;
  counts: Record<DamageLayerName, { added: number; updated: number; removed: number }>;
}

export interface DamageSnapshotEntry {
  snapshot_id: string;
  created_at?: string;
  counts?: Partial<Record<DamageLayerName, number>>;
  total?: number;
  window?: DamageWindow;
}

export interface DamageStatus {
  checking?: boolean;
  updated_counts?: Partial<Record<DamageLayerName, number>>;
  total_updated?: number;
  attachment_changed_counts?: Record<string, number>;
  total_attachment_changed?: number;
  checked_content_at?: string | number | null;
  content_check_complete?: boolean;
  has_snapshot: boolean;
  has_new: boolean;
  active_snapshot_id?: string | null;
  last_synced_at?: string;
  new_counts?: Partial<Record<DamageLayerName, number>>;
  removed_counts?: Partial<Record<DamageLayerName, number>>;
  total_new?: number;
  total_removed?: number;
  comparison_snapshot_id?: string | null;
  available?: boolean;
  check_errors?: Partial<Record<DamageLayerName, string>>;
}

export interface DamageVisibility {
  points: boolean;
  lines: boolean;
  polygons: boolean;
}

export interface DamageFilters {
  wfo: string;
  damageType: string;
  qcOnly: boolean;
  hasPhoto: boolean;
}

// --- Post-event radar viewer (NEXRAD Level II loops) ---

export type RadarQuality = 'preview' | 'analysis' | 'maximum';
export type RadarReflectivityFloor = 0 | 10 | 15 | 20;
export interface RadarWeakEchoFilter { supported: boolean; options: number[]; unsupported_reason?: string }
export interface RadarReflectivityDisplay extends RadarWeakEchoFilter {
  loopId: string; frameIndex: number; floor: RadarReflectivityFloor;
}
export interface RadarProcessing {
  mode: 'raw' | 'dealiased' | 'raw_fallback'; requested_tilt: number; actual_tilt: number; tilt_fallback: boolean;
  nyquist_mps?: number | null; fallback_reason?: string | null; sweep_start_time?: string | null; sweep_end_time?: string | null;
  native_gate_spacing_m?: number | null; native_ray_spacing_degrees?: number | null;
  render_meters_per_pixel?: { x: number; y: number } | null;
  projected_meters_per_pixel?: { x: number; y: number } | null;
  render_width_px?: number; render_height_px?: number;
  native_value_min?: number | null; native_value_max?: number | null;
  rendered_value_min?: number | null; rendered_value_max?: number | null;
  out_of_scale_gate_count?: number; valid_gate_count?: number;
  value_statistics_scope?: 'entire_selected_sweep';
}

export interface RadarFrameLimit { requested: number; effective: number; quality_cap?: number | null }
export interface RadarRendering {
  extent_basis?: 'padded_domain' | 'padded_domain_intersection_full_station_coverage';
  station_center?: { latitude: number; longitude: number };
  native_max_range_m?: number; coverage_radius_m?: number; coverage_safety_margin_m?: number;
  station_coverage_bbox?: number[]; padded_domain_bbox?: number[]; render_bbox?: number[];
  extent_cropped?: boolean; native_range_source?: 'radar.range' | 'conservative_wsr88d_fallback';
  gate_rendering?: 'native_polar_gate_edges'; spatial_interpolation?: 'none'; color_bins?: number;
}

export type RadarFieldKey = 'reflectivity' | 'velocity' | 'cc' | 'zdr';

export interface RadarSite {
  icao: string;
  lat: number;
  lon: number;
  elev: number;
  dist_km: number;
  in_range: boolean;
  warn: boolean;
  available_volumes?: number;
  has_data?: boolean;
}

export interface RadarWindow {
  start: string | null;
  end: string | null;
  source: 'client' | 'collection_config' | 'none';
  requested_start?: string | null;
  requested_end?: string | null;
  truncated?: boolean;
  expanded?: boolean;
}

export interface RadarCandidates {
  candidates: RadarSite[];
  default_site: string | null;
  window: RadarWindow;
}

interface RadarFieldMeta {
  color_levels?: number[];
  label: string;
  units: string;
  vmin: number;
  vmax: number;
  legend: string; // relative asset path, e.g. "legends/velocity.png"
}

interface RadarFrame {
  processing_by_field?: Partial<Record<RadarFieldKey, RadarProcessing>>;
  index: number;
  time_utc: string;
  pngs: Partial<Record<RadarFieldKey, string>>; // field -> relative asset path
}

export interface RadarLoop {
  display_tiles?: RadarDisplayTiles;
  quality?: RadarQuality;
  render_px?: number;
  created_by?: string;
  loop_id: string;
  created_at: string;
  project_key: string;
  site: string;
  site_info?: RadarSite | null;
  tilt: number;
  bbox: number[];
  domain_bbox?: number[];
  render_bbox?: number[];
  rendering?: RadarRendering;
  bounds: [[number, number], [number, number]]; // [[S,W],[N,E]]
  pad_frac: number;
  window: RadarWindow;
  fields: RadarFieldKey[];
  field_meta: Partial<Record<RadarFieldKey, RadarFieldMeta>>;
  frames: RadarFrame[];
  frame_count: number;
  frames_available?: number;
  frames_attempted?: number;
  frames_failed?: number;
  frame_limit?: RadarFrameLimit;
  incomplete?: boolean;
  truncated: boolean;
  source: { bucket: string; product: string; keys: string[] };
}

export interface RadarDisplayTiles {
  version: string;
  scheme: 'leaflet-mercator';
  tile_size: number;
  min_zoom: number;
  bounds: [[number, number], [number, number]];
  prepare_url_template: string;
  url_template: string;
  resampling?: 'nearest';
  weak_echo_filter?: RadarWeakEchoFilter;
}

export interface RadarLoopEntry {
  quality?: RadarQuality;
  render_px?: number;
  created_by?: string;
  loop_id: string;
  created_at: string;
  site: string;
  frame_count: number;
  frames_available?: number;
  frames_attempted?: number;
  frames_failed?: number;
  frame_limit?: RadarFrameLimit;
  incomplete?: boolean;
  fields: RadarFieldKey[];
  window?: RadarWindow;
}
