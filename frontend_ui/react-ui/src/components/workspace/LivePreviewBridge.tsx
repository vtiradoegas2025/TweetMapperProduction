import { useEffect } from 'react';
import { useLocation } from 'react-router-dom';
import { useApp } from '../../context/AppContext';
import { jobsAPI, streamingAPI, tweetsAPI } from '../../services/api';

/** Keep an explicitly followed preview alive while its analyst visits the map. */
export function LivePreviewBridge() {
  const { state, dispatch, savePersonalView } = useApp();
  const location = useLocation();
  const projectKey = state.currentProject?.key;
  const preview = state.livePreview;
  useEffect(() => {
    if (!projectKey || !preview || location.pathname.endsWith('/tweets')) return;
    let disposed = false;
    let eventSource: EventSource | null = null;
    let timer: number | null = null;
    let pollInFlight = false;
    let finishing = false;
    const finish = async (collectionId?: string | null) => {
      if (disposed || finishing) return;
      finishing = true;
      eventSource?.close();
      if (timer) clearInterval(timer);
      const selected = collectionId || state.activeCollectionId;
      if (!selected) { dispatch({ type: 'SET_TWEETS', payload: [] }); dispatch({ type: 'SET_LIVE_PREVIEW', payload: null }); return; }
      try {
        const response = await tweetsAPI.getAllTweets(projectKey, selected, 'filtered');
        if (disposed || !response.data.success) return;
        dispatch({ type: 'SET_ACTIVE_COLLECTION', payload: selected });
        dispatch({ type: 'SET_TWEETS', payload: response.data.tweets || [] });
        if (collectionId) await savePersonalView({ collection_id: selected });
      } catch {
        if (!disposed) dispatch({ type: 'SET_ERROR', payload: { message: 'The preview ended. Reload the saved collection from Tweet Controls.', source: 'Live preview' } });
      } finally { if (!disposed) dispatch({ type: 'SET_LIVE_PREVIEW', payload: null }); }
    };
    if (preview.kind === 'stream') {
      eventSource = new EventSource(streamingAPI.eventsUrl(projectKey), { withCredentials: true });
      eventSource.addEventListener('tweet', (event) => {
        if (disposed) return;
        try { dispatch({ type: 'APPEND_TWEETS', payload: [JSON.parse((event as MessageEvent).data)] }); } catch { /* next event retries */ }
      });
      eventSource.addEventListener('status', (event) => {
        try { const status = JSON.parse((event as MessageEvent).data); if (status.status === 'stopped') finish(status.collection_id); } catch { /* next event retries */ }
      });
      eventSource.addEventListener('error', (event) => {
        const data = (event as MessageEvent).data;
        if (!data || disposed) return;
        try {
          const message = JSON.parse(data).error;
          if (message) { eventSource?.close(); finish(); dispatch({ type: 'SET_ERROR', payload: { message: `Live preview unavailable: ${message}`, source: 'Live preview' } }); }
        } catch { /* EventSource handles transient reconnects */ }
      });
    } else if (preview.jobId) {
      const poll = async () => {
        if (disposed || pollInFlight) return;
        pollInFlight = true;
        try {
          const response = await jobsAPI.getStatus(projectKey, preview.jobId!);
          if (disposed || !response.data.success) return;
          const job = response.data.job;
          if (['completed','cancelled','failed'].includes(job.status) && !job.worker_active) await finish(job.result?.collection_id);
          else {
            const response = await jobsAPI.getPreview(projectKey, preview.jobId!);
            if (!disposed && response.data.success) dispatch({ type: 'SET_TWEETS', payload: response.data.tweets || [] });
          }
        } catch { /* retained preview remains until next poll */ }
        finally { pollInFlight = false; }
      };
      poll(); timer = window.setInterval(poll, 5000);
    }
    return () => { disposed = true; eventSource?.close(); if (timer) clearInterval(timer); };
  // Explicit follow selection owns this subscription; map rerenders must not reconnect it.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectKey, preview?.kind, preview?.jobId, location.pathname]);
  return null;
}
