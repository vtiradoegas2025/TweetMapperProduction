import { api, MapState } from './api';
import { sharedHeaders, rememberProjectAccess } from './projectAccess';
import type { RadarReflectivityFloor } from '../types';

export interface Analyst { id: string; name: string; is_admin: boolean; source?: string }
export interface EditLease { token?: string; actor_id: string; actor_name?: string; expires_at: string | number; fence?: number }
export interface Presence { actor_id: string; actor_name?: string; name?: string; tab_id: string; viewing?: string; editing_layer_id?: string | null; last_seen?: string }
export interface ProjectTeamState {
  owner_id: string | null;
  owner_name?: string;
  revision: number;
  can_edit_shared: boolean;
  lease: EditLease | null;
  published_view?: PersonalView | null;
  presence?: Presence[];
}
export interface PersonalView extends MapState {
  annotation_layer_ids?: string[];
  dat_snapshot_id?: string | null;
  radar_loop_id?: string | null;
  radar_field?: string;
  radar_opacity?: number;
  radar_visible?: boolean;
  radar_fps?: number;
  radar_compare?: boolean;
  radar_compare_field?: string;
  radar_compare_split?: number;
  radar_reflectivity_floor?: RadarReflectivityFloor;
  damage_preferences?: Record<string, any>;
}
export interface AnnotationLayer {
  id: string; owner_id: string; owner_name?: string; name: string; shared: boolean; revision: number;
  features: GeoJSON.FeatureCollection; updated_at?: string; updated_by?: string;
}
export interface AnnotationHistory { id: string | number; history_id?: string; revision: number; created_at: string; actor_name?: string; actor_id?: string; feature_count?: number }
const project = (key: string) => `/team/projects/${encodeURIComponent(key)}`;
export const workspaceAPI = {
  me: () => api.get<{ success: boolean; actor: Analyst }>('/team/me'),
  rename: (name: string) => api.patch<{ success: boolean; actor: Analyst }>('/team/me', { name }),
  state: async (key: string) => {
    const response = await api.get<{ success: boolean } & ProjectTeamState>(`${project(key)}/state`);
    rememberProjectAccess(key, response.data);
    return response;
  },
  claim: (key: string, revision: number, takeover = false) => api.post(`${project(key)}/claim`, { takeover }, { headers: sharedHeaders(key, revision) }),
  lease: (key: string, revision: number, token?: string) => api.post<{ success: boolean; lease: EditLease; revision: number }>(`${project(key)}/lease`, { revision, ttl_seconds: 120, ...(token ? { lease_token: token } : {}) }, { headers: sharedHeaders(key, revision) }),
  acquireForWrite: async (key: string) => {
    const state = await workspaceAPI.state(key);
    const response = await workspaceAPI.lease(key, state.data.revision, state.data.lease?.token);
    rememberProjectAccess(key, { ...state.data, revision: response.data.revision, lease: response.data.lease });
  },
  release: (key: string) => api.delete(`${project(key)}/lease`, { headers: sharedHeaders(key) }),
  presence: (key: string, body: { tab_id: string; viewing: string; editing_layer_id?: string | null }) => api.post(`${project(key)}/presence`, body),
  layers: (key: string) => api.get<{ success: boolean; layers: AnnotationLayer[] }>(`${project(key)}/layers`),
  createLayer: (key: string, name: string) => api.post<{ success: boolean; layer: AnnotationLayer }>(`${project(key)}/layers`, { name, shared: false }),
  saveLayer: (key: string, layer: AnnotationLayer, features: GeoJSON.FeatureCollection) => api.put<{ success: boolean; layer: AnnotationLayer; revision?: number }>(`${project(key)}/layers/${encodeURIComponent(layer.id)}`, { features }, { headers: { ...(layer.shared ? sharedHeaders(key) : {}), 'If-Match': `"${layer.revision}"` } }),
  deleteLayer: (key: string, layer: AnnotationLayer) => api.delete(`${project(key)}/layers/${encodeURIComponent(layer.id)}`, { headers: { ...(layer.shared ? sharedHeaders(key) : {}), 'If-Match': `"${layer.revision}"` } }),
  history: (key: string, layerId: string) => api.get<{ success: boolean; history: AnnotationHistory[] }>(`${project(key)}/history`, { params: { resource: 'layer', resource_id: layerId } }),
  restoreLayer: (key: string, layer: AnnotationLayer, historyId: string) => api.post<{ success: boolean; layer: AnnotationLayer }>(`${project(key)}/layers/${encodeURIComponent(layer.id)}/restore`, { history_id: historyId }, { headers: { ...(layer.shared ? sharedHeaders(key) : {}), 'If-Match': `"${layer.revision}"` } }),
  notes: (key: string, resourceId: string) => api.get<{ success: boolean; notes: any[] }>(`${project(key)}/notes`, { params: { resource_id: resourceId } }),
  saveNote: (key: string, snapshot: string, layer: string, oid: string, note: Record<string, any>, revision: number) => api.put(`${project(key)}/notes/${encodeURIComponent(snapshot)}/${encodeURIComponent(layer)}/${encodeURIComponent(oid)}`, { note }, { headers: { 'If-Match': `"${revision}"` } }),
  assignments: (key: string, resourceId: string) => api.get<{ success: boolean; assignments: any[] }>(`${project(key)}/assignments`, { params: { resource_id: resourceId } }),
  assign: (key: string, snapshot: string, layer: string, oid: string, assigneeId: string | null, status: string, revision: number) => api.put(`${project(key)}/assignments/${encodeURIComponent(snapshot)}/${encodeURIComponent(layer)}/${encodeURIComponent(oid)}`, { assignee_id: assigneeId, status }, { headers: { ...sharedHeaders(key), 'If-Match': `"${revision}"` } }),
  recovery: (key: string) => api.get<{ success: boolean; collections: any[] }>(`${project(key)}/recovery`),
  recover: (key: string, jobId: string) => api.post<{ success: boolean; message: string; collection_id: string }>(`${project(key)}/recovery/${encodeURIComponent(jobId)}/finalize`, {}, { headers: sharedHeaders(key) }),
  view: (key: string) => api.get<{ success: boolean; view: PersonalView | null; revision?: number }>(`${project(key)}/view`),
  saveView: (key: string, view: PersonalView, revision?: number) => api.put<{ success: boolean; view: PersonalView; revision?: number }>(`${project(key)}/view`, { view }, { headers: revision === undefined ? {} : { 'If-Match': `"${revision}"` } }),
  publish: (key: string, view: PersonalView, revision: number) => api.post(`${project(key)}/publish`, { view, revision }, { headers: sharedHeaders(key, revision) }),
};

