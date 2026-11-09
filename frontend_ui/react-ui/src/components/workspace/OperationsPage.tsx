import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { automationAPI, operationsAPI } from '../../services/workspace';
import { jobsAPI } from '../../services/api';
import { useIdentity } from '../../context/TeamContext';
import { apiErrorMessage } from '../../utils/apiError';
import { bytes, time, WorkspaceNav } from './WorkspaceNav';

function summary(value: any): string {
  if (value == null) return 'Not reported';
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  if (typeof value === 'object') return Object.entries(value).filter(([, child]) => typeof child !== 'object').map(([key, child]) => `${key.replace(/_/g, ' ')}: ${child}`).join(' · ') || 'Available';
  return String(value);
}
export function OperationsPage() {
  const { actor } = useIdentity();
  const [status, setStatus] = useState<Record<string, any> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [updated, setUpdated] = useState<string | null>(null);
  const refresh = useCallback(async () => {
    try { const response = await operationsAPI.status(); setStatus(response.data.status); setUpdated(new Date().toISOString()); setError(null); }
    catch (failure) { setError(await apiErrorMessage(failure, 'Operations status is unavailable.')); }
  }, []);
  useEffect(() => { refresh(); const timer = setInterval(() => { if (document.visibilityState === 'visible') refresh(); }, 15000); return () => clearInterval(timer); }, [refresh]);
  const act = async (job: any, action: 'cancel' | 'retry') => {
    const id = job.run_id || job.job_id || job.id;
    setBusy(id); setError(null);
    try {
      if (job.run_id || job.policy_id) await (action === 'cancel' ? automationAPI.cancel(id) : automationAPI.retry(id));
      else await jobsAPI.cancel(job.project_key, job.job_id || job.id);
      await refresh();
    } catch (failure) { setError(await apiErrorMessage(failure, 'This operation could not be changed.')); }
    finally { setBusy(null); }
  };
  const jobs: any[] = status?.jobs || [];
  return <main className="workspace-page"><WorkspaceNav /><div className="workspace-section-header"><h1>Operations</h1><button onClick={refresh}>Refresh status</button></div>
    <p className="workspace-intro">Shared work, provider availability and account limits. Reading status never starts a collection.</p>
    {error && <p role="alert" className="workspace-error">{error}</p>}
    {status && (status.execution_hold?.paused || status.dispatch_enabled === false) && <p className="workspace-error" role="status">Dispatch is paused. {status.execution_hold?.reason || 'Queued work will wait until an owner or maintainer resumes execution.'}{status.execution_hold?.requires_review ? ' Review pending work before resuming.' : ''}</p>}
    {!status ? <p role="status">Loading operations…</p> : <>
      <div className="workspace-columns"><section className="workspace-section"><h2>Queue and capacity</h2><dl className="workspace-details">
        <dt>Queued</dt><dd>{status.queue?.queued ?? 0}</dd><dt>Running</dt><dd>{status.queue?.running ?? 0}</dd><dt>Needs review</dt><dd>{status.queue?.uncertain ?? 0}</dd>
        {Object.entries(status.capacity || {}).map(([key, value]) => <span key={key} style={{ display: 'contents' }}><dt>{key.replace(/_/g, ' ')}</dt><dd>{summary(value)}</dd></span>)}
      </dl></section><section className="workspace-section"><h2>Storage and recovery</h2><dl className="workspace-details"><dt>Free disk</dt><dd>{bytes(status.disk?.free_bytes)}</dd><dt>Used disk</dt><dd>{bytes(status.disk?.used_bytes)}</dd><dt>Last backup</dt><dd>{status.last_backup ? summary(status.last_backup) : 'No verified backup reported'}</dd></dl></section></div>
      <section className="workspace-section"><h2>Providers and budgets</h2><div className="workspace-columns"><dl className="workspace-details">{Object.entries(status.providers || {}).map(([key, value]) => <span key={key} style={{ display: 'contents' }}><dt>{key.toUpperCase()}</dt><dd>{summary(value)}</dd></span>)}</dl><dl className="workspace-details">{Object.entries(status.budgets || {}).map(([key, value]) => <span key={key} style={{ display: 'contents' }}><dt>{key.replace(/_/g, ' ')}</dt><dd>{summary(value)}</dd></span>)}</dl></div></section>
      <section className="workspace-section"><div className="workspace-section-header"><h2>Work ledger</h2><span className="workspace-muted">Updated {time(updated)}</span></div>
        {!jobs.length ? <p className="workspace-muted">No queued or running work. Saved projects remain available from Projects.</p> : <div className="workspace-table-wrap"><table className="workspace-ledger"><thead><tr><th>Work</th><th>Analyst</th><th>State</th><th>Progress</th><th>Actions</th></tr></thead><tbody>{jobs.map((job) => {
          const id = job.run_id || job.job_id || job.id; const state = job.status || job.state || 'unknown';
          const owned = typeof job.can_cancel === 'boolean' ? job.can_cancel : actor?.is_admin || (job.actor_id || job.owner_id) === actor?.id;
          return <tr key={id}><td>{job.name || job.policy_name || job.type || job.kind || 'Collection'}{job.project_key && <div><Link to={`/project/${job.project_key}/manifest`}>Open project</Link></div>}</td><td>{job.owner_name || job.actor_name || 'Another analyst'}</td><td><span className={`workspace-status ${state}`}>{state}</span></td><td>{job.progress?.message || job.reason || 'Waiting'}</td><td>{owned && ['pending','queued','dispatching','running'].includes(state) && <button disabled={busy === id} onClick={() => act(job, 'cancel')}>Cancel</button>}{owned && (job.run_id || job.policy_id) && state === 'failed' && <button disabled={busy === id} onClick={() => act(job, 'retry')}>Retry</button>}{state === 'uncertain' && <span className="workspace-muted">Review provider usage before retrying.</span>}</td></tr>;
        })}</tbody></table></div>}
      </section>
    </>}
  </main>;
}
