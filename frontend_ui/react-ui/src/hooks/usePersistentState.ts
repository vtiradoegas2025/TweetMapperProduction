import { browserStorage } from '../utils/browserStorage';
import { useState, useEffect, Dispatch, SetStateAction } from 'react';

/**
 * A useState that persists to localStorage under `key`, so UI toggle state
 * (collapsed panels, expanded lists, etc.) survives route/tab changes and
 * page reloads instead of resetting on remount.
 *
 * Falls back to `initial` when nothing is stored or on any storage/parse error
 * (private mode, quota, corrupt value). JSON-serialized, so it works for
 * booleans, numbers, strings, and small objects.
 */
export function usePersistentState<T>(
  key: string,
  initial: T
): [T, Dispatch<SetStateAction<T>>] {
  const [value, setValue] = useState<T>(() => {
    try {
      const raw = browserStorage.getItem(key);
      return raw !== null ? (JSON.parse(raw) as T) : initial;
    } catch {
      return initial;
    }
  });

  useEffect(() => {
    try {
      browserStorage.setItem(key, JSON.stringify(value));
    } catch {
      /* ignore storage errors (private mode / quota) */
    }
  }, [key, value]);

  return [value, setValue];
}
