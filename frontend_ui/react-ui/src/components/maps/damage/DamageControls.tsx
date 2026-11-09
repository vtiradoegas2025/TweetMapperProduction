/**
 * DamageControls — the "Damage (DAT)" sidebar section in the Deployment Map.
 *
 * Sync button (+ optional stormdate window), snapshot status / new-data hint,
 * per-layer visibility toggles, and the EF legend doubling as an EF filter.
 * Pure presentation over the useDamageData hook. No emojis (project style).
 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { DamageDiff, DamageLayerName } from '../../../types';
import { EF_LEGEND } from './efScale';
import { UseDamageData } from './useDamageData';
import { damageAPI, exportAPI } from '../../../services/api';
import { DamageFeatureTable } from './DamageFeatureTable';
import { usePersistentState } from '../../../hooks/usePersistentState';
import { useProjectTeam } from '../../../context/TeamContext';
import { apiErrorMessage } from '../../../utils/apiError';
import './DamageControls.css';
import { datCalendarWindow } from './damageCalendar';

interface DamageControlsProps {
  damage: UseDamageData;
  projectKey?: string;
  onFlyTo?: (lat: number, lon: number, objectId?: number) => void;
  displayedPoints?: GeoJSON.Feature[];
  contextCurrent?: boolean;
}

const LAYER_ROWS: Array<{ key: DamageLayerName; label: string }> = [
  { key: 'points', label: 'Points' },
  { key: 'lines', label: 'Paths' },
  { key: 'polygons', label: 'Areas' },
];

function ComparisonWarnings({ comparison }: { comparison: DamageDiff }) {
  const warnings = comparison.comparison_warnings || [];
  if (comparison.complete !== false && !warnings.length && !comparison.details_truncated) return null;
  return <div role="alert" className="dat-msg dat-error">{comparison.complete === false && <p>This comparison is incomplete. Missing records or photos are not definitive additions or removals.</p>}{warnings.length > 0 && <ul>{warnings.map((warning) => <li key={warning}>{warning}</li>)}</ul>}{comparison.details_truncated && <p>Some individual change details were omitted from this comparison.</p>}</div>;
}
function snapshotBound(value?: string | null): string {
  if (!value) return 'not recorded';
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? `${date.toISOString().slice(0,19).replace('T',' ')} UTC` : 'not recorded';
}

export const DamageControls: React.FC<DamageControlsProps> = ({ damage, projectKey, onFlyTo, displayedPoints, contextCurrent = true }) => {
  const {
    snapshot, status, snapshots, syncing, error,
    visibility, setLayerVisible, opacity, setOpacity, timeMax, setTimeMax, selectedOids, clearSelection, efEnabled, toggleEf, setAllEf, sync,
    autoRefresh, setAutoRefresh, pinnedSnapshotId, loadSnapshot, filters, setFilter,
  } = damage;
  const team = useProjectTeam();
  const canSync = contextCurrent && (!team || (team.isOwner && team.hasLease));
  const [includeHidden, setIncludeHidden] = useState(false);
  const [compareFrom, setCompareFrom] = useState('');
  const [comparison, setComparison] = useState<DamageDiff | null>(null);
  const [compareError, setCompareError] = useState<string | null>(null);
  const [comparing, setComparing] = useState(false);
  const [start, setStart] = useState('');
  const [end, setEnd] = useState('');
  const [windowError, setWindowError] = useState<string | null>(null);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const [collapsed, setCollapsed] = usePersistentState('tm.ui.datCollapsed', false);
  const comparisonContext = `${projectKey || ''}:${compareFrom}:${snapshot?.snapshot_id || ''}`;
  const activeComparison = useRef(comparisonContext); activeComparison.current = comparisonContext;
  const comparisonGeneration = useRef(0);
  useEffect(() => {
    comparisonGeneration.current += 1;
    setComparison(null); setCompareError(null); setComparing(false);
    if (compareFrom === snapshot?.snapshot_id) setCompareFrom('');
    return () => { comparisonGeneration.current += 1; };
  }, [comparisonContext, compareFrom, snapshot?.snapshot_id]);

  const compareSnapshots = async () => {
    if (!projectKey || !snapshot || !compareFrom || compareFrom === snapshot.snapshot_id) return;
    const context = comparisonContext;
    const generation = ++comparisonGeneration.current;
    const current = () => generation === comparisonGeneration.current && context === activeComparison.current;
    setComparing(true); setCompareError(null); setComparison(null);
    try {
      const response = await damageAPI.diff(projectKey, compareFrom, snapshot.snapshot_id);
      if (current()) setComparison(response.data.diff);
    } catch (failure) {
      const message = await apiErrorMessage(failure, 'The snapshot comparison could not be loaded.');
      if (current()) setCompareError(message);
    } finally { if (current()) setComparing(false); }
  };

  const handleExport = async (includeAttachmentBinaries = false) => {
    if (!projectKey || exporting) return;
    setExporting(true);
    setExportError(null);
    try {
      await exportAPI.downloadProjectDamage(projectKey, pinnedSnapshotId, {
        include_attachment_binaries: includeAttachmentBinaries,
      });
    } catch (e) {
      setExportError(await apiErrorMessage(e, 'Damage export failed. Please try again.'));
    } finally {
      setExporting(false);
    }
  };

  const shownPoints = displayedPoints || snapshot?.layers?.points?.features || [];
  const visibleIds = new Set(shownPoints.map((feature) => Number(feature.properties?.objectid)));
  const hiddenSelected = Array.from(selectedOids).filter((id) => !visibleIds.has(id)).length;
  const exportSelectedPoints = () => {
    const feats = (snapshot?.layers?.points?.features || []).filter(
      (f) => selectedOids.has(Number((f.properties as any)?.objectid)) && (includeHidden || visibleIds.has(Number((f.properties as any)?.objectid)))
    );
    const blob = new Blob([JSON.stringify({ type: 'FeatureCollection', features: feats }, null, 2)], {
      type: 'application/geo+json',
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'dat_selected_points.geojson';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  };

  const counts = snapshot?.metadata?.counts || {};
  const layerCount = (k: DamageLayerName): number =>
    counts[k] ?? snapshot?.layers?.[k]?.features?.length ?? 0;

  const syncedAt = snapshot?.metadata?.created_at
    ? new Date(snapshot.metadata.created_at).toLocaleString()
    : null;

  // Storm-date bounds across the snapshot's points, for the temporal scrub.
  const stormBounds = useMemo(() => {
    let min = Infinity;
    let max = -Infinity;
    for (const f of snapshot?.layers?.points?.features || []) {
      const sd = (f.properties as any)?.stormdate;
      if (typeof sd === 'number') {
        if (sd < min) min = sd;
        if (sd > max) max = sd;
      }
    }
    return isFinite(min) && isFinite(max) && max > min ? { min, max } : null;
  }, [snapshot]);

  const wfoOptions = useMemo(() => Array.from(new Set(
    Object.values(snapshot?.layers || {}).flatMap((fc) =>
      (fc?.features || []).map((f) => String((f.properties as any)?.wfo || '').trim().toUpperCase()).filter(Boolean)
    )
  )).sort(), [snapshot]);

  const truncatedLayers = Object.entries(snapshot?.metadata?.truncated || {})
    .filter(([, truncated]) => truncated)
    .map(([name]) => name);

  return (
    <div className="sidebar-section dat-controls">
      <h3
        className="sidebar-title sidebar-title-toggle"
        onClick={() => setCollapsed(!collapsed)}
      >
        Damage (DAT)
        <span className="toggle-arrow">{collapsed ? '▸' : '▾'}</span>
      </h3>

      {!collapsed && (
        <>
      <div className="dat-sync-row">
        <div className="dat-date-inputs">
          <label><span>From (UTC date)</span><input type="date" value={start} onChange={(e) => { setStart(e.target.value); setWindowError(null); }} /></label>
          <label><span>Through (UTC date)</span><input type="date" value={end} onChange={(e) => { setEnd(e.target.value); setWindowError(null); }} /></label>
        </div>
        <button
          className="btn-primary dat-sync-btn"
          onClick={() => { try { const window = datCalendarWindow(start,end); setWindowError(null); sync(window); } catch (failure) { setWindowError((failure as Error).message); } }}
          disabled={syncing || !canSync}
        >
          {syncing ? 'Syncing...' : (snapshot ? 'Re-sync DAT' : 'Sync DAT')}
        </button>
      </div>
      {windowError && <div className="dat-msg dat-error" role="alert">{windowError}</div>}

      <label className="filter-checkbox dat-auto">
        <input type="checkbox" checked={autoRefresh} disabled={!canSync} onChange={(e) => setAutoRefresh(e.target.checked)} />
        Auto-refresh when new data arrives
      </label>

      {!contextCurrent ? <p className="workspace-muted">Reload or recheck the shared domain context before requesting new DAT data. Saved snapshots remain available.</p> : !canSync && <p className="workspace-muted">New DAT downloads require the project owner’s shared editing session. You can review and export saved snapshots.</p>}
      {status?.checking && <div className="dat-msg" role="status">Checking NOAA updates… the saved snapshot stays visible.</div>}
      {error && <div className="dat-msg dat-error">{error}</div>}
      {exportError && <div className="dat-msg dat-error" role="alert">{exportError}</div>}
      {!error && !status?.checking && status?.available === false && (
        <div className="dat-msg dat-error">NOAA update check is unavailable. Showing the unchanged saved snapshot.</div>
      )}
      {!error && syncing && <div className="dat-msg">Pulling NOAA damage data...</div>}
      {!syncing && !snapshot && (
        <div className="dat-msg dat-empty">No DAT data yet. Sync to load surveyed damage for this domain.</div>
      )}

      {!snapshot && snapshots.length > 0 && <label className="dat-snapshot-select">Open saved snapshot
        <select aria-label="Open saved DAT snapshot" value="" onChange={(event) => { if (event.target.value) loadSnapshot(event.target.value); }}>
          <option value="">Choose saved evidence</option>{snapshots.slice().reverse().map((item) => <option key={item.snapshot_id} value={item.snapshot_id}>{item.created_at ? new Date(item.created_at).toLocaleString() : item.snapshot_id} ({item.total ?? 0})</option>)}
        </select><span className="dat-pinned-note">Opens only in your personal view</span>
      </label>}

      {snapshot && (
        <>
          <div className="dat-status">
            {syncedAt && <div className="dat-synced">Synced {syncedAt}</div>}
            <div className="dat-counts">
              {layerCount('points')} points · {layerCount('lines')} paths · {layerCount('polygons')} areas
            </div>
            <div className="dat-synced">Saved DAT storm-date window: {snapshotBound(snapshot.metadata?.window?.start)} → {snapshotBound(snapshot.metadata?.window?.end)}</div>
            {truncatedLayers.length > 0 && (
              <div className="dat-msg dat-error">
                NOAA results hit the safety cap for {truncatedLayers.join(', ')}; this snapshot is incomplete.
              </div>
            )}
            {status?.has_new && (
              <div className="dat-new">
                {status.total_new || 0} new · {status.total_updated || 0} changed · {status.total_removed || 0} removed · {status.total_attachment_changed || 0} photo metadata changes available. Re-sync to update your view.
              </div>
            )}
          </div>

          <div className="dat-attribute-filters">
            <label>
              WFO
              <select value={filters.wfo} onChange={(e) => setFilter('wfo', e.target.value)}>
                <option value="">All offices</option>
                {wfoOptions.map((wfo) => <option key={wfo} value={wfo}>{wfo}</option>)}
              </select>
            </label>
            <label>
              Damage type
              <input
                type="search"
                value={filters.damageType}
                onChange={(e) => setFilter('damageType', e.target.value)}
                placeholder="e.g. roof, tree"
              />
            </label>
            <label className="filter-checkbox">
              <input type="checkbox" checked={filters.qcOnly} onChange={(e) => setFilter('qcOnly', e.target.checked)} />
              QC reviewed only
            </label>
            <label className="filter-checkbox">
              <input type="checkbox" checked={filters.hasPhoto} onChange={(e) => setFilter('hasPhoto', e.target.checked)} />
              Points with photos only
            </label>
          </div>

          {snapshots.length > 1 && (
            <div className="dat-snapshot-select">
              <label>
                Viewing
                <select
                  value={pinnedSnapshotId || snapshot.snapshot_id}
                  onChange={(e) => loadSnapshot(e.target.value)}
                >
                  {snapshots.slice().reverse().map((s) => (
                    <option key={s.snapshot_id} value={s.snapshot_id}>
                      {s.created_at ? new Date(s.created_at).toLocaleString() : s.snapshot_id} ({s.total ?? 0})
                    </option>
                  ))}
                </select>
              </label>
              <span className="dat-pinned-note">Pinned in this browser</span>
            </div>
          )}

          <div className="dat-layer-toggles">
            {LAYER_ROWS.map(({ key, label }) => (
              <div key={key} className="dat-layer-row">
                <label className="filter-checkbox">
                  <input
                    type="checkbox"
                    checked={visibility[key]}
                    onChange={(e) => setLayerVisible(key, e.target.checked)}
                  />
                  {label} <span className="dat-layer-count">({layerCount(key)})</span>
                </label>
                <input
                  className="dat-opacity"
                  type="range"
                  min={0}
                  max={1}
                  step={0.05}
                  value={opacity[key]}
                  onChange={(e) => setOpacity(key, parseFloat(e.target.value))}
                  title={`${label} opacity`}
                  disabled={!visibility[key]}
                />
              </div>
            ))}
          </div>

          <div className="dat-ef">
            <div className="dat-ef-head">
              <span>EF scale</span>
              <span className="dat-ef-actions">
                <button className="dat-link" onClick={() => setAllEf(true)}>All</button>
                <button className="dat-link" onClick={() => setAllEf(false)}>None</button>
              </span>
            </div>
            <div className="dat-ef-chips">
              {EF_LEGEND.map(({ bucket, color }) => {
                const on = efEnabled.has(bucket);
                return (
                  <button
                    key={bucket}
                    type="button"
                    className={`dat-ef-chip${on ? '' : ' off'}`}
                    onClick={() => toggleEf(bucket)}
                    title={on ? `Hide ${bucket}` : `Show ${bucket}`}
                  >
                    <span className="dat-ef-swatch" style={{ backgroundColor: color }} />
                    {bucket}
                  </button>
                );
              })}
            </div>
          </div>

          {stormBounds && (
            <div className="dat-time">
              <div className="dat-time-head">
                <span>Show through</span>
                <span className="dat-time-value">
                  {new Date(timeMax ?? stormBounds.max).toLocaleDateString()}
                  {timeMax != null && (
                    <button className="dat-link dat-time-reset" onClick={() => setTimeMax(null)}>all</button>
                  )}
                </span>
              </div>
              <input
                type="range"
                min={stormBounds.min}
                max={stormBounds.max}
                step={86400000}
                value={timeMax ?? stormBounds.max}
                onChange={(e) => {
                  const v = parseInt(e.target.value, 10);
                  setTimeMax(v >= stormBounds.max ? null : v);
                }}
              />
            </div>
          )}

          {snapshots.length > 1 && <details className="dat-comparison"><summary>Compare saved snapshots</summary><label>Compare from<select aria-label="Compare DAT from snapshot" value={compareFrom} onChange={(event) => setCompareFrom(event.target.value)}><option value="">Choose an earlier snapshot</option>{snapshots.filter((item) => item.snapshot_id !== snapshot.snapshot_id).map((item) => <option key={item.snapshot_id} value={item.snapshot_id}>{item.created_at ? new Date(item.created_at).toLocaleString() : item.snapshot_id}</option>)}</select></label><button disabled={!compareFrom || comparing} onClick={compareSnapshots}>{comparing ? 'Comparing…' : 'Compare with current snapshot'}</button>{compareError && <p className="dat-msg dat-error" role="alert">{compareError}</p>}{comparison && <div className="dat-diff-results"><ComparisonWarnings comparison={comparison} /><p>{Object.values(comparison.layers).reduce((sum,item) => sum + item.added.length,0)} added · {Object.values(comparison.layers).reduce((sum,item) => sum + item.updated.length,0)} changed · {Object.values(comparison.layers).reduce((sum,item) => sum + item.removed.length,0)} removed · {comparison.attachment_updated?.length || 0} points with changed photos</p>{Object.entries(comparison.details || {}).flatMap(([layer, rows]) => Object.entries(rows).map(([id, detail]) => <details key={`${layer}:${id}`}><summary>{layer} #{id} · {detail.geometry_changed ? 'geometry, ' : ''}{detail.changed_fields.join(', ') || 'photo metadata'}</summary>{Object.entries(detail.properties || {}).map(([field, values]) => <p key={field}>{field}: {String(values.before ?? '—')} → {String(values.after ?? '—')}</p>)}</details>))}{Object.entries(comparison.attachment_changes || {}).map(([id, changes]) => <details key={`photos:${id}`}><summary>Point #{id} · photo metadata</summary><p>Added: {changes.added.join(', ') || 'none'}</p><p>Changed: {changes.updated.join(', ') || 'none'}</p><p>Removed: {changes.removed.join(', ') || 'none'}</p></details>)}
            <button onClick={() => { const url = URL.createObjectURL(new Blob([JSON.stringify(comparison,null,2)],{type:'application/json'})); const link = document.createElement('a'); link.href = url; link.download = 'dat_snapshot_comparison.json'; document.body.appendChild(link); link.click(); link.remove(); URL.revokeObjectURL(url); }}>Download comparison JSON</button>
            {comparison.details_truncated && <p>Detailed changes were capped. Export the snapshots to inspect the remaining stored records.</p>}</div>}</details>}

          <DamageFeatureTable
            points={shownPoints}
            onFlyTo={onFlyTo}
          />

          {selectedOids.size > 0 && (
            <div className="dat-selection">
              <span>{selectedOids.size} point{selectedOids.size === 1 ? '' : 's'} selected{hiddenSelected ? ` · ${hiddenSelected} hidden by filters` : ''}</span>
              {hiddenSelected > 0 && <label className="filter-checkbox"><input type="checkbox" checked={includeHidden} onChange={(event) => setIncludeHidden(event.target.checked)} />Include selected hidden points in export</label>}
              <span className="dat-selection-actions">
                <button className="dat-link" disabled={!includeHidden && hiddenSelected === selectedOids.size} onClick={exportSelectedPoints}>Export selected</button>
                <button className="dat-link" onClick={clearSelection}>Clear</button>
              </span>
            </div>
          )}

          <button
            className="btn-secondary dat-export-btn"
            onClick={() => handleExport(false)}
            disabled={exporting || !projectKey}
            title="Download the active DAT snapshot (GeoJSON, CSV, GeoPackage, attachment metadata, combined tweets+damage)"
          >
            {exporting ? 'Exporting...' : 'Export DAT (zip)'}
          </button>
          <button
            className="btn-secondary dat-export-btn"
            onClick={() => handleExport(true)}
            disabled={exporting || !projectKey}
            title="Download DAT plus size-capped NOAA survey photo binaries"
          >
            Export DAT + photos
          </button>
        </>
      )}
        </>
      )}
    </div>
  );
};
