let actorScope = '';
export function setStorageScope(actorId: string) { actorScope = actorId ? `analyst:${actorId}:` : ''; }
export function scopedStorageKey(key: string) { return `${actorScope}${key}`; }

// Browser storage is an optional cache. Private browsing, quota exhaustion,
// and disabled storage must never interrupt an in-memory project workflow.
export const browserStorage = {
  getItem(key: string): string | null {
    try { return localStorage.getItem(scopedStorageKey(key)); } catch { return null; }
  },
  setItem(key: string, value: string): void {
    try {
      localStorage.setItem(scopedStorageKey(key), value);
    } catch {
      // Do not restore an older cached value after a failed update.
      browserStorage.removeItem(key);
    }
  },
  removeItem(key: string): void {
    try { localStorage.removeItem(scopedStorageKey(key)); } catch { /* optional cache */ }
  },
};
