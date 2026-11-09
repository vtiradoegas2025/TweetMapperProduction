import { canonicalJSON } from './canonicalJSON';
export interface AnnotationDraft {
  key: string; actorId: string; projectKey: string; layerId: string; tabId: string;
  baseRevision: number; features: GeoJSON.FeatureCollection; updatedAt: number;
}
const DB = 'tweetmapper-drafts';
const STORE = 'annotations';
async function database(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    if (typeof indexedDB === 'undefined') { reject(new Error('Local draft storage unavailable')); return; }
    const request = indexedDB.open(DB, 1);
    request.onupgradeneeded = () => { if (!request.result.objectStoreNames.contains(STORE)) request.result.createObjectStore(STORE, { keyPath: 'key' }); };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}
function fallbackKey(key: string) { return `tweetmapper:annotation-draft:${key}`; }
export async function storeAnnotationDraft(draft: AnnotationDraft): Promise<void> {
  try {
    const db = await database();
    await new Promise<void>((resolve, reject) => { const transaction = db.transaction(STORE, 'readwrite'); const store = transaction.objectStore(STORE); const existing = store.get(draft.key); existing.onsuccess = () => { if (!existing.result || existing.result.updatedAt <= draft.updatedAt) store.put(draft); }; transaction.oncomplete = () => resolve(); transaction.onerror = () => reject(transaction.error); });
    db.close();
  } catch {
    const previous = localStorage.getItem(fallbackKey(draft.key));
    if (!previous || JSON.parse(previous).updatedAt <= draft.updatedAt) localStorage.setItem(fallbackKey(draft.key), JSON.stringify(draft));
  }
}
export async function annotationDrafts(actorId: string, projectKey: string, layerId: string): Promise<AnnotationDraft[]> {
  const records: AnnotationDraft[] = [];
  try {
    const db = await database();
    const all = await new Promise<AnnotationDraft[]>((resolve, reject) => { const request = db.transaction(STORE).objectStore(STORE).getAll(); request.onsuccess = () => resolve(request.result); request.onerror = () => reject(request.error); });
    records.push(...all); db.close();
  } catch { /* localStorage fallback below */ }
  try { for (let index = 0; index < localStorage.length; index++) { const key = localStorage.key(index)!; if (key.startsWith('tweetmapper:annotation-draft:')) { try { records.push(JSON.parse(localStorage.getItem(key)!)); } catch { /* skip corrupt cache */ } } } } catch { /* draft download remains available */ }
  return records.filter((draft) => draft.actorId === actorId && draft.projectKey === projectKey && draft.layerId === layerId).sort((a, b) => b.updatedAt - a.updatedAt);
}
export async function removeAnnotationDraft(key: string) {
  try { const db = await database(); await new Promise<void>((resolve, reject) => { const transaction = db.transaction(STORE, 'readwrite'); transaction.objectStore(STORE).delete(key); transaction.oncomplete = () => resolve(); transaction.onerror = () => reject(transaction.error); }); db.close(); } catch { /* optional cache */ }
  try { localStorage.removeItem(fallbackKey(key)); } catch { /* optional cache */ }
}
export function annotationTabId() {
  try { const key = 'tweetmapper:tab'; let value = sessionStorage.getItem(key); if (!value) { value = typeof crypto.randomUUID === 'function' ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`; sessionStorage.setItem(key, value); } return value; } catch { return `${Date.now()}-${Math.random()}`; }
}

export async function removeMatchingAnnotationDraft(key: string, features: GeoJSON.FeatureCollection) {
  const serialized = canonicalJSON(features);
  try {
    const db = await database();
    await new Promise<void>((resolve, reject) => {
      const transaction = db.transaction(STORE, 'readwrite'); const store = transaction.objectStore(STORE); const read = store.get(key);
      read.onsuccess = () => { if (read.result && canonicalJSON(read.result.features) === serialized) store.delete(key); };
      transaction.oncomplete = () => resolve(); transaction.onerror = () => reject(transaction.error);
    }); db.close();
  } catch { /* fallback below */ }
  try { const stored = localStorage.getItem(fallbackKey(key)); if (stored && canonicalJSON(JSON.parse(stored).features) === serialized) localStorage.removeItem(fallbackKey(key)); } catch { /* optional cache */ }
}
