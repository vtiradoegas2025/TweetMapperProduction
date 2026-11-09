import { useState } from 'react';
import { useAnnotationWorkspace } from '../../context/AnnotationContext';
import { useIdentity } from '../../context/TeamContext';
import { time } from '../workspace/WorkspaceNav';
import { SidebarSection } from './SidebarSection';

export function AnnotationPanel() {
  const workspace = useAnnotationWorkspace();
  const { actor } = useIdentity();
  const [name, setName] = useState('');
  const [localError, setLocalError] = useState<string | null>(null);
  if (!workspace) return null;
  const { activeLayer, status, error, recovery, ending } = workspace;
  const statusLabel = { saved: 'Saved', unsaved: 'Unsaved draft', saving: 'Saving…', failed: 'Save failed — draft retained', conflict: 'Changed elsewhere — draft retained' }[status];
  return <SidebarSection title="Annotations" storageKey="tm.ui.annotationsCollapsed" className="annotation-panel"
    badge={status !== 'saved' ? statusLabel : error || localError || recovery ? 'Needs attention' : workspace.editing ? 'Editing' : null}>
    <p className="workspace-muted">Your layer is yours to edit. Teammates’ layers stay read-only; shared annotations require the owner’s editing session.</p>
    {workspace.loading ? <p role="status">Loading annotation layers…</p> : <>
      <label className="annotation-working-layer">Working layer<select aria-label="Working annotation layer" value={workspace.activeId || ''} disabled={ending} onChange={(event) => workspace.select(event.target.value)}>{workspace.layers.map((layer) => <option key={layer.id} value={layer.id}>{layer.name}{layer.shared ? ' · shared' : layer.owner_id === actor?.id ? ' · mine' : ' · read only'}</option>)}</select></label>
      <div className={`annotation-save-state ${status}`} role="status">{statusLabel}{activeLayer && <span className="workspace-muted"> · v{activeLayer.revision}</span>}</div>
      {activeLayer && !workspace.canEdit && !recovery && <p className="workspace-muted">{activeLayer.shared ? 'Acquire shared editing to change this layer.' : activeLayer.owner_id !== actor?.id ? 'Select your own layer to draw or edit.' : 'Resolve the retained draft before editing further.'}</p>}
      {(error || localError) && <p className="workspace-error" role="alert">{error || localError}</p>}
      {recovery && <div className="workspace-notice"><strong>Unsaved browser draft found</strong><p>{time(new Date(recovery.updatedAt).toISOString())} · based on v{recovery.baseRevision}. {recovery.tabId ? 'It may come from another tab.' : ''}</p><div className="workspace-actions"><button onClick={workspace.restoreDraft}>Open retained draft</button><button onClick={workspace.saveCopy}>Save as personal copy</button><button onClick={workspace.downloadDraft}>Download draft</button><button onClick={workspace.discardDraft}>Use saved layer</button></div></div>}
      {!recovery && <div className="workspace-actions">
        {['unsaved','failed'].includes(status) && <button onClick={workspace.retry} disabled={ending}>Retry save</button>}
        {status === 'conflict' && <><button onClick={workspace.saveCopy}>Save as personal copy</button><button onClick={workspace.reloadLatest}>Load latest saved layer</button></>}
        {['unsaved','failed','conflict'].includes(status) && <button onClick={workspace.downloadDraft}>Download draft</button>}
        <button onClick={workspace.loadHistory} disabled={!activeLayer || ending}>Saved versions</button>
      </div>}
      {workspace.showHistory && <ul className="annotation-history">{workspace.history.length ? workspace.history.map((version) => <li key={version.id}><strong>Version {version.revision}</strong> · {version.actor_name || 'Analyst'}<div className="workspace-muted">{time(version.created_at)} · {version.feature_count ?? 'Saved'} features</div><button onClick={() => workspace.restoreHistory(String(version.history_id || version.id))} disabled={!workspace.canEdit || ending || status === 'saving'}>Restore version {version.revision}</button></li>) : <li>No previous versions yet. Each successful change creates a recoverable history.</li>}</ul>}
      <details className="annotation-details"><summary>Visible annotation layers</summary>{workspace.layers.map((layer) => <label className="annotation-layer-row" key={layer.id}><input type="checkbox" checked={workspace.visible.has(layer.id)} onChange={() => workspace.toggleVisible(layer.id)} /><span>{layer.name}{layer.shared ? ' · shared' : layer.owner_id === actor?.id ? ' · mine' : ` · ${layer.owner_name || 'teammate'}`}</span></label>)}</details>
      <details className="annotation-details"><summary>New personal layer</summary><input aria-label="New annotation layer name" placeholder="e.g. Roof damage review" value={name} onChange={(event) => setName(event.target.value)} maxLength={100} /><button disabled={!name.trim()} onClick={async () => { try { await workspace.create(name.trim()); setName(''); setLocalError(null); } catch { setLocalError('The new layer could not be created.'); } }}>Create personal layer</button></details>
    </>}
  </SidebarSection>;
}
