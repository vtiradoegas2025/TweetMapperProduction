import { useEffect, useState } from 'react';
import { useIdentity, leaseDate } from '../../context/TeamContext';
import { ProjectTeamState, workspaceAPI } from '../../services/workspace';
import { projectsAPI } from '../../services/api';
import { Project } from '../../types';
import { apiErrorMessage } from '../../utils/apiError';
import { bytes, time, WorkspaceNav } from './WorkspaceNav';

export function TeamPage() {
  const { actor, rename } = useIdentity();
  const [name, setName] = useState(actor?.name || '');
  const [projects, setProjects] = useState<Project[]>([]);
  const [selected, setSelected] = useState('');
  const [recovery, setRecovery] = useState<any[]>([]);
  const [team, setTeam] = useState<ProjectTeamState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  useEffect(() => { projectsAPI.list().then((response) => setProjects(response.data.projects)).catch(() => setError('Could not load projects.')); }, []);
  useEffect(() => { if (!selected) { setTeam(null); setRecovery([]); return; } let disposed = false; workspaceAPI.recovery(selected).then((response) => { if (!disposed) setRecovery(response.data.collections); }).catch(() => {}); workspaceAPI.state(selected).then((response) => { if (!disposed) setTeam(response.data); }).catch(async (failure) => { if (!disposed) setError(await apiErrorMessage(failure, 'Could not load project ownership.')); }); return () => { disposed = true; }; }, [selected]);
  const saveName = async () => { try { setError(null); await rename(name.trim()); setMessage('Your analyst name was updated.'); } catch (failure) { setError(await apiErrorMessage(failure, 'Could not update your name.')); } };
  const claim = async () => { if (!team) return; try { await workspaceAPI.claim(selected, team.revision); const response = await workspaceAPI.state(selected); setTeam(response.data); } catch (failure) { setError(await apiErrorMessage(failure, 'Could not claim this project.')); } };
  const acquire = async () => { try { await workspaceAPI.acquireForWrite(selected); setTeam((await workspaceAPI.state(selected)).data); setMessage('Shared editing acquired for this project.'); } catch (failure) { setError(await apiErrorMessage(failure, 'Shared editing is unavailable.')); } };
  const recover = async (jobId: string) => {
    if (!window.confirm('Recover preserved records as a saved raw-only collection? They will not be plotted against a potentially changed domain.')) return;
    try { const response = await workspaceAPI.recover(selected, jobId); setMessage(response.data.message); setTeam((await workspaceAPI.state(selected)).data); setRecovery((await workspaceAPI.recovery(selected)).data.collections); }
    catch (failure) { setError(await apiErrorMessage(failure, 'Interrupted evidence could not be recovered.')); }
  };
  const takeover = async () => {
    if (!team || !actor?.is_admin || !window.confirm('Take ownership of this project? Its current shared editing lease will be released. Existing evidence and personal layers remain intact.')) return;
    try { const latest = await workspaceAPI.state(selected); await workspaceAPI.claim(selected, latest.data.revision, true); setTeam((await workspaceAPI.state(selected)).data); setMessage('Project ownership was transferred to your maintainer identity.'); }
    catch (failure) { setError(await apiErrorMessage(failure, 'Ownership could not be recovered.')); }
  };
  return <main className="workspace-page"><WorkspaceNav /><h1>Team</h1><p className="workspace-intro">Your identity, project ownership and active collaborators. Personal views and annotation layers stay independent.</p>
    {error && <p className="workspace-error" role="alert">{error}</p>}{message && <p role="status" className="workspace-notice">{message}</p>}
    <section className="workspace-section"><h2>Your analyst profile</h2>{actor?.source === 'browser' ? <div className="workspace-field-grid"><label>Display name<input value={name} onChange={(event) => setName(event.target.value)} maxLength={80} /></label><div className="workspace-actions"><button onClick={saveName} disabled={!name.trim()}>Save name</button></div></div> : <p className="workspace-muted">{actor?.name} · Your identity is managed by your organization.</p>}<p className="workspace-muted">{actor?.is_admin ? 'Maintainer access' : 'Analyst access'} · No separate app login is needed.</p></section>
    <section className="workspace-section"><h2>Project ownership</h2><label>Project<select value={selected} onChange={(event) => setSelected(event.target.value)}><option value="">Choose a project</option>{projects.map((project) => <option key={project.key} value={project.key}>{project.name}</option>)}</select></label>
      {team && <><dl className="workspace-details" style={{ marginTop: '1rem' }}><dt>Owner</dt><dd>{!team.owner_id ? 'Unassigned legacy project' : team.owner_id === actor?.id ? `${actor.name} (you)` : team.owner_name || team.presence?.find((person) => person.actor_id === team.owner_id)?.name || 'Another analyst'}</dd><dt>Shared editing</dt><dd>{team.lease ? `In use until ${leaseDate(team.lease.expires_at).toLocaleTimeString()}` : 'Available to the owner'}</dd></dl>{!team.owner_id && <div className="workspace-actions"><button onClick={claim}>Claim this unassigned project</button></div>}{actor?.is_admin && !!team.owner_id && team.owner_id !== actor.id && <div className="workspace-actions"><button className="danger" onClick={takeover}>Recover project ownership</button></div>}{(actor?.is_admin || team.owner_id === actor?.id) && <div className="workspace-actions"><button onClick={acquire}>Acquire shared editing</button></div>}
        <h3>Interrupted evidence</h3>{recovery.length ? <ul>{recovery.map((item) => <li key={item.job_id}><strong>Interrupted collection</strong> · {bytes(item.raw_bytes)} raw evidence · {time(item.metadata?.updated_at || item.metadata?.created_at)}<div className="workspace-actions"><button disabled={!team.lease?.token || !(actor?.is_admin || team.owner_id === actor?.id)} onClick={() => recover(item.job_id)}>Recover raw evidence</button></div></li>)}</ul> : <p className="workspace-muted">No preserved interrupted collections were found.</p>}
        <h3>Present now</h3>{team.presence?.length ? <ul>{team.presence.map((person) => <li key={`${person.actor_id}:${person.tab_id}`}>{person.actor_name || person.name || 'Analyst'} · {person.viewing || 'Viewing project'}{person.editing_layer_id ? ' · Editing annotations' : ''}</li>)}</ul> : <p className="workspace-muted">Nobody else has recently reported activity in this project.</p>}</>}
    </section>
  </main>;
}
