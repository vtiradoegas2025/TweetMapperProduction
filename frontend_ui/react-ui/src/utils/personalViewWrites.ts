import type { PersonalView } from '../services/workspace';
import { scopedStorageKey } from './browserStorage';

export interface PersonalViewWrite {
  id: string;
  documentId: string;
  baseRevision: number;
  view: PersonalView;
  createdAt: number;
}

export const PERSONAL_VIEW_WRITE_LIMIT = 8;
const MAX_AGE_MS = 5 * 60 * 1000;
let sequence = 0;

export function personalViewDocumentId(): string {
  return `${Date.now()}-${++sequence}-${Math.random()}`;
}

export function personalViewWriteKey(projectKey: string): string {
  return scopedStorageKey(`personal-view:inflight:${projectKey}`);
}

function read(key: string): PersonalViewWrite[] {
  try {
    const records = JSON.parse(sessionStorage.getItem(key) || '[]');
    const now = Date.now();
    return Array.isArray(records) ? records.filter((record) => record && typeof record.id === 'string'
      && typeof record.documentId === 'string' && Number.isInteger(record.baseRevision) && record.baseRevision >= 0
      && typeof record.createdAt === 'number' && record.createdAt <= now + 5000 && now - record.createdAt <= MAX_AGE_MS
      && record.view && typeof record.view === 'object' && !Array.isArray(record.view)).slice(-PERSONAL_VIEW_WRITE_LIMIT) : [];
  } catch { return []; }
}

function write(key: string, records: PersonalViewWrite[]): void {
  try {
    if (records.length) sessionStorage.setItem(key, JSON.stringify(records));
    else sessionStorage.removeItem(key);
  } catch {
    // Missing recovery evidence must fail closed to the normal conflict flow.
    try { sessionStorage.removeItem(key); } catch { /* optional browser cache */ }
  }
}

export function recordPersonalViewWrite(key: string, documentId: string, baseRevision: number, view: PersonalView): PersonalViewWrite {
  const record = { id: `${documentId}:${++sequence}`, documentId, baseRevision,
    view: JSON.parse(JSON.stringify(view)) as PersonalView, createdAt: Date.now() };
  write(key, [...read(key), record].slice(-PERSONAL_VIEW_WRITE_LIMIT));
  return record;
}

export function forgetPersonalViewWrites(key: string, ids: string[]): void {
  const acknowledged = new Set(ids);
  write(key, read(key).filter((record) => !acknowledged.has(record.id)));
}

function canonical(value: any): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`;
  if (value && typeof value === 'object') return `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${canonical(value[key])}`).join(',')}}`;
  return String(JSON.stringify(value));
}

export function samePersonalView(left: PersonalView | undefined, right: PersonalView | undefined): boolean {
  return !!left && !!right && typeof left === 'object' && typeof right === 'object'
    && !Array.isArray(left) && !Array.isArray(right) && canonical(left) === canonical(right);
}

export function personalViewContainsPatch(view: PersonalView, patch: PersonalView): boolean {
  return Object.keys(patch).every((key) => canonical((view as Record<string, any>)[key]) === canonical((patch as Record<string, any>)[key]));
}

export function knownInterruptedViewWrite(key: string, documentId: string, view: PersonalView, revision: number): PersonalViewWrite | undefined {
  if (!Number.isInteger(revision) || revision < 1 || !view || typeof view !== 'object' || Array.isArray(view)) return undefined;
  return read(key).reverse().find((record) => record.documentId !== documentId
    && record.baseRevision + 1 === revision && samePersonalView(record.view, view));
}