export interface AutomationActivity {
  enabled: boolean;
  include_outlook: boolean;
  quiet_period_seconds: number;
  sources: { watches: boolean; warnings: boolean; discussions: boolean; reports: boolean };
  report_max_age_seconds: number;
  report_radius_km: number;
  min_report_count: number;
}
export interface AutomationPolicy {
  can_edit?: boolean;
  id?: string; revision?: number; owner_id?: string; owner_name?: string; name: string; enabled: boolean;
  aoi: GeoJSON.FeatureCollection; aoi_name?: string;
  day1: { enabled: boolean; probability: number }; day2: { enabled: boolean; probability: number };
  limits: { max_results_per_run: number; max_runtime_seconds: number; max_runs_per_day: number; max_requests_per_day: number };
  collection: { media_required: boolean; min_likes: number; location_keywords: string[] };
  activity?: AutomationActivity;
}
export interface AutomationTiming { mode: string; quiet_period_seconds?: number; hard_max_runtime_seconds?: number; projected_stop?: string | null; hard_stop?: string | null; stop_reason?: string | null }
export interface AutomationPreview { state: 'qualified' | 'clear' | 'unavailable' | 'scheduled'; matches: Array<{ day: string | number; probability: number; issue?: string; valid?: string; expire?: string; feature_count: number; geojson?: GeoJSON.FeatureCollection }>; signals?: Array<{ id: string; kind: string; title: string; issued?: string; valid?: string; expire?: string; geojson?: GeoJSON.FeatureCollection }>; source_status?: Array<{ source: string; state: string; reason?: string }>; timing?: AutomationTiming; run_domain: GeoJSON.FeatureCollection; area_km2: number; reason: string; will_spend: false }
export interface AutomationRun { can_cancel?: boolean; id: string; policy_id: string; policy_name: string; project_key?: string; state: string; reason?: string; created_at: string; updated_at?: string; valid_start?: string; valid_end?: string; records?: number; requests?: number; job_id?: string; quiet_deadline?: string | null; hard_deadline?: string | null; last_activity_at?: string | null; effective_stop?: string | null; stop_reason?: string | null }
export const automationAPI = {
  policies: () => api.get<{ success: boolean; policies: AutomationPolicy[] }>('/automation/policies'),
  save: (policy: AutomationPolicy) => policy.id
    ? api.patch<{ success: boolean; policy: AutomationPolicy }>(`/automation/policies/${encodeURIComponent(policy.id)}`, policy, { headers: { 'If-Match': `"${policy.revision}"` } })
    : api.post<{ success: boolean; policy: AutomationPolicy }>('/automation/policies', { ...policy, enabled: false }),
  preview: (policy: AutomationPolicy) => api.post<{ success: boolean; preview: AutomationPreview }>('/automation/preview', policy),
  evaluate: (id: string) => api.post(`/automation/policies/${encodeURIComponent(id)}/evaluate`),
  pause: (id: string, revision?: number) => api.post(`/automation/policies/${encodeURIComponent(id)}/pause`, {}, { headers: revision === undefined ? {} : { 'If-Match': `"${revision}"` } }),
  status: () => api.get<{ success: boolean; status: Record<string, any> }>('/automation/status'),
  runs: () => api.get<{ success: boolean; runs: AutomationRun[] }>('/automation/runs'),
  cancel: (id: string) => api.post(`/automation/runs/${encodeURIComponent(id)}/cancel`),
  retry: (id: string) => api.post(`/automation/runs/${encodeURIComponent(id)}/retry`),
};
export const operationsAPI = { status: () => api.get<{ success: boolean; status: Record<string, any> }>('/operations/status') };
