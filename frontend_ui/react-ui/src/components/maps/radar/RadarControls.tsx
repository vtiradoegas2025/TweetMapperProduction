/**
 * RadarControls — sidebar panel for the post-event radar loop (WCT-analog).
 *
 * Pick a WSR-88D site (nearest to the domain, availability-annotated) and the
 * dual-pol fields to render, start a background render, then play the loop:
 * field selector (Z/V/CC/ZDR), play/pause + scrub + fps, opacity, and an NWS
 * color legend. Text-only controls (no icon glyphs). The render runs server-side
 * and is polled; this component only resets its own loading state in finally.
 */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { RadarFieldKey, RadarProcessing, RadarQuality, RadarReflectivityFloor, RadarWindow } from '../../../types';
import { UseRadarLoop } from './useRadarLoop';
import { Link } from 'react-router-dom';
import { exportAPI } from '../../../services/api';
import { useProjectTeam } from '../../../context/TeamContext';
import { usePersistentState } from '../../../hooks/usePersistentState';
import { apiErrorMessage } from '../../../utils/apiError';
import './radar.css';
import { formatRadarTime, sweepTimeLabel } from './radarTimes';
import { normalizeReflectivityFloor } from './radarReflectivity';

const FIELD_LABELS: Record<RadarFieldKey, string> = {
  reflectivity: 'Reflectivity',
  velocity: 'Velocity',
  cc: 'CC',
  zdr: 'ZDR',
};
const ALL_FIELDS: RadarFieldKey[] = ['reflectivity', 'velocity', 'cc', 'zdr'];
const QUALITY_LABELS: Record<RadarQuality, string> = { preview: 'Preview', analysis: 'Analysis', maximum: 'Maximum' };
const QUALITY_PIXELS: Record<RadarQuality, number> = { preview: 1000, analysis: 4096, maximum: 8192 };

const fmtTime = (iso?: string): string => {
  if (!iso) return '';
  const t = iso.replace('T', ' ').replace('Z', '');
  return `${iso.slice(0, 10)} ${t.slice(11, 19)} UTC`;
};
const fmtDate = (iso?: string | null): string => (iso ? iso.slice(0, 16).replace('T', ' ') + 'Z' : '—');
function WindowNotice({ window }: { window?: RadarWindow }) {
  if (!window?.truncated && !window?.expanded) return null;
  return <div className="radar-warn" role="status">{window.truncated ? 'Radar search was capped to its supported duration. ' : ''}{window.expanded ? 'Radar scan search was expanded to find nearby volumes. ' : ''}{(window.requested_start || window.requested_end) && <span>Requested: {fmtDate(window.requested_start)} → {fmtDate(window.requested_end)}.</span>}</div>;
}

function ProcessingDetails({ label, processing, units = '' }: { label: string; processing?: RadarProcessing; units?: string }) {
  return <section className="radar-processing-note"><strong>{label}</strong><div>{sweepTimeLabel(processing)}</div>
    {processing ? <><div>Elevation: {processing.actual_tilt.toFixed(1)}°{processing.tilt_fallback ? ` (requested ${processing.requested_tilt.toFixed(1)}°)` : ''}</div><div>{processing.mode === 'dealiased' ? 'Dealiased velocity' : processing.mode === 'raw_fallback' ? 'Raw velocity fallback' : 'Raw measured field'}</div>{processing.nyquist_mps != null && <div>Nyquist velocity: {processing.nyquist_mps} m/s</div>}{processing.fallback_reason && <div>{processing.fallback_reason}</div>}
      {processing.native_gate_spacing_m != null && <div>Native gate spacing: {processing.native_gate_spacing_m} m{processing.native_ray_spacing_degrees != null ? ` · rays ${processing.native_ray_spacing_degrees}°` : ''}</div>}
      {processing.render_width_px != null && processing.render_height_px != null && <div>Raster: {processing.render_width_px} × {processing.render_height_px} px</div>}
      {processing.render_meters_per_pixel && <div>Ground pixel size at station: ≈{Number(processing.render_meters_per_pixel.x.toFixed(1))} × {Number(processing.render_meters_per_pixel.y.toFixed(1))} m</div>}
      {processing.projected_meters_per_pixel && <div>Projected pixel size: {Number(processing.projected_meters_per_pixel.x.toFixed(1))} × {Number(processing.projected_meters_per_pixel.y.toFixed(1))} m</div>}
      {processing.value_statistics_scope === 'entire_selected_sweep' && <div>Value statistics cover the entire selected sweep, including areas outside the displayed domain.</div>}
      {processing.native_value_min != null && processing.native_value_max != null && <div>Decoded native values: {Number(processing.native_value_min.toFixed(3))} to {Number(processing.native_value_max.toFixed(3))} {units}</div>}
      {processing.rendered_value_min != null && processing.rendered_value_max != null && <div>Rendered values: {Number(processing.rendered_value_min.toFixed(3))} to {Number(processing.rendered_value_max.toFixed(3))} {units}</div>}
      {processing.out_of_scale_gate_count != null && <div>{processing.out_of_scale_gate_count} of {processing.valid_gate_count ?? 'unknown'} valid sweep gates outside the fixed legend range.</div>}
    </> : <div>Processing details were not recorded.</div>}
  </section>;
}

