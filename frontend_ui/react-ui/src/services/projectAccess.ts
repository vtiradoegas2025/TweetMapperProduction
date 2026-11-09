/** Shared edit metadata stays in memory; lease tokens are never persisted. */
export interface SharedAccess { revision: number; lease?: { token?: string; actor_id?: string; expires_at?: string | number } | null }
const access = new Map<string, SharedAccess>();
export function rememberProjectAccess(key: string, value: SharedAccess) { access.set(key, value); }
export function projectAccess(key: string) { return access.get(key); }
export function forgetProjectAccess(key: string) { access.delete(key); }
export function sharedHeaders(key: string, revision?: number): Record<string, string> {
  const current = access.get(key);
  const headers: Record<string, string> = {};
  const version = revision ?? current?.revision;
  if (version !== undefined) headers['If-Match'] = `"${version}"`;
  if (current?.lease?.token) headers['X-Project-Lease'] = current.lease.token;
  return headers;
}
export function acceptProjectRevision(key: string, revision: unknown) {
  const numeric = typeof revision === 'string' ? Number(revision.replace(/"/g, '')) : revision;
  if (typeof numeric !== 'number' || !Number.isFinite(numeric)) return;
  const previous = access.get(key);
  if (!previous || numeric >= previous.revision) access.set(key, { ...previous, revision: numeric });
  if (typeof window !== 'undefined') window.dispatchEvent(new CustomEvent('tweetmapper:project-revision', { detail: { key, revision: numeric } }));
}
export function requestProjectKey(config: any): string | null {
  const method = String(config.method || 'get').toLowerCase();
  if (['get', 'head', 'options'].includes(method)) return null;
  const url = String(config.url || '').split('?')[0];
  if (url.startsWith('/team/') || url === '/maps/generate') return null;
  const match = url.match(/^\/(?:projects|streaming|radar|damage|jobs)\/([^/]+)/)
    || url.match(/^\/domains\/projects\/([^/]+)\/domain$/)
    || url.match(/^\/maps\/annotations\/([^/]+)$/);
  if (match) return decodeURIComponent(match[1]);
  const body = config.data;
  if (typeof FormData !== 'undefined' && body instanceof FormData) return String(body.get('project_key') || '') || null;
  return body?.project_key || body?.config?.project_key || null;
}
