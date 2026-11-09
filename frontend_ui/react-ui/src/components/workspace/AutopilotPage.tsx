import { useCallback, useEffect, useMemo, useState } from 'react';
import { GeoJSON, MapContainer, TileLayer, useMap } from 'react-leaflet';
import L from 'leaflet';
import { Link } from 'react-router-dom';
import { AutomationActivity, AutomationPolicy, AutomationPreview, AutomationRun, automationAPI } from '../../services/workspace';
import { domainsAPI, projectsAPI } from '../../services/api';
import { useIdentity } from '../../context/TeamContext';
import { apiErrorMessage } from '../../utils/apiError';
import { protectMapTeardown } from '../../utils/mapLifecycle';
import { Project } from '../../types';
import { time, WorkspaceNav } from './WorkspaceNav';
import { DurationInput, durationLabel } from './DurationInput';

const emptyArea = (): GeoJSON.FeatureCollection => ({ type: 'FeatureCollection', features: [] });
export function newAutomationActivity(enabled = true): AutomationActivity {
  return { enabled, include_outlook: false, quiet_period_seconds: 3600, sources: { watches: true, warnings: true, discussions: true, reports: true }, report_max_age_seconds: 3600, report_radius_km: 25, min_report_count: 1 };
}
export function newAutomationPolicy(): AutomationPolicy {
  return { name: '', enabled: false, aoi: emptyArea(), aoi_name: '', day1: { enabled: true, probability: 10 }, day2: { enabled: false, probability: 10 }, limits: { max_results_per_run: 200, max_runtime_seconds: 43200, max_runs_per_day: 3, max_requests_per_day: 100 }, collection: { media_required: true, min_likes: 0, location_keywords: [] }, activity: newAutomationActivity() };
}
export function policyErrors(policy: AutomationPolicy): string[] {
  const errors: string[] = [];
  if (!policy.name.trim()) errors.push('Give this policy a name.');
  if (!policy.aoi?.features?.length || policy.aoi.features.some((feature) => !['Polygon', 'MultiPolygon'].includes(feature.geometry?.type || ''))) errors.push('Choose a GeoJSON area containing Polygon or MultiPolygon features.');
  const activity = policy.activity;
  const useOutlook = !activity?.enabled || activity.include_outlook;
  if (useOutlook && !policy.day1.enabled && !policy.day2.enabled) errors.push('Enable Day 1, Day 2, or both outlook windows.');
  for (const [day, value] of [['Day 1', policy.day1], ['Day 2', policy.day2]] as const) if (useOutlook && value.enabled && ![2,5,10,15,30,45,60].includes(value.probability)) errors.push(`${day} needs a valid tornado probability threshold.`);
  const ranges = { max_results_per_run: [1,5000], max_runs_per_day: [1,50], max_requests_per_day: [1,2000] } as const;
  for (const key of Object.keys(ranges) as Array<keyof typeof ranges>) { const [min,max] = ranges[key]; const value = policy.limits[key]; if (!Number.isInteger(value) || value < min || value > max) errors.push(`${key.replace(/_/g, ' ')} must be a whole number from ${min} to ${max}.`); }
  if (!Number.isInteger(policy.limits.max_runtime_seconds) || policy.limits.max_runtime_seconds < 60 || policy.limits.max_runtime_seconds > 86400) errors.push('Hard maximum runtime must be from 1 minute to 24 hours.');
  if (activity?.enabled) {
    if (!activity.include_outlook && !Object.values(activity.sources).some(Boolean)) errors.push('Choose at least one tornado activity source or include outlooks.');
    if (!Number.isInteger(activity.quiet_period_seconds) || activity.quiet_period_seconds < 600 || activity.quiet_period_seconds > 21600) errors.push('Quiet period must be from 10 minutes to 6 hours.');
    if (!Number.isInteger(activity.report_max_age_seconds) || activity.report_max_age_seconds < 600 || activity.report_max_age_seconds > 7200) errors.push('Tornado report maximum age must be from 10 minutes to 2 hours.');
    if (!Number.isFinite(activity.report_radius_km) || activity.report_radius_km < 1 || activity.report_radius_km > 100) errors.push('Tornado report radius must be from 1 to 100 km.');
    if (!Number.isInteger(activity.min_report_count) || activity.min_report_count < 1 || activity.min_report_count > 20) errors.push('Minimum tornado report count must be a whole number from 1 to 20.');
  }
  if (policy.collection.min_likes < 0 || !Number.isInteger(policy.collection.min_likes)) errors.push('Minimum likes must be a non-negative whole number.');
  return errors;
}
function footprintKey(policy: AutomationPolicy) { const { id, revision, owner_id, owner_name, enabled, ...editable } = policy; return JSON.stringify(editable); }
function FitArea({ geojson }: { geojson: GeoJSON.FeatureCollection }) {
  const map = useMap();
  useEffect(() => { if (!geojson.features.length) return; try { const bounds = L.geoJSON(geojson).getBounds(); if (bounds.isValid()) map.fitBounds(bounds, { padding: [15, 15], animate: false }); } catch { /* backend validates before enabling */ } }, [map, geojson]);
  return null;
}
function PreviewMap({ area }: { area: GeoJSON.FeatureCollection }) {
  return <div className="policy-preview-map"><MapContainer ref={protectMapTeardown} pmIgnore center={[39, -98]} zoom={4} style={{ height: '100%' }}><TileLayer url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png" attribution="© OpenStreetMap contributors" /><FitArea geojson={area} /><GeoJSON key={JSON.stringify(area)} data={area} style={{ color: '#475569', weight: 2, fillOpacity: .15 }} /></MapContainer></div>;
}
const sourceLabel = (source: string) => ({ watches: 'Tornado watches', warnings: 'Tornado warnings', discussions: 'Tornado-watch discussions', reports: 'Typed tornado reports', outlook: 'Tornado outlooks', outlooks: 'Tornado outlooks' } as Record<string,string>)[source] || source.replace(/_/g, ' ');
function PreviewActivity({ preview }: { preview: AutomationPreview }) {
  return <>
    {preview.timing && <section className="workspace-section" aria-label="Preview timing"><h3>Run timing</h3><dl className="workspace-details"><dt>Mode</dt><dd>{preview.timing.mode.replace(/_/g, ' ')}</dd>{preview.timing.quiet_period_seconds != null && <><dt>Quiet period</dt><dd>{durationLabel(preview.timing.quiet_period_seconds)}</dd></>}{preview.timing.hard_max_runtime_seconds != null && <><dt>Hard maximum runtime</dt><dd>{durationLabel(preview.timing.hard_max_runtime_seconds)}</dd></>}<dt>Projected stop</dt><dd>{preview.timing.projected_stop ? time(preview.timing.projected_stop) : 'No run is currently projected'}</dd><dt>Hard stop</dt><dd>{preview.timing.hard_stop ? time(preview.timing.hard_stop) : 'Set when a run starts'}</dd>{preview.timing.stop_reason && <><dt>Limiting reason</dt><dd>{preview.timing.stop_reason.replace(/_/g, ' ')}</dd></>}</dl><p className="workspace-muted">Times use your browser’s local time zone. Fresh activity can extend the quiet deadline; the hard stop and budgets remain fixed.</p></section>}
    {!!preview.signals?.length && <section className="workspace-section" aria-label="Qualifying tornado signals"><h3>Qualifying tornado activity</h3><div className="workspace-table-wrap"><table className="workspace-ledger"><thead><tr><th>Source</th><th>Signal</th><th>Issued</th><th>Valid</th><th>Expires</th></tr></thead><tbody>{preview.signals.map((signal) => <tr key={signal.id}><td>{sourceLabel(signal.kind)}</td><td>{signal.title}</td><td>{time(signal.issued)}</td><td>{time(signal.valid)}</td><td>{time(signal.expire)}</td></tr>)}</tbody></table></div></section>}
    {!!preview.source_status?.length && <section className="workspace-section" aria-label="Tornado source checks"><h3>Source checks</h3><ul>{preview.source_status.map((source) => <li key={source.source}><strong>{sourceLabel(source.source)}</strong>: {source.state.replace(/_/g, ' ')}{source.reason ? ` · ${source.reason}` : ''}</li>)}</ul></section>}
  </>;
}
function RunTiming({ run }: { run: AutomationRun }) {
  if (!run.last_activity_at && !run.quiet_deadline && !run.hard_deadline && !run.effective_stop && !run.stop_reason) return null;
  return <dl className="workspace-details"><dt>Last qualifying activity</dt><dd>{time(run.last_activity_at)}</dd><dt>Quiet deadline</dt><dd>{time(run.quiet_deadline)}</dd><dt>Hard deadline</dt><dd>{time(run.hard_deadline)}</dd><dt>Effective stop</dt><dd>{time(run.effective_stop)}</dd>{run.stop_reason && <><dt>Stop reason</dt><dd>{run.stop_reason.replace(/_/g, ' ')}</dd></>}</dl>;
}
export function AutopilotPage() {
  const { actor } = useIdentity();
  const [policies, setPolicies] = useState<AutomationPolicy[]>([]);
  const [runs, setRuns] = useState<AutomationRun[]>([]);
  const [status, setStatus] = useState<Record<string, any> | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [project, setProject] = useState('');
  const [form, setForm] = useState<AutomationPolicy>(() => newAutomationPolicy());
  const [preview, setPreview] = useState<AutomationPreview | null>(null);
  const [previewKey, setPreviewKey] = useState('');
  const [enableConfirmed, setEnableConfirmed] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  const activity = form.activity || newAutomationActivity(false);
  const useOutlook = !activity.enabled || activity.include_outlook;
  const owned = form.can_edit ?? (!form.owner_id || !!actor?.is_admin || form.owner_id === actor?.id);
  const errors = useMemo(() => policyErrors(form), [form]);
  const previewMatches = !!preview && previewKey === footprintKey(form) && preview.state !== 'unavailable';
  const canEnable = !!form.id && owned && !errors.length && previewMatches && enableConfirmed;
  const refresh = useCallback(async () => {
    const responses = await Promise.allSettled([automationAPI.policies(), automationAPI.status(), automationAPI.runs()]);
    if (responses[0].status === 'fulfilled') { setPolicies(responses[0].value.data.policies); setLoaded(true); }
    else setError(await apiErrorMessage(responses[0].reason, 'Autopilot policies could not be loaded.'));
    if (responses[1].status === 'fulfilled') setStatus(responses[1].value.data.status);
    if (responses[2].status === 'fulfilled') setRuns(responses[2].value.data.runs);
  }, []);
  useEffect(() => { refresh(); projectsAPI.list().then((response) => setProjects(response.data.projects)).catch(() => {}); const timer = setInterval(() => { if (document.visibilityState === 'visible') refresh(); }, 30000); return () => clearInterval(timer); }, [refresh]);
  const edit = (next: AutomationPolicy) => { setForm(next); setPreview(null); setPreviewKey(''); setEnableConfirmed(false); setMessage(null); setError(null); };
  const update = (patch: Partial<AutomationPolicy>) => edit({ ...form, ...patch });
  const updateActivity = (patch: Partial<AutomationActivity>) => update({ activity: { ...activity, ...patch } });
  const runAction = async (name: string, action: () => Promise<void>) => { setBusy(name); setError(null); setMessage(null); try { await action(); } catch (failure) { setError(await apiErrorMessage(failure, 'This action could not be completed.')); } finally { setBusy(null); } };
  const upload = async (file?: File) => {
    if (!file) return;
    await runAction('upload', async () => {
      if (file.size > 10 * 1024 * 1024) throw new Error('Choose an area file smaller than 10 MB.');
      const parsed = JSON.parse(await file.text());
      const aoi: GeoJSON.FeatureCollection = parsed.type === 'Feature' ? { type: 'FeatureCollection', features: [parsed] } : parsed;
      if (aoi.type !== 'FeatureCollection' || !Array.isArray(aoi.features) || aoi.features.some((feature) => !['Polygon', 'MultiPolygon'].includes(feature.geometry?.type || ''))) throw new Error('Upload a GeoJSON FeatureCollection containing Polygon or MultiPolygon areas.');
      update({ aoi, aoi_name: file.name });
    });
  };
  const useProject = () => runAction('area', async () => {
    const response = await domainsAPI.get(project);
    if (!response.data.domain?.executed_at) throw new Error('Execute that project’s domain before using it as your area of interest.');
    update({ aoi: response.data.domain.geojson, aoi_name: projects.find((item) => item.key === project)?.name || 'Project domain' });
  });
  const checkPreview = () => runAction('preview', async () => {
    if (errors.length) throw new Error(errors.join(' '));
    const response = await automationAPI.preview(form);
    setPreview(response.data.preview); setPreviewKey(footprintKey(form));
    setMessage('Preview completed without collecting tweets.');
  });
  const save = (enabled: boolean) => runAction('save', async () => {
    if (!owned) throw new Error('Only this policy’s owner or a maintainer can change it.');
    if (errors.length) throw new Error(errors.join(' '));
    if (enabled && !canEnable) throw new Error('Save a disabled draft, preview its area and limits, then explicitly confirm enabling.');
    const response = await automationAPI.save({ ...form, enabled });
    setForm(response.data.policy); setEnableConfirmed(false); setPreview(null); setPreviewKey('');
    setMessage(enabled ? 'Policy enabled. Qualifying future evaluations may collect within its limits.' : 'Disabled draft saved. It will not collect tweets.');
    await refresh();
  });
  const pause = (policy: AutomationPolicy) => runAction('pause', async () => { const response = await automationAPI.pause(policy.id!, policy.revision); if (form.id === policy.id) edit(response.data.policy); setMessage('Policy paused. Pending work and its active collection are being stopped.'); await refresh(); });
  const ownedPolicyIds = new Set(policies.filter((policy) => policy.can_edit ?? (actor?.is_admin || policy.owner_id === actor?.id)).map((policy) => policy.id));
  return <main className="workspace-page"><WorkspaceNav /><div className="workspace-section-header"><h1>Tornado Autopilot</h1><button onClick={refresh}>Refresh status</button></div>
    <p className="workspace-intro">Follow qualifying tornado activity in a configured area, with optional independent Day 1 and Day 2 outlook triggers. New policies stay disabled until their owner explicitly enables them.</p>
    {error && <p className="workspace-error" role="alert">{error}</p>}{message && <p className="workspace-notice" role="status">{message}</p>}
    {status && (status.execution_hold?.paused || status.dispatch_enabled === false) && <p className="workspace-error" role="status">Automatic dispatch is paused. {status.execution_hold?.reason || 'Enabled policies will not start work until execution resumes.'}{status.execution_hold?.requires_review ? ' Pending work requires review.' : ''}</p>}
    {status && <p className="workspace-notice">{status.scheduler_enabled ? 'Scheduler available' : 'Scheduler is paused'} · {status.enabled_policies ?? 0} enabled policies · {status.queued ?? 0} queued · {status.running ?? 0} running{status.uncertain ? ` · ${status.uncertain} require review` : ''}. Last check: {time(status.last_check)}.</p>}
    <section className="workspace-section"><div className="workspace-section-header"><h2>Policies</h2><button disabled={!!busy} onClick={() => edit(newAutomationPolicy())}>New disabled policy</button></div>
      {!loaded ? <p>Loading policies…</p> : !policies.length ? <p className="workspace-muted">No policies yet. Configure an area and finite limits below, then save a disabled draft.</p> : <ul className="policy-list">{policies.map((policy) => <li key={policy.id}><div><strong>{policy.name}</strong><span className="workspace-muted">{policy.owner_name || 'Policy owner'} · {policy.activity?.enabled ? `Activity · ${durationLabel(policy.activity.quiet_period_seconds)} quiet · ${durationLabel(policy.limits.max_runtime_seconds)} cap${policy.activity.include_outlook ? ' · Outlooks included' : ''}` : 'Outlook mode'} · {policy.activity?.enabled && !policy.activity.include_outlook ? 'Outlook trigger off' : `Day 1 ${policy.day1.enabled ? `${policy.day1.probability}%+` : 'off'} · Day 2 ${policy.day2.enabled ? `${policy.day2.probability}%+` : 'off'}`}</span></div><div className="workspace-actions"><span className={`workspace-status ${policy.enabled ? 'enabled' : ''}`}>{policy.enabled ? 'Enabled' : 'Disabled'}</span><button disabled={!!busy} onClick={() => edit(JSON.parse(JSON.stringify(policy)))}>View / edit</button>{policy.enabled && (policy.can_edit ?? (actor?.is_admin || policy.owner_id === actor?.id)) && <button onClick={() => pause(policy)} disabled={!!busy}>Pause</button>}</div></li>)}</ul>}
    </section>
    <section className="workspace-section" aria-label="Policy editor"><div className="workspace-section-header"><h2>{form.id ? form.name || 'Edit policy' : 'Configure a disabled policy'}</h2>{form.enabled && <span className="workspace-status enabled">Currently enabled</span>}</div>
      {!owned && <p className="workspace-notice">This policy belongs to another analyst. You can inspect it; its owner controls changes and collection.</p>}
      <fieldset disabled={!owned || !!busy} style={{ border: 0, padding: 0, margin: 0 }}>
        <div className="workspace-field-grid"><label>Policy name<input value={form.name} onChange={(event) => update({ name: event.target.value })} maxLength={100} /></label><label>Area file<input type="file" accept=".geojson,.json" onChange={(event) => { upload(event.target.files?.[0]); event.target.value = ''; }} /></label><label>Use an executed project area<select value={project} onChange={(event) => setProject(event.target.value)}><option value="">Choose a project</option>{projects.map((item) => <option key={item.key} value={item.key}>{item.name}</option>)}</select></label><div className="workspace-actions"><button onClick={useProject} disabled={!project}>Use project area</button></div></div>
        <p className="workspace-muted">Area: {form.aoi_name || (form.aoi.features.length ? `${form.aoi.features.length} configured area features` : 'Required before preview or enabling')}.</p>
        {form.aoi.features.length > 0 && <PreviewMap area={preview?.run_domain?.features?.length ? preview.run_domain : form.aoi} />}
        <h3>Start and stop with tornado activity</h3>
        <label className="check-label"><input type="checkbox" checked={activity.enabled} onChange={(event) => updateActivity({ enabled: event.target.checked })} />Follow tornado activity</label>
        {activity.enabled ? <>
          <p className="workspace-muted">Any enabled qualifying tornado signal can start a run in this area, even below the outlook threshold. Fresh qualifying activity extends the quiet deadline; it never extends the hard runtime cap.</p>
          <div className="workspace-field-grid">{([
            ['watches','Official tornado watches'],['warnings','NWS tornado warnings'],['discussions','SPC discussions concerning a tornado watch'],['reports','Fresh typed tornado reports'],
          ] as const).map(([key,label]) => <label className="check-label" key={key}><input type="checkbox" checked={activity.sources[key]} onChange={(event) => updateActivity({ sources: { ...activity.sources, [key]: event.target.checked } })} />{label}</label>)}</div>
          <p className="workspace-muted">A discussion qualifies only when its Concerning heading explicitly names a tornado watch. Generic severe-weather wording does not qualify.</p>
          <div className="workspace-field-grid"><DurationInput label="Quiet period after qualifying activity" seconds={activity.quiet_period_seconds} min={600} max={21600} onChange={(quiet_period_seconds) => updateActivity({ quiet_period_seconds })} />
            {activity.sources.reports && <><DurationInput label="Tornado report maximum age" seconds={activity.report_max_age_seconds} min={600} max={7200} onChange={(report_max_age_seconds) => updateActivity({ report_max_age_seconds })} /><label>Tornado report radius (km)<input aria-label="Tornado report radius (km)" type="number" min="1" max="100" step="any" value={activity.report_radius_km} onChange={(event) => updateActivity({ report_radius_km: Number(event.target.value) })} /></label><label>Minimum tornado report count<input type="number" min="1" max="20" step="1" value={activity.min_report_count} onChange={(event) => updateActivity({ min_report_count: Number(event.target.value) })} /></label></>}
          </div>
          <label className="check-label"><input type="checkbox" checked={activity.include_outlook} onChange={(event) => updateActivity({ include_outlook: event.target.checked })} />Also allow Day 1 / Day 2 outlooks to start a run</label>
        </> : <p className="workspace-muted">Outlook mode: enabled Day 1 / Day 2 thresholds determine when to start. Existing policies keep this behavior until you choose activity timing.</p>}
        <fieldset disabled={!useOutlook} style={{ border: 0, padding: 0, margin: 0 }}><div className="workspace-columns">{(['day1','day2'] as const).map((day) => <div className="policy-day-row" key={day}><label className="check-label"><input type="checkbox" checked={form[day].enabled} onChange={(event) => update({ [day]: { ...form[day], enabled: event.target.checked } })} />{day === 'day1' ? 'Day 1 tornado outlook' : 'Day 2 tornado outlook'}</label><label>Minimum tornado probability<select value={form[day].probability} onChange={(event) => update({ [day]: { ...form[day], probability: Number(event.target.value) } })}>{[2,5,10,15,30,45,60].map((value) => <option key={value} value={value}>{value}% or greater</option>)}</select></label></div>)}</div></fieldset>
        <h3>Finite collection limits</h3><div className="workspace-field-grid">{([
          ['max_results_per_run','Maximum fetched tweets per run'],['max_runs_per_day','Maximum runs per day'],['max_requests_per_day','Maximum provider requests per day'],
        ] as const).map(([key,label]) => <label key={key}>{label}<input type="number" min="1" step="1" value={form.limits[key]} onChange={(event) => update({ limits: { ...form.limits, [key]: Number(event.target.value) } })} /></label>)}<DurationInput label="Hard maximum runtime per run" seconds={form.limits.max_runtime_seconds} min={60} max={86400} onChange={(max_runtime_seconds) => update({ limits: { ...form.limits, max_runtime_seconds } })} /><label>Minimum likes<input type="number" min="0" step="1" value={form.collection.min_likes} onChange={(event) => update({ collection: { ...form.collection, min_likes: Number(event.target.value) } })} /></label><label className="check-label"><input type="checkbox" checked={form.collection.media_required} onChange={(event) => update({ collection: { ...form.collection, media_required: event.target.checked } })} />Require photos or videos</label></div>
        <p className="workspace-muted">{activity.enabled ? `Stop after ${durationLabel(activity.quiet_period_seconds)} without fresh qualifying activity, or after ${durationLabel(form.limits.max_runtime_seconds)} of runtime, whichever comes first.` : `Each run is limited to ${durationLabel(form.limits.max_runtime_seconds)} and the qualifying outlook window.`} Tweet and request budgets, cancellation, or provider failures can end a run sooner.</p>
      </fieldset>
      <div className="workspace-actions"><button onClick={checkPreview} disabled={!!busy || !!errors.length}>Preview intersection</button><button onClick={() => save(false)} disabled={!owned || !!busy || !!errors.length}>Save disabled draft</button>{form.enabled && owned && <button onClick={() => pause(form)} disabled={!!busy}>Pause policy</button>}</div>
      {!!errors.length && <ul className="workspace-muted">{errors.map((item) => <li key={item}>{item}</li>)}</ul>}
      {preview && <div className="workspace-section" aria-label="Preview result"><h3><span className={`workspace-status ${preview.state}`}>{preview.state}</span> Preview</h3><p>{preview.reason}</p><p>{Number(preview.area_km2 || 0).toFixed(1)} km² in the resulting collection area · No tweets collected by preview.</p>{preview.matches?.length > 0 && <div className="workspace-table-wrap"><table className="workspace-ledger"><thead><tr><th>Day</th><th>Probability</th><th>Issued</th><th>Valid</th><th>Expires</th><th>Areas</th></tr></thead><tbody>{preview.matches.map((match,index) => <tr key={index}><td>{match.day}</td><td>{match.probability}%</td><td>{time(match.issue)}</td><td>{time(match.valid)}</td><td>{time(match.expire)}</td><td>{match.feature_count}</td></tr>)}</tbody></table></div>}</div>}
      {preview && <PreviewActivity preview={preview} />}
      {owned && form.id && <div className="workspace-notice" style={{ marginTop: '1rem' }}><label className="check-label"><input type="checkbox" checked={enableConfirmed} onChange={(event) => setEnableConfirmed(event.target.checked)} />I authorize automatic collection for this policy within the limits above.</label><p className="workspace-muted">Enabling can incur provider charges when a fresh qualifying outlook intersects this area. Changes require a new preview and confirmation.</p><button className="primary" onClick={() => save(true)} disabled={!canEnable || !!busy}>{form.enabled ? 'Save enabled changes' : 'Enable policy'}</button></div>}
      {form.enabled && owned && <div className="workspace-actions"><button disabled={!!busy} onClick={() => runAction('evaluate', async () => { await automationAPI.evaluate(form.id!); setMessage('Evaluation queued. The work ledger will show its decision.'); await refresh(); })}>Evaluate enabled policy now</button></div>}
    </section>
    <section className="workspace-section"><h2>Run history</h2>{!runs.length ? <p className="workspace-muted">No automatic runs yet. Previews do not create paid collections.</p> : <div className="workspace-table-wrap"><table className="workspace-ledger"><thead><tr><th>Policy</th><th>State</th><th>Window / reason</th><th>Usage</th><th>Actions</th></tr></thead><tbody>{runs.map((run) => <tr key={run.id}><td>{run.policy_name}<div className="workspace-muted">{time(run.created_at)}</div></td><td><span className={`workspace-status ${run.state}`}>{run.state}</span></td><td>{run.reason || `${time(run.valid_start)} – ${time(run.valid_end)}`}<RunTiming run={run} /></td><td>{run.records ?? 0} tweets · {run.requests ?? 0} requests</td><td>{run.project_key && <Link to={`/project/${run.project_key}/manifest`}>Open project</Link>}{(run.can_cancel ?? ownedPolicyIds.has(run.policy_id)) && ['queued','pending','dispatching','running'].includes(run.state) && <button disabled={!!busy} onClick={() => runAction('cancel', async () => { await automationAPI.cancel(run.id); await refresh(); })}>Cancel</button>}{ownedPolicyIds.has(run.policy_id) && run.state === 'failed' && <button disabled={!!busy} onClick={() => runAction('retry', async () => { await automationAPI.retry(run.id); await refresh(); })}>Retry failed run</button>}{run.state === 'uncertain' && <p className="workspace-muted">Review provider usage; automatic retry is blocked.</p>}</td></tr>)}</tbody></table></div>}</section>
  </main>;
}