interface RadarControlsProps {
  radar: UseRadarLoop & { showProduct?: (field: RadarFieldKey) => void };
  projectKey?: string;
  contextCurrent?: boolean;
  selectedSite?: string;
  onSiteChange?: (site: string) => void;
  showStations?: boolean;
  onToggleStations?: () => void;
  selectingSite?: boolean;
  stationNeedsRender?: boolean;
  domainExecuted?: boolean;
  stationSelectionRequest?: number;
}

interface StationLoadIntent { id: number; context: string; options: NonNullable<Parameters<UseRadarLoop['render']>[0]> }

export const RadarControls: React.FC<RadarControlsProps> = ({ radar, projectKey, contextCurrent = true, selectedSite, onSiteChange, showStations = false, onToggleStations, selectingSite = false, stationNeedsRender = false, domainExecuted = true, stationSelectionRequest = 0 }) => {
  const {
    candidates, loop, loops, loading, sitesLoading, rendering, renderSite, progress, error,
    visible, setVisible, field, setField, opacity, setOpacity,
    frameIndex, setFrameIndex, playing, togglePlay, fps, setFps,
    compare, setCompare, compareField, setCompareField, compareSplit, setCompareSplit, displayedFrameIndex, buffering, frameError, showProduct,
    render, reload, activateLoop, legendUrl,
  } = radar;

  const team = useProjectTeam();
  const canRender = domainExecuted && contextCurrent && (!team || (team.isOwner && team.hasLease));
  const [quality, setQuality] = useState<RadarQuality>('analysis');
  const [qualityIntent, setQualityIntent] = useState<string | null>(null);
  const [qualitySelectionRequest, setQualitySelectionRequest] = useState(0);
  const [rebuildFromSource, setRebuildFromSource] = useState(false);
  const [tilt, setTilt] = useState(.5);
  const [site, setSite] = useState('');
  const [renderFields, setRenderFields] = useState<Set<RadarFieldKey>>(() => new Set(ALL_FIELDS));
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const [showBuffering, setShowBuffering] = useState(false);
  const [queuedLoad, setQueuedLoad] = useState<StationLoadIntent | null>(null);
  const [loadPhase, setLoadPhase] = useState<'acquiring' | 'confirming' | 'loading' | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [activeLoadSite, setActiveLoadSite] = useState<string | null>(null);
  const [rechecking, setRechecking] = useState(false);
  const [claiming, setClaiming] = useState(false);
  const loadIntentRef = useRef<StationLoadIntent | null>(null);
  const loadSequence = useRef(0);
  const loadMounted = useRef(true);
  useEffect(() => { loadMounted.current = true; return () => { loadMounted.current = false; loadIntentRef.current = null; }; }, []);
  const [collapsed, setCollapsed] = usePersistentState('tm.ui.radarCollapsed', false);
  const panel = useRef<HTMLDivElement | null>(null);
  const loadCard = useRef<HTMLElement | null>(null);
  const seenStationRequest = useRef(0);
  const revealStationRequest = useRef(0);
  useEffect(() => {
    if (stationSelectionRequest <= 0 || stationSelectionRequest === seenStationRequest.current) return;
    seenStationRequest.current = stationSelectionRequest;
    revealStationRequest.current = stationSelectionRequest;
    setCollapsed(false);
  }, [stationSelectionRequest, setCollapsed]);
  useEffect(() => {
    if (collapsed || selectingSite || !revealStationRequest.current) return;
    const request = revealStationRequest.current;
    const timer = window.setTimeout(() => {
      if (revealStationRequest.current !== request) return;
      revealStationRequest.current = 0;
      (loadCard.current || panel.current)?.scrollIntoView?.({ block: 'nearest', behavior: 'auto' });
    }, 0);
    return () => window.clearTimeout(timer);
  }, [collapsed, selectingSite, stationSelectionRequest, qualitySelectionRequest]);
  useEffect(() => { setQualityIntent(null); }, [loop?.loop_id]);
  const chooseQuality = (next: RadarQuality) => {
    setQuality(next);
    const differs = !!loop && loop.render_px !== QUALITY_PIXELS[next];
    setQualityIntent(differs ? loop?.loop_id || null : null);
    if (differs) {
      revealStationRequest.current = -(qualitySelectionRequest + 1);
      setQualitySelectionRequest((previous) => previous + 1);
    }
  };
  const selected = selectedSite === undefined ? site : selectedSite;
  const showSingleProduct = (next: RadarFieldKey) => {
    if (showProduct) showProduct(next);
    else { setField(next); setCompare(false); }
  };
  const seekPauseRequested = useRef(false);
  useEffect(() => { if (!playing) seekPauseRequested.current = false; }, [playing]);
  const seek = (index: number) => {
    if (playing && !seekPauseRequested.current) { seekPauseRequested.current = true; togglePlay(); }
    setFrameIndex(index);
  };

  // Cached frames often finish within one paint. Keep the feedback row mounted
  // and announce only sustained loading so playback cannot move the sidebar.
  useEffect(() => {
    if (!buffering) { setShowBuffering(false); return; }
    const timer = window.setTimeout(() => setShowBuffering(true), 300);
    return () => window.clearTimeout(timer);
  }, [buffering, loop?.loop_id, field, compare, compareField]);

  // Keep the displayed field valid for the active loop.
  useEffect(() => {
    if (loop && loop.fields.length && !loop.fields.includes(field)) setField(loop.fields[0]);
  }, [loop, field, setField]);

  useEffect(() => { if (compare && loop?.fields.length && compareField === field) { const other = loop.fields.find((item) => item !== field); if (other) setCompareField(other); } }, [compare, loop, field, compareField, setCompareField]);

  const toggleRenderField = (f: RadarFieldKey) => {
    setRenderFields((prev) => {
      const next = new Set(prev);
      if (next.has(f)) next.delete(f); else next.add(f);
      return next.size ? next : new Set([f]); // never empty
    });
  };

  const onExport = async () => {
    if (!projectKey || !loop || exporting) return;
    setExporting(true);
    setExportError(null);
    try {
      await exportAPI.downloadProjectRadar(projectKey, loop.loop_id);
    } catch (e) {
      setExportError(await apiErrorMessage(e, 'Radar export failed. Please try again.'));
    } finally {
      setExporting(false);
    }
  };

  const win = candidates?.window;
  const shownIndex = displayedFrameIndex ?? frameIndex;
  const frame = loop?.frames?.[shownIndex];
  const processing = frame?.processing_by_field?.[field];
  const rightProcessing = compare ? frame?.processing_by_field?.[compareField] : undefined;
  const legend = legendUrl(field);
  const reflectivityShown = field === 'reflectivity' || (compare && compareField === 'reflectivity');
  const reflectivityFloor = normalizeReflectivityFloor(radar.reflectivityFloor);
  const appliedReflectivity = radar.reflectivityDisplay?.loopId === loop?.loop_id && radar.reflectivityDisplay?.frameIndex === shownIndex ? radar.reflectivityDisplay : null;
  const reflectivityCapability = appliedReflectivity || loop?.display_tiles?.weak_echo_filter;
  const reflectivitySupported = !!loop?.display_tiles && reflectivityCapability?.supported === true;
  const reflectivityUnavailable = !loop?.display_tiles ? 'This saved raster cannot apply a display cutoff; showing unfiltered returns.'
    : reflectivityCapability?.unsupported_reason || 'This saved palette does not support a display cutoff; showing unfiltered returns.';
  const reflectivityBadge = (product: RadarFieldKey) => product === 'reflectivity'
    ? <span className="radar-reflectivity-badge">{reflectivitySupported && appliedReflectivity?.supported && appliedReflectivity.floor > 0 ? `Weak-echo cutoff: ${appliedReflectivity.floor} dBZ` : 'Unfiltered'}</span> : null;
  const selectedCode = selected || candidates?.default_site || loop?.site || '';
  const recordedResolution = loop?.render_px ? <span className="radar-recorded-resolution"> · {loop.render_px}px</span> : null;
  const stationChanged = !!loop && !!selectedCode && selectedCode !== loop.site;
  const pendingStation = stationNeedsRender || stationChanged;
  const qualityNeedsRender = !!loop && qualityIntent === loop.loop_id && loop.render_px !== QUALITY_PIXELS[quality];
  const needsRender = !loop || pendingStation || qualityNeedsRender;
  const sweepTime = formatRadarTime(processing?.sweep_start_time);
  const displayTime = sweepTime || formatRadarTime(frame?.time_utc);
  const candidateSites = candidates?.candidates || [];
  const hasStationLocations = candidateSites.some((item) => Number.isFinite(item.lat) && Number.isFinite(item.lon) && Math.abs(item.lat) <= 90 && Math.abs(item.lon) <= 180);
  const checkingStationLocations = !!sitesLoading && !hasStationLocations;
  const extraSites = Array.from(new Set([selected, loop?.site || ''].filter((code) => code && !candidateSites.some((item) => item.icao === code))));
  const ownerEligible = !team || team.isOwner;
  const otherLease = !!team?.state?.lease && !team.hasLease;
  const holder = team?.state?.lease?.actor_name || 'another analyst';
  const domainPath = projectKey ? `/project/${encodeURIComponent(projectKey)}/domain` : '/';
  const loadContext = `${projectKey || ''}:${selectedCode}:${win?.requested_start || ''}:${win?.requested_end || ''}:${win?.start || ''}:${win?.end || ''}:${domainExecuted}:${contextCurrent}`;
  const currentLoadContext = useRef(loadContext);
  currentLoadContext.current = loadContext;
  const loadBusy = rendering || loadPhase !== null;
  const invalidTilt = !Number.isFinite(tilt) || tilt < 0 || tilt > 20;
  const teamError = team?.error;
  const hasSharedLease = !!team?.hasLease;

  const cancelLoad = useCallback((message?: string) => {
    loadIntentRef.current = null;
    setQueuedLoad(null);
    setLoadPhase(null);
    if (message) setLoadError(message);
  }, []);
  useEffect(() => { setLoadError(null); }, [loadContext]);
  // Acquiring access can update context asynchronously. A successful Promise is
  // not permission: wait for the fresh owner/lease props before starting work.
  useEffect(() => {
    if (!queuedLoad || loadIntentRef.current?.id !== queuedLoad.id) return;
    if (queuedLoad.context !== loadContext || !ownerEligible) { cancelLoad(); return; }
    if (loadPhase === 'acquiring') return;
    if (teamError) { cancelLoad(teamError); return; }
    if (!canRender) return;
    loadIntentRef.current = null;
    setQueuedLoad(null);
    setLoadPhase('loading');
    setActiveLoadSite(queuedLoad.options.site || selectedCode || null);
    setRebuildFromSource(false);
    (async () => {
      try { await render(queuedLoad.options); }
      catch (failure) { if (loadMounted.current) setLoadError(await apiErrorMessage(failure, 'Radar could not be loaded. Recheck access and try again.')); }
      finally { if (loadMounted.current) { setLoadPhase(null); setActiveLoadSite(null); } }
    })();
  }, [queuedLoad, loadContext, ownerEligible, loadPhase, canRender, teamError, hasSharedLease, render, selectedCode, cancelLoad]);

  useEffect(() => {
    if (!queuedLoad || loadPhase !== 'confirming' || canRender) return;
    const timer = window.setTimeout(() => {
      if (loadIntentRef.current?.id === queuedLoad.id) cancelLoad('Shared editing was not acquired. Recheck access and try loading again.');
    }, 5000);
    return () => window.clearTimeout(timer);
  }, [queuedLoad, loadPhase, canRender, cancelLoad]);

  const requestLoad = async () => {
    if (loadIntentRef.current || loadBusy || selectingSite || !ownerEligible || !domainExecuted || !contextCurrent || !win?.start || !win?.end || invalidTilt || otherLease) return;
    const intent = { id: ++loadSequence.current, context: loadContext, options: { site: selectedCode || undefined, fields: Array.from(renderFields), quality, tilt, ...(rebuildFromSource ? { force_refresh: true } : {}) } };
    loadIntentRef.current = intent;
    setLoadError(null);
    setQueuedLoad(intent);
    if (!team || team.hasLease) { setLoadPhase('confirming'); return; }
    setLoadPhase('acquiring');
    try {
      await team.acquire();
      if (loadMounted.current && loadIntentRef.current?.id === intent.id && currentLoadContext.current === intent.context) setLoadPhase('confirming');
    } catch (failure) {
      if (loadMounted.current && loadIntentRef.current?.id === intent.id) cancelLoad(await apiErrorMessage(failure, 'Shared editing could not be acquired. Recheck access and try again.'));
    }
  };
  const recheckAccess = async () => {
    if (!team || rechecking) return;
    setRechecking(true); setLoadError(null);
    try { await team.refresh(); }
    catch (failure) { if (loadMounted.current) setLoadError(await apiErrorMessage(failure, 'Editing access could not be checked. Try again.')); }
    finally { if (loadMounted.current) setRechecking(false); }
  };
  const claimProject = async () => {
    if (!team || claiming) return;
    setClaiming(true); setLoadError(null);
    try { await team.claim(); }
    catch (failure) { if (loadMounted.current) setLoadError(await apiErrorMessage(failure, 'Project ownership could not be claimed. Recheck access and try again.')); }
    finally { if (loadMounted.current) setClaiming(false); }
  };
  const loadLabel = selectedCode ? `Load ${selectedCode} radar` : 'Load radar';
  const loadTarget = activeLoadSite || renderSite || selectedCode;
  const loadTargetLabel = loadTarget ? `${loadTarget} radar` : 'radar';
  const progressTotal = Number.isFinite(progress?.total) ? Math.max(0, Math.floor(progress!.total)) : 0;
  const progressCurrent = progressTotal ? Math.min(progressTotal, Math.max(1, (Number.isFinite(progress?.current) ? Math.floor(progress!.current) : 0) + 1)) : 0;
  const busyLabel = loadPhase === 'acquiring' || loadPhase === 'confirming' ? 'Acquiring shared editing…'
    : ['pending', 'queued', 'dispatching'].includes(progress?.status || '') ? `Queued for ${loadTargetLabel}…`
    : progressTotal ? `Loading ${loadTargetLabel} · ${progressCurrent}/${progressTotal}…` : `Preparing ${loadTargetLabel}…`;
  const permissionNote = !domainExecuted ? 'Execute the domain before loading radar.' : !contextCurrent ? 'Reload the shared domain context before loading radar.' : !ownerEligible ? `${team?.state?.owner_name || 'The project owner'} must load radar for this project.` : otherLease ? `Shared editing is held by ${holder}. Recheck access after they finish.` : !team?.hasLease && team ? 'Shared editing will be acquired before loading.' : null;
  const renderButton = <button type="button" className={needsRender ? 'radar-render-btn' : 'radar-btn radar-secondary-render'} onClick={requestLoad} disabled={loadBusy || selectingSite || !ownerEligible || !domainExecuted || !contextCurrent || otherLease || !win?.start || !win?.end || invalidTilt}>
    {loadBusy ? busyLabel : needsRender ? loadLabel : 'Render radar loop'}
  </button>;

  return <div className="sidebar-section radar-controls" ref={panel}>
    <h3 className="sidebar-title sidebar-title-toggle" onClick={() => setCollapsed(!collapsed)}>Radar (post-event)<span className="toggle-arrow">{collapsed ? '▸' : '▾'}</span></h3>
    {compare && <div className="radar-mode-notice" role="status" aria-label="Radar comparison mode">
      <div><strong>Comparison mode</strong><span>Left: {FIELD_LABELS[field]} · Right: {FIELD_LABELS[compareField]}</span></div>
      <button type="button" className="radar-single-product-btn" onClick={() => showSingleProduct(field)}>Single product</button>
    </div>}
    {!collapsed && <>
      <label className="radar-field"><span className="radar-label">Radar station</span>
        <select className="radar-select" aria-label="Radar station" value={selected} onChange={(event) => { if (onSiteChange) onSiteChange(event.target.value); else setSite(event.target.value); }} disabled={rendering}>
          <option value="">Auto</option>
          {candidateSites.map((item) => <option key={item.icao} value={item.icao} disabled={item.has_data === false} title={item.has_data === false ? 'No archived scans in this event window' : undefined}>{item.icao}</option>)}
          {extraSites.map((code) => <option key={code} value={code}>{code}</option>)}
        </select>
      </label>
      <div className="radar-station-status">{loop && !pendingStation ? <span>Loaded <strong>{loop.site}</strong>{recordedResolution}</span> : <><span>Selected <strong>{selectedCode || 'Auto'}</strong></span><span>Displayed <strong>{loop?.site || 'None'}</strong>{recordedResolution}</span></>}</div>
      {(needsRender || loadBusy || loadError) && <section className="radar-load-card" aria-label="Load selected radar" ref={loadCard}>
        <strong>{selectedCode ? `Load ${selectedCode} radar for this event` : 'Load radar for this event'}</strong>
        {qualityNeedsRender && <p>Saved: {loop?.render_px ? `${loop.render_px} px` : 'resolution not recorded'}; requested: {QUALITY_PIXELS[quality]} px. Load to apply the new quality.</p>}
        {loop && pendingStation && !stationChanged && <p>This saved loop uses a different area or event window.</p>}
        {loop && <p>Currently displayed: {loop.site}. It stays visible while the selected radar loads.</p>}
        {selectingSite ? <p role="status">Checking saved radar for {selectedCode || 'the selected station'}…</p> : team?.state && team.state.owner_id === null ? <><p>This project has no owner. Claim it explicitly before loading radar.</p><button className="radar-btn" type="button" onClick={claimProject} disabled={claiming}>{claiming ? 'Claiming project…' : 'Claim unassigned project'}</button></> : !domainExecuted ? <><p>Execute this domain before loading archived radar.</p><Link to={domainPath}>Open Domain Selection</Link></> : !contextCurrent ? <><p>Review and reload the shared domain context before loading radar.</p><Link to={domainPath}>Review Domain Selection</Link></> : !win?.start || !win?.end ? <><p>Set a bounded historical event window before loading radar.</p><Link to={domainPath}>Set the event window</Link></> : team?.loading ? <p role="status">Checking project editing access…</p> : !ownerEligible ? <><p>{team?.state?.owner_name || 'The project owner'} must load radar for this project. Saved loops remain available.</p><Link to="/team">View project ownership</Link></> : otherLease && !loadBusy ? <><p>Shared editing is held by {holder}. Ask them to finish, then recheck access.</p><button className="radar-btn" type="button" onClick={recheckAccess} disabled={rechecking}>{rechecking ? 'Checking access…' : 'Recheck editing access'}</button></> : <><div role="status" aria-live="polite">{renderButton}</div>{permissionNote && <p>{permissionNote}</p>}</>}
        {invalidTilt && <p role="alert">Set elevation between 0° and 20° in Render settings.</p>}
        {(loadError || teamError) && <p className="radar-warn" role="alert">{loadError || teamError}</p>}
        {loadError && ownerEligible && team && !otherLease && <button className="radar-btn" type="button" onClick={recheckAccess} disabled={rechecking}>Recheck editing access</button>}
      </section>}
      <button type="button" className="radar-btn radar-stations-btn" aria-pressed={showStations} aria-busy={checkingStationLocations} onClick={onToggleStations} disabled={!onToggleStations || (!showStations && !hasStationLocations)}>{showStations ? 'Hide radar stations' : 'Show radar stations'}</button>
      <div className="radar-station-availability" role="status" aria-label="Radar station availability" aria-live="polite">{checkingStationLocations ? 'Checking station locations…' : !hasStationLocations ? error ? 'Station locations unavailable.' : 'No station locations were returned.' : null}</div>
      {error && <div className="radar-error" role="alert">{error}</div>}
      {exportError && <div className="radar-error" role="alert">{exportError}</div>}
      {(loop || frameError) && <div className="radar-frame-status" role="status" aria-label="Radar frame status" aria-live="polite" aria-atomic="true">{frameError ? <span className="radar-warn">{frameError}</span> : buffering && showBuffering ? <span>Loading frame {frameIndex + 1}…</span> : null}</div>}
      {loop && loop.frames.length > 0 && <div className="radar-player">
        <div className="radar-playback-options"><label className="radar-toggle"><input type="checkbox" checked={visible} onChange={(event) => setVisible(event.target.checked)} />Show on map</label>
          <label className="radar-speed">Speed<select className="radar-select" aria-label="Radar playback speed" value={fps} onChange={(event) => setFps(Number(event.target.value))}>{[1,2,3,5,8].map((value) => <option key={value} value={value}>{value} fps</option>)}</select></label>
        </div>
        <div className="radar-chips radar-display-fields" aria-label="Displayed radar product">{loop.fields.map((item) => <button key={item} type="button" className={`radar-chip ${field === item ? 'on' : ''}`} aria-pressed={field === item} onClick={() => showSingleProduct(item)}>{FIELD_LABELS[item]}</button>)}</div>
        <div className="radar-transport"><button type="button" className="radar-btn" onClick={() => seek(Math.max(0, frameIndex - 1))}>Prev</button><button type="button" className="radar-btn radar-play" onClick={togglePlay}>{playing ? 'Pause' : 'Play'}</button><button type="button" className="radar-btn" onClick={() => seek(Math.min(loop.frames.length - 1, frameIndex + 1))}>Next</button></div>
        <input type="range" className="radar-scrub" aria-label="Radar frame" min={0} max={Math.max(0, loop.frames.length - 1)} value={frameIndex} onChange={(event) => seek(Number(event.target.value))} />
        <div className="radar-frame-time" aria-label="Displayed radar time"><span>{sweepTime ? 'Sweep' : 'Volume'}: {displayTime || 'Time not recorded'}</span><span className="radar-frame-count" aria-label={`Frame ${shownIndex + 1} of ${loop.frames.length}`}>{String(shownIndex + 1).padStart(String(loop.frames.length).length, '0')}/{loop.frames.length}</span></div>
        {!sweepTime && <p className="radar-material-warning" role="status">Sweep time is unavailable{displayTime ? '; volume start is shown.' : '.'}</p>}
        {[{ label: FIELD_LABELS[field], value: processing }, ...(compare ? [{ label: FIELD_LABELS[compareField], value: rightProcessing }] : [])].map(({ label, value }) => <React.Fragment key={label}>{value?.mode === 'raw_fallback' && <p className="radar-material-warning" role="status">{label}: raw velocity fallback. See Radar details.</p>}{value?.tilt_fallback && <p className="radar-material-warning" role="status">{label}: nearest available elevation {value.actual_tilt.toFixed(1)}° (requested {value.requested_tilt.toFixed(1)}°).</p>}</React.Fragment>)}
        {(loop.incomplete || loop.truncated || loop.window?.truncated || loop.window?.expanded) && <p className="radar-material-warning" role="status">{loop.incomplete ? 'Some source volumes could not be rendered.' : loop.window?.expanded ? 'The saved loop uses an expanded search window.' : 'Saved radar coverage is limited.'} See Radar details.</p>}
        <div className="radar-row"><label className="radar-label" htmlFor="radar-opacity">Opacity</label><input id="radar-opacity" aria-label="Radar opacity" type="range" className="radar-scrub" min={0} max={1} step={.05} value={opacity} onChange={(event) => setOpacity(Number(event.target.value))} /></div>
        {reflectivityShown && <div className="radar-reflectivity-control"><label className="radar-field"><span className="radar-label">Minimum reflectivity</span><select className="radar-select" aria-label="Minimum reflectivity" value={reflectivityFloor} disabled={!reflectivitySupported || !radar.setReflectivityFloor} onChange={(event) => radar.setReflectivityFloor?.(Number(event.target.value) as RadarReflectivityFloor)}>{[0,10,15,20].map((value) => <option key={value} value={value} disabled={value !== 0 && reflectivitySupported && !reflectivityCapability?.options?.includes(value)}>{value === 0 ? 'Off — all returns' : `${value} dBZ`}</option>)}</select></label><p className="radar-help">Hides weak echoes and some light precipitation. Off restores all returns.</p>{!reflectivitySupported && <p className="radar-help" role="note">{reflectivityUnavailable}</p>}</div>}
        {legend && <div className="radar-legend"><img src={legend} alt={`${FIELD_LABELS[field]} legend`} /><span className="radar-muted">{loop.field_meta?.[field]?.label || FIELD_LABELS[field]}{loop.field_meta?.[field]?.units ? ` (${loop.field_meta[field]!.units})` : ''}</span>{reflectivityBadge(field)}</div>}
        {loop.fields.length > 1 && <details className="radar-disclosure radar-comparison-details" open={!!compare}><summary>Product comparison{compare ? ' · active' : ''}</summary><div className="radar-compare"><label><input type="checkbox" checked={!!compare} onChange={(event) => setCompare(event.target.checked)} />Compare products</label>{compare && <>
          <label>Left product<select className="radar-select" aria-label="Radar comparison left product" value={field} onChange={(event) => setField(event.target.value as RadarFieldKey)}>{loop.fields.map((item) => <option key={item} value={item}>{FIELD_LABELS[item]}</option>)}</select></label>
          <label>Right product<select className="radar-select" aria-label="Radar comparison product" value={compareField} onChange={(event) => setCompareField(event.target.value as RadarFieldKey)}>{loop.fields.filter((item) => item !== field).map((item) => <option key={item} value={item}>{FIELD_LABELS[item]}</option>)}</select></label>
          <label>Comparison split<input aria-label="Radar comparison split" type="range" min="0" max="100" value={compareSplit ?? 50} onChange={(event) => setCompareSplit(Number(event.target.value))} /></label>
          <p className="radar-comparison-time">Right {formatRadarTime(rightProcessing?.sweep_start_time) ? 'sweep' : 'volume'}: {formatRadarTime(rightProcessing?.sweep_start_time) || formatRadarTime(frame?.time_utc) || 'Time not recorded'}</p>
          {!formatRadarTime(rightProcessing?.sweep_start_time) && <p className="radar-material-warning">Right sweep time was not recorded.</p>}
          {legendUrl(compareField) && <div className="radar-legend"><img src={legendUrl(compareField)!} alt={`${FIELD_LABELS[compareField]} right comparison legend`} /><span>{loop.field_meta?.[compareField]?.label || FIELD_LABELS[compareField]}{loop.field_meta?.[compareField]?.units ? ` (${loop.field_meta[compareField]!.units})` : ''}</span>{reflectivityBadge(compareField)}</div>}
        </>}</div></details>}
      </div>}
      <details className="radar-disclosure radar-render-settings"><summary>Render settings</summary>
        <div className="radar-window">Render window: {fmtDate(win?.start)} → {fmtDate(win?.end)}</div><WindowNotice window={win} />
        <label className="radar-rebuild-choice"><input type="checkbox" checked={rebuildFromSource} onChange={(event) => setRebuildFromSource(event.target.checked)} disabled={loadBusy} aria-describedby="radar-rebuild-help" />Rebuild from source</label>
        <p className="radar-help" id="radar-rebuild-help">Normally saved renders are reused. Enable only to fetch/process again. This choice clears when loading starts.</p>
        <div className="radar-field radar-render-fields"><span className="radar-label">Render fields</span><div className="radar-chips">{ALL_FIELDS.map((item) => <button key={item} type="button" className={`radar-chip ${renderFields.has(item) ? 'on' : ''}`} aria-pressed={renderFields.has(item)} onClick={() => toggleRenderField(item)} disabled={loadBusy}>{FIELD_LABELS[item]}</button>)}</div></div>
        <div className="radar-settings-grid"><label className="radar-field"><span className="radar-label">Quality</span><select className="radar-select" aria-label="Radar render quality" value={quality} onChange={(event) => chooseQuality(event.target.value as RadarQuality)} disabled={loadBusy}><option value="preview">Preview · 1000 px</option><option value="analysis">Analysis · 4096 px</option><option value="maximum">Maximum · 8192 px (slower/larger)</option></select></label><label className="radar-field"><span className="radar-label">Elevation (degrees)</span><input className="radar-input" aria-label="Radar requested elevation" type="number" min="0" max="20" step="0.1" value={tilt} onChange={(event) => setTilt(Number(event.target.value))} disabled={loadBusy} /></label></div>
        {quality === 'maximum' && <p className="radar-help">Maximum is slower and produces larger files. It uses the configured server frame limit; omitted and failed volumes are recorded in Radar details.</p>}
        {!needsRender && !loadBusy && !loadError && <>{renderButton}{permissionNote && <p className="radar-help">{permissionNote}</p>}</>}
      </details>
      {loop && <details className="radar-disclosure radar-details"><summary>Radar details</summary>
        {reflectivityShown && <p className="radar-help">The reflectivity cutoff changes display tiles only. Coarse legacy color bins can retain boundary returns; source PNGs and exports stay unfiltered.</p>}
        <div className="radar-window">Volume start: {fmtTime(frame?.time_utc) || 'Not recorded'}</div>
        <div className="radar-window">Saved loop window: {fmtDate(loop.window?.start)} → {fmtDate(loop.window?.end)}</div><WindowNotice window={loop.window} />
        <dl className="radar-details-list"><dt>Station</dt><dd>{loop.site}</dd><dt>Quality</dt><dd>{loop.quality ? QUALITY_LABELS[loop.quality] || 'Not recorded' : 'Not recorded'}{loop.render_px ? ` · ${loop.render_px} px` : ''}</dd>{loop.frames_available != null && <><dt>Volumes</dt><dd>{loop.frame_count ?? loop.frames.length} rendered / {loop.frames_available} available</dd></>}{(loop.frames_attempted != null || loop.frames_failed != null) && <><dt>Attempts</dt><dd>{loop.frames_attempted ?? 'Not recorded'} attempted · {loop.frames_failed ?? 'Not recorded'} failed</dd></>}{loop.frame_limit && <><dt>Frame limit</dt><dd>{loop.frame_limit.effective} effective / {loop.frame_limit.requested} requested{loop.frame_limit.quality_cap != null ? ` · quality cap ${loop.frame_limit.quality_cap}` : ''}</dd></>}<dt>Requested elevation</dt><dd>{Number.isFinite(loop.tilt) ? `${loop.tilt}°` : 'Not recorded'}</dd><dt>Source</dt><dd>{loop.source?.product || 'Archived NEXRAD Level II'}</dd>{loop.source?.bucket && <><dt>Archive</dt><dd>{loop.source.bucket}</dd></>}<dt>Loop</dt><dd>{loop.loop_id}</dd></dl>
        <ProcessingDetails label={`${FIELD_LABELS[field]}${compare ? ' · left' : ''}`} processing={processing} units={loop.field_meta?.[field]?.units} />{compare && <ProcessingDetails label={`${FIELD_LABELS[compareField]} · right`} processing={rightProcessing} units={loop.field_meta?.[compareField]?.units} />}
        {loop.source?.keys?.length > 0 && <details className="radar-source-volumes"><summary>Source volumes ({loop.source.keys.length})</summary><ul>{loop.source.keys.map((key) => <li key={key}>{key}</li>)}</ul></details>}
        {loop.truncated && <p className="radar-muted">{loop.frames_available != null && loop.frames_attempted != null && loop.frames_available > loop.frames_attempted ? `${loop.frames_available - loop.frames_attempted} available volumes were not attempted.` : 'This saved loop was marked truncated.'}</p>}{loop.incomplete && <p className="radar-muted">Some attempted volumes were unusable; inspect the attempted and failed counts above.</p>}{loop.rendering?.extent_cropped && <p className="radar-muted">Raster bounds trim empty space outside the station’s full coverage; the original domain is retained.</p>}<p className="radar-muted">Larger rasters do not change native radar sampling.</p>
      </details>}
      <details className="radar-disclosure radar-saved-evidence"><summary>Saved loops &amp; export{loops.length ? ` (${loops.length})` : ''}</summary>
        <button type="button" className="radar-btn radar-refresh-btn" onClick={reload} disabled={loading}>Refresh saved loops</button>
        {loops.length > 0 && <label className="radar-field radar-saved-loop"><span className="radar-label">Open saved radar loop</span><select className="radar-select" aria-label="Open saved radar loop" value={loop?.loop_id || ''} onChange={(event) => { if (event.target.value) activateLoop(event.target.value); }}><option value="">Choose saved evidence</option>{loops.slice().reverse().map((item) => <option key={item.loop_id} value={item.loop_id}>{item.site} · {fmtDate(item.created_at)} · {item.frame_count} frames</option>)}</select></label>}
        {loop && loop.frames.length > 0 && <button type="button" className="radar-btn radar-export-btn" onClick={onExport} disabled={exporting || !projectKey}>{exporting ? 'Exporting…' : 'Export radar loop'}</button>}
      </details>
      {!loop && !rendering && !loading && <p className="radar-empty">No saved loop is open for this station.</p>}
    </>}
  </div>;
};
