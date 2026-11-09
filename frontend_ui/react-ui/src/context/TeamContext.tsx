import React, { createContext, ReactNode, useCallback, useContext, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useLocation } from 'react-router-dom';
import { Analyst, ProjectTeamState, workspaceAPI } from '../services/workspace';
import { forgetProjectAccess, rememberProjectAccess } from '../services/projectAccess';
import { browserStorage, setStorageScope } from '../utils/browserStorage';
import { apiErrorMessage } from '../utils/apiError';

interface IdentityState { actor: Analyst | null; loading: boolean; error: string | null; refresh: () => Promise<void>; rename: (name: string) => Promise<void> }
const IdentityContext = createContext<IdentityState | null>(null);
export function useIdentity(): IdentityState {
  const value = useContext(IdentityContext);
  return value || { actor: null, loading: false, error: null, refresh: async () => {}, rename: async () => {} };
}
export function IdentityProvider({ children }: { children: ReactNode }) {
  const [actor, setActor] = useState<Analyst | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const response = await workspaceAPI.me();
      if (!response.data.success || !response.data.actor) throw new Error('Your analyst identity could not be loaded.');
      setStorageScope(response.data.actor.id);
      setActor(response.data.actor);
      setError(null);
    } catch (failure) { setError(await apiErrorMessage(failure, 'Could not load your analyst profile.')); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { refresh(); }, [refresh]);
  const rename = useCallback(async (name: string) => {
    const response = await workspaceAPI.rename(name);
    setActor(response.data.actor);
  }, []);
  if (!actor) return <main className="workspace-page"><h1>TweetMapper</h1><p role="status">{loading ? 'Loading your workspace…' : error}</p>{!loading && <button onClick={refresh}>Retry</button>}</main>;
  return <IdentityContext.Provider value={{ actor, loading, error, refresh, rename }}>{children}</IdentityContext.Provider>;
}

