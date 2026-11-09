import { useEffect, useState } from 'react';
import { useIdentity, useProjectTeam } from '../../../context/TeamContext';
import { workspaceAPI } from '../../../services/workspace';
import { apiErrorMessage } from '../../../utils/apiError';
import { browserStorage } from '../../../utils/browserStorage';
import { time } from '../../workspace/WorkspaceNav';

export function DamageReview({ projectKey, snapshotId, layer, objectId }: { projectKey: string; snapshotId: string; layer: string; objectId: string }) {
  const { actor } = useIdentity();
  const team = useProjectTeam();
  const [open, setOpen] = useState(false);
  const [notes, setNotes] = useState<any[]>([]);
  const [assignment, setAssignment] = useState<any>(null);
  const [text, setText] = useState('');
  const [revision, setRevision] = useState(0);
  const [assignee, setAssignee] = useState('');
  const [reviewStatus, setReviewStatus] = useState('open');
  const [busy, setBusy] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const resource = `${snapshotId}:${layer}:${objectId}`;
  const cacheKey = `review-note:${projectKey}:${resource}`;
  const canAssignOthers = !!team?.isOwner && !!team.hasLease;
  const mine = notes.find((note) => note.actor_id === actor?.id);
  const canUpdateAssignment = !assignment?.assignee_id || assignment.assignee_id === actor?.id || canAssignOthers;
  const load = async (useSavedText = false, preserveEditor = false) => {
    setBusy(true);
    try {
      const [noteResponse, assignmentResponse] = await Promise.all([workspaceAPI.notes(projectKey, resource), workspaceAPI.assignments(projectKey, resource)]);
      setNotes(noteResponse.data.notes);
      const own = noteResponse.data.notes.find((note) => note.actor_id === actor?.id);
      if (!preserveEditor) {
        setRevision(own?.revision || 0);
        let draft: any = null;
        if (!useSavedText) { try { draft = JSON.parse(browserStorage.getItem(cacheKey) || 'null'); } catch { /* no draft */ } }
        setText(draft?.text ?? own?.note?.text ?? '');
        setConflict(!!draft && draft.revision !== (own?.revision || 0));
      }
      const current = assignmentResponse.data.assignments[0] || null;
      setAssignment(current); setAssignee(current?.assignee_id || ''); setReviewStatus(current?.status || 'open');
      setError(null);
    } catch (failure) { setError(await apiErrorMessage(failure, 'Review notes could not be loaded.')); }
    finally { setBusy(false); }
  };
  useEffect(() => { if (open) load(); // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, resource]);
  const save = async () => {
    setBusy(true); setError(null);
    try {
      await workspaceAPI.saveNote(projectKey, snapshotId, layer, objectId, { text }, revision);
      browserStorage.removeItem(cacheKey); await load(true); setMessage('Your review note was saved separately from the NOAA record.');
    } catch (failure: any) {
      setConflict([409,412].includes(failure?.response?.status));
      setError(await apiErrorMessage(failure, 'The review note could not be saved. Your text remains here.'));
    } finally { setBusy(false); }
  };
  const updateAssignment = async (target: string | null) => {
    if (!actor) return;
    setBusy(true); setError(null);
    try { await workspaceAPI.assign(projectKey, snapshotId, layer, objectId, target, reviewStatus, assignment?.revision || 0); await load(false, true); setMessage(target ? 'Review assignment updated.' : 'Review assignment released.'); }
    catch (failure) { setError(await apiErrorMessage(failure, 'The assignment changed or could not be updated. Reload before retrying.')); }
    finally { setBusy(false); }
  };
  const people = new Map<string, string>();
  if (actor) people.set(actor.id, actor.name);
  for (const person of team?.state?.presence || []) people.set(person.actor_id, person.actor_name || person.name || 'Analyst');
  if (assignment?.assignee_id) people.set(assignment.assignee_id, assignment.assignee_name || 'Assigned analyst');
  return <details className="dat-review" onToggle={(event) => setOpen(event.currentTarget.open)}><summary>Team review and assignment</summary>
    {open && <>
      {busy && <p role="status">Updating review…</p>}{error && <p role="alert" className="dat-msg dat-error">{error}</p>}{message && <p role="status">{message}</p>}
      <p className="workspace-muted">Snapshot-specific notes and assignments preserve the original NOAA evidence.</p>
      <p>{assignment?.assignee_id ? `Assigned to ${assignment.assignee_name || people.get(assignment.assignee_id) || 'an analyst'} · ${assignment.status.replace(/_/g, ' ')}` : 'Unassigned'}</p>
      {canAssignOthers && <label>Assign analyst<select aria-label="Assign damage review analyst" value={assignee} onChange={(event) => setAssignee(event.target.value)}><option value="">Unassigned</option>{Array.from(people).map(([id,name]) => <option key={id} value={id}>{name}</option>)}</select></label>}
      {canUpdateAssignment && <label>Review status<select aria-label="Damage review status" value={reviewStatus} onChange={(event) => setReviewStatus(event.target.value)}><option value="open">Open</option><option value="in_progress">In progress</option><option value="done">Done</option></select></label>}
      <div className="workspace-actions">{!assignment?.assignee_id && <button disabled={busy} onClick={() => updateAssignment(actor?.id || null)}>Assign to me</button>}{actor && assignment?.assignee_id === actor.id && <><button disabled={busy} onClick={() => updateAssignment(actor.id)}>Save review status</button><button disabled={busy} onClick={() => updateAssignment(null)}>Release my assignment</button></>}{canAssignOthers && <button disabled={busy} onClick={() => updateAssignment(assignee || null)}>Apply assignment</button>}</div>
      <label>Your review note<textarea aria-label="Your damage review note" value={text} maxLength={8000} rows={4} onChange={(event) => { setText(event.target.value); browserStorage.setItem(cacheKey, JSON.stringify({ text: event.target.value, revision })); }} /></label>
      {conflict && <p className="dat-msg dat-error">A newer note exists. Your draft is retained; load the latest saved text before replacing it.</p>}
      <div className="workspace-actions"><button onClick={save} disabled={busy || conflict}>Save my note</button><button onClick={() => load(true)} disabled={busy}>Load latest saved text</button></div>
      {mine && <p className="workspace-muted">Your saved note: {time(mine.updated_at)}</p>}
      {notes.filter((note) => note.actor_id !== actor?.id).map((note) => <div className="dat-teammate-note" key={note.actor_id}><strong>{note.actor_name || 'Analyst'}</strong><p>{note.note?.text || 'No text note'}</p><span className="workspace-muted">{time(note.updated_at)}</span></div>)}
    </>}
  </details>;
}