interface CollaborationState {
  projectKey: string;
  state: ProjectTeamState | null;
  loading: boolean;
  error: string | null;
  isOwner: boolean;
  hasLease: boolean;
  refresh: () => Promise<void>;
  acquire: () => Promise<void>;
  release: () => Promise<void>;
  claim: () => Promise<void>;
  setEditingLayer: (id: string | null) => void;
}
const ProjectContext = createContext<CollaborationState | null>(null);
export function useProjectTeam() { return useContext(ProjectContext); }
function tabId() {
  try {
    const key = 'tweetmapper:tab';
    const current = sessionStorage.getItem(key);
    if (current) return current;
    const generated = typeof crypto.randomUUID === 'function' ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`;
    sessionStorage.setItem(key, generated);
    return generated;
  } catch { return `tab-${Date.now()}-${Math.random()}`; }
}
export function leaseDate(value: string | number) { return new Date(typeof value === 'number' ? value * 1000 : value); }
export function ProjectCollaborationProvider({ projectKey, children }: { projectKey: string; children: ReactNode }) {
  const { actor } = useIdentity();
  const location = useLocation();
  const [state, setState] = useState<ProjectTeamState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const stateRef = useRef(state);
  stateRef.current = state;
  const mounted = useRef(true);
  const tab = useRef(tabId());
  const editing = useRef<string | null>(null);
  const refresh = useCallback(async () => {
    try {
      const response = await workspaceAPI.state(projectKey);
      if (!mounted.current) return;
      setState(response.data);
      setError(null);
    } catch (failure) {
      if (mounted.current) setError(await apiErrorMessage(failure, 'Project collaboration status is unavailable. Shared edits are paused.'));
    } finally { if (mounted.current) setLoading(false); }
  }, [projectKey]);
  useEffect(() => {
    mounted.current = true;
    refresh();
    const timer = window.setInterval(() => { if (document.visibilityState === 'visible') refresh(); }, 15000);
    const onRevision = (event: Event) => {
      const detail = (event as CustomEvent).detail;
      if (detail?.key === projectKey && stateRef.current) {
        setState((previous) => previous ? { ...previous, revision: Math.max(previous.revision, detail.revision) } : previous);
      }
    };
    window.addEventListener('tweetmapper:project-revision', onRevision);
    return () => { mounted.current = false; clearInterval(timer); forgetProjectAccess(projectKey); window.removeEventListener('tweetmapper:project-revision', onRevision); };
  }, [projectKey, refresh]);
  const hasLease = !!state?.lease?.token && state.lease.actor_id === actor?.id && leaseDate(state.lease.expires_at).getTime() > Date.now();
  useEffect(() => {
    if (!hasLease) return;
    const timer = window.setInterval(async () => {
      const current = stateRef.current;
      if (!current?.lease?.token) return;
      try {
        const response = await workspaceAPI.lease(projectKey, current.revision, current.lease.token);
        if (mounted.current) {
          const next = { ...current, lease: response.data.lease, revision: response.data.revision };
          rememberProjectAccess(projectKey, next); setState(next);
        }
      } catch (failure) {
        if (mounted.current) { setError('Your shared editing session expired or changed. Your personal work is safe; reacquire editing before shared changes.'); await refresh(); }
      }
    }, 30000);
    return () => clearInterval(timer);
  }, [projectKey, hasLease, refresh]);
  useEffect(() => {
    if (!actor) return;
    const ping = () => workspaceAPI.presence(projectKey, { tab_id: tab.current, viewing: location.pathname.split('/').pop() || 'project', editing_layer_id: editing.current }).catch(() => {});
    ping(); const timer = window.setInterval(ping, 20000);
    return () => clearInterval(timer);
  }, [actor, projectKey, location.pathname]);
  const action = async (call: () => Promise<unknown>) => {
    try { setError(null); await call(); await refresh(); }
    catch (failure) { const message = await apiErrorMessage(failure, 'Shared settings could not be changed. Reload their latest state and retry.'); await refresh(); setError(message); }
  };
  const acquire = () => action(async () => {
    const latest = await workspaceAPI.state(projectKey);
    const response = await workspaceAPI.lease(projectKey, latest.data.revision, latest.data.lease?.token);
    rememberProjectAccess(projectKey, { ...latest.data, lease: response.data.lease, revision: response.data.revision });
  });
  const release = () => action(() => workspaceAPI.release(projectKey));
  const claim = () => action(async () => { const latest = await workspaceAPI.state(projectKey); await workspaceAPI.claim(projectKey, latest.data.revision); });
  const setEditingLayer = useCallback((id: string | null) => { editing.current = id; }, []);
  const isOwner = !!actor && (!!actor.is_admin || state?.owner_id === actor.id);
  return <ProjectContext.Provider value={{ projectKey, state, loading, error, isOwner, hasLease, refresh, acquire, release, claim, setEditingLayer }}>{children}</ProjectContext.Provider>;
}

export function SharedEditingStatus({ restoreTarget = null }: { restoreTarget?: HTMLElement | null }) {
  const team = useProjectTeam();
  const { actor } = useIdentity();
  const [collapsed, setCollapsed] = useState(() => browserStorage.getItem('workspaceStatusCollapsed') === 'true');
  useEffect(() => { setCollapsed(browserStorage.getItem('workspaceStatusCollapsed') === 'true'); }, [actor?.id]);
  if (!team) return null;
  const { state, loading, error, isOwner, hasLease } = team;
  const holder = state?.lease?.actor_name || state?.presence?.find((person) => person.actor_id === state.lease?.actor_id)?.name || 'another analyst';
  const toggleCollapsed = () => {
    const next = !collapsed;
    setCollapsed(next);
    browserStorage.setItem('workspaceStatusCollapsed', String(next));
  };
  const toggle = <button type="button" className="team-strip-toggle" onClick={toggleCollapsed} aria-expanded={!collapsed} aria-controls="workspace-status-details"><span aria-hidden="true">{collapsed ? '▸' : '▾'}</span>{collapsed ? 'Show workspace status' : 'Hide workspace status'}</button>;
  return <>
    {collapsed && (restoreTarget ? createPortal(toggle, restoreTarget) : toggle)}
    <div className="team-strip" id="workspace-status-details" hidden={collapsed}>
    <div className="team-strip-description"><strong>Your personal workspace</strong><span>{loading ? 'Checking shared settings…' : hasLease ? 'You are editing shared project settings.' : state?.lease ? `Shared settings are being edited by ${holder}.` : 'Browsing and personal annotations do not change anyone else’s view.'}</span></div>
    <div className="team-strip-actions">
      {state && !state.owner_id && <button onClick={team.claim}>Claim unassigned project</button>}
      {isOwner && !hasLease && <button onClick={team.acquire} disabled={loading || (!!state?.lease && state.lease.actor_id !== actor?.id)}>Edit shared settings</button>}
      {hasLease && <button onClick={team.release}>Finish shared edits</button>}
      {state?.presence && <span className="team-presence">{new Set(state.presence.map((person) => person.actor_id)).size || 1} present</span>}
      {!collapsed && toggle}
    </div>
    </div>
    {error && <p className="workspace-error team-status-error" role="alert">{error}</p>}
  </>;
}
