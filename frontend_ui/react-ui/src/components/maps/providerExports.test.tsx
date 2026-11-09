import { act, fireEvent, render as rtlRender, screen, waitFor } from '@testing-library/react';
import { ReactElement } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { DamageControls } from './damage/DamageControls';
import { RadarControls } from './radar/RadarControls';
import { damageAPI, exportAPI } from '../../services/api';
import { apiErrorMessage } from '../../utils/apiError';

const render = (ui: ReactElement) => rtlRender(ui, { wrapper: MemoryRouter });

jest.mock('../../services/api', () => ({ exportAPI: { downloadProjectDamage: jest.fn(), downloadProjectRadar: jest.fn() }, damageAPI: { diff: jest.fn() } }));
const empty = { type: 'FeatureCollection', features: [] };
const damage: any = {
  snapshot: { snapshot_id: 'saved', metadata: {}, layers: { points: empty, lines: empty, polygons: empty }, attachments: {} },
  status: null, snapshots: [], syncing: false, error: null, visibility: { points: true, lines: true, polygons: true },
  opacity: { points: 1, lines: 1, polygons: 1 }, timeMax: null, selectedOids: new Set(), efEnabled: new Set(),
  autoRefresh: false, pinnedSnapshotId: 'saved', filters: { wfo: '', damageType: '', qcOnly: false, hasPhoto: false },
};
const radar: any = {
  loop: { loop_id: 'saved', quality: 'analysis', render_px: 2000, fields: ['reflectivity'], frames: [{ time_utc: '2026-11-07T12:00:00Z' }], site: 'KTLX', tilt: 0.5 },
  candidates: null, loops: [], loading: false, rendering: false, error: null, field: 'reflectivity',
  visible: false, frameIndex: 0, opacity: 1, playing: false, fps: 3, legendUrl: () => null,
};
beforeEach(() => { localStorage.clear(); jest.clearAllMocks(); });

test.each(['damage', 'radar'])('%s export failure is visible and clears on a successful retry', async (kind) => {
  const method = (kind === 'damage' ? exportAPI.downloadProjectDamage : exportAPI.downloadProjectRadar) as jest.Mock;
  method.mockRejectedValueOnce({ response: { data: { error: 'Export unavailable; please retry.' } } }).mockResolvedValueOnce({});
  render(kind === 'damage' ? <DamageControls projectKey="audit" damage={damage} /> : <RadarControls projectKey="audit" radar={radar} />);
  if (kind === 'radar') fireEvent.click(screen.getByText('Saved loops & export', { exact: true }));
  const name = kind === 'damage' ? 'Export DAT (zip)' : 'Export radar loop';
  fireEvent.click(screen.getByRole('button', { name }));
  await screen.findByRole('alert');
  expect(screen.getByRole('alert')).toHaveTextContent('Export unavailable; please retry.');
  fireEvent.click(screen.getByRole('button', { name }));
  await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
  expect(method).toHaveBeenCalledTimes(2);
});

test('download JSON errors are read from Blob responses', async () => {
  const body = new Blob();
  body.text = jest.fn().mockResolvedValue(JSON.stringify({ error: 'No saved snapshot exists.' }));
  expect(await apiErrorMessage({ response: { data: body } }, 'Export failed')).toBe('No saved snapshot exists.');
});

test('changing the next render quality does not mutate or replace the exported legacy loop', async () => {
  const original = JSON.stringify(radar.loop);
  const download = exportAPI.downloadProjectRadar as jest.Mock;
  download.mockResolvedValue({});
  render(<RadarControls projectKey="audit" radar={radar} />);
  fireEvent.click(screen.getByText('Render settings', { exact: true }));
  fireEvent.change(screen.getByLabelText('Radar render quality'), { target: { value: 'maximum' } });
  fireEvent.click(screen.getByText('Saved loops & export', { exact: true }));
  fireEvent.click(screen.getByRole('button', { name: 'Export radar loop' }));
  await waitFor(() => expect(download).toHaveBeenCalledWith('audit', 'saved'));
  expect(JSON.stringify(radar.loop)).toBe(original);
  fireEvent.click(screen.getByText('Radar details', { exact: true }));
  expect(screen.getByText('Analysis · 2000 px')).toBeVisible();
});

test('saved private DAT candidates can be opened when no project snapshot is active', () => {
  const loadSnapshot = jest.fn();
  render(<DamageControls projectKey="audit" damage={{ ...damage, snapshot: null, snapshots: [{ snapshot_id: 'candidate', created_at: '2026-11-07T12:00:00Z', total: 1 }], loadSnapshot }} />);
  fireEvent.change(screen.getByLabelText('Open saved DAT snapshot'), { target: { value: 'candidate' } });
  expect(loadSnapshot).toHaveBeenCalledWith('candidate');
});

test('saved private radar candidates can be opened when no project loop is active', () => {
  const activateLoop = jest.fn();
  render(<RadarControls projectKey="audit" radar={{ ...radar, loop: null, loops: [{ loop_id: 'candidate', site: 'KTLX', created_at: '2026-11-07T12:00:00Z', frame_count: 1 }], activateLoop }} />);
  fireEvent.click(screen.getByText('Saved loops & export (1)', { exact: true }));
  fireEvent.change(screen.getByLabelText('Open saved radar loop'), { target: { value: 'candidate' } });
  expect(activateLoop).toHaveBeenCalledWith('candidate');
});

test('incomplete DAT comparisons explain uncertain record and photo changes', async () => {
  const changes = { added: [], updated: [], removed: [] };
  (damageAPI.diff as jest.Mock).mockResolvedValue({ data: { success: true, diff: { complete: false, comparison_warnings: ['The newer snapshot has incomplete attachment metadata.'], layers: { points: changes, lines: changes, polygons: changes } } } });
  render(<DamageControls projectKey="audit" damage={{ ...damage, snapshots: [{ snapshot_id: 'previous' }, { snapshot_id: 'saved' }] }} />);
  fireEvent.click(screen.getByText('Compare saved snapshots'));
  fireEvent.change(screen.getByLabelText('Compare DAT from snapshot'), { target: { value: 'previous' } });
  fireEvent.click(screen.getByRole('button', { name: 'Compare with current snapshot' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('This comparison is incomplete.');
  expect(screen.getByRole('alert')).toHaveTextContent('The newer snapshot has incomplete attachment metadata.');
});

test('radar comparisons label each displayed field sweep separately from the volume start', () => {
  const measured = { mode: 'raw', requested_tilt: .5, actual_tilt: .5, tilt_fallback: false };
  const firstFrame = { time_utc: '2026-11-07T16:00:00Z', processing_by_field: {
    reflectivity: { ...measured, sweep_start_time: '2026-11-07T16:01:00Z', sweep_end_time: '2026-11-07T16:01:30Z' },
    velocity: { ...measured, sweep_start_time: '2026-11-07T16:03:00Z', sweep_end_time: '2026-11-07T16:03:20Z' },
  } };
  render(<RadarControls projectKey="audit" radar={{ ...radar, compare: true, compareField: 'velocity', displayedFrameIndex: 0, frameIndex: 1, loop: { ...radar.loop, fields: ['reflectivity','velocity'], frames: [firstFrame, { time_utc: '2026-11-07T16:10:00Z' }] }, legendUrl: () => '/legend.png' }} />);
  expect(screen.getByLabelText('Displayed radar time')).toHaveTextContent('Sweep: 2026-11-07 16:01:00 UTC');
  expect(screen.getByText(/^Right sweep:/)).toHaveTextContent('2026-11-07 16:03:00 UTC');
  fireEvent.click(screen.getByText('Radar details', { exact: true }));
  expect(screen.getByText(/Volume start:/)).toHaveTextContent('2026-11-07 16:00:00 UTC');
  expect(screen.queryByText(/Volume start:.*16:10:00/)).not.toBeInTheDocument();
});

test('legacy radar loops do not substitute volume time for an unknown sweep time', () => {
  render(<RadarControls projectKey="audit" radar={radar} />);
  expect(screen.getByText('Sweep time is unavailable; volume start is shown.')).toBeVisible();
  expect(screen.getByLabelText('Displayed radar time')).toHaveTextContent('Volume: 2026-11-07 12:00:00 UTC');
});

test.each(['baseline', 'snapshot'])('a late DAT comparison is discarded when its %s changes', async (change) => {
  let finish!: (value: any) => void;
  (damageAPI.diff as jest.Mock).mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  const props = { ...damage, snapshots: [{ snapshot_id: 'previous' }, { snapshot_id: 'alternate' }, { snapshot_id: 'saved' }] };
  const view = render(<DamageControls projectKey="audit" damage={props} />);
  fireEvent.click(screen.getByText('Compare saved snapshots'));
  fireEvent.change(screen.getByLabelText('Compare DAT from snapshot'), { target: { value: 'previous' } });
  fireEvent.click(screen.getByRole('button', { name: 'Compare with current snapshot' }));
  await waitFor(() => expect(damageAPI.diff).toHaveBeenCalledWith('audit', 'previous', 'saved'));
  if (change === 'baseline') fireEvent.change(screen.getByLabelText('Compare DAT from snapshot'), { target: { value: 'alternate' } });
  else view.rerender(<DamageControls projectKey="audit" damage={{ ...props, snapshot: { ...damage.snapshot, snapshot_id: 'alternate' }, pinnedSnapshotId: 'alternate' }} />);
  const none = { added: [], updated: [], removed: [] };
  await act(async () => { finish({ data: { diff: { complete: false, comparison_warnings: ['Stale A-to-B comparison'], layers: { points: none, lines: none, polygons: none } } } }); });
  expect(screen.queryByText('Stale A-to-B comparison')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Compare with current snapshot' })).toBeEnabled();
});

test('a displayed DAT comparison is cleared immediately when its baseline changes', async () => {
  const none = { added: [], updated: [], removed: [] };
  (damageAPI.diff as jest.Mock).mockResolvedValue({ data: { diff: { complete: false, comparison_warnings: ['Previous comparison result'], layers: { points: none, lines: none, polygons: none } } } });
  render(<DamageControls projectKey="audit" damage={{ ...damage, snapshots: [{ snapshot_id: 'previous' }, { snapshot_id: 'alternate' }, { snapshot_id: 'saved' }] }} />);
  fireEvent.click(screen.getByText('Compare saved snapshots'));
  fireEvent.change(screen.getByLabelText('Compare DAT from snapshot'), { target: { value: 'previous' } });
  fireEvent.click(screen.getByRole('button', { name: 'Compare with current snapshot' }));
  await screen.findByText('Previous comparison result');
  fireEvent.change(screen.getByLabelText('Compare DAT from snapshot'), { target: { value: 'alternate' } });
  expect(screen.queryByText('Previous comparison result')).not.toBeInTheDocument();
});

test('radar search adjustments and the selected loop captured window are explicit', () => {
  const current = { start: '2026-11-07T12:00:00Z', end: '2026-11-07T18:00:00Z', source: 'collection_config', requested_start: '2026-11-07T00:00:00Z', requested_end: '2026-11-08T00:00:00Z', truncated: true };
  const saved = { start: '2026-11-06T14:45:00Z', end: '2026-11-06T15:15:00Z', source: 'client', requested_start: '2026-11-06T14:59:00Z', requested_end: '2026-11-06T15:01:00Z', expanded: true };
  render(<RadarControls projectKey="audit" radar={{ ...radar, candidates: { candidates: [], window: current }, loop: { ...radar.loop, window: saved } }} />);
  fireEvent.click(screen.getByText('Render settings', { exact: true }));
  fireEvent.click(screen.getByText('Radar details', { exact: true }));
  expect(screen.getByText(/Render window:/)).toHaveTextContent('2026-11-07 12:00Z');
  expect(screen.getByText(/Saved loop window:/)).toHaveTextContent('2026-11-06 14:45Z');
  expect(screen.getByText(/Radar search was capped/)).toHaveTextContent('2026-11-08 00:00Z');
  expect(screen.getByText(/Radar scan search was expanded/)).toHaveTextContent('2026-11-06 14:59Z');
});

test('stale shared context blocks source changes while saved evidence controls stay usable', () => {
  render(<><DamageControls projectKey="audit" damage={damage} contextCurrent={false} /><RadarControls projectKey="audit" radar={{ ...radar, candidates: { candidates: [], window: { start: '2026-11-07T12:00:00Z', end: '2026-11-07T13:00:00Z', source: 'client' } } }} contextCurrent={false} /></>);
  fireEvent.click(screen.getByText('Render settings', { exact: true }));
  expect(screen.getByRole('button', { name: 'Re-sync DAT' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Render radar loop' })).toBeDisabled();
  expect(screen.getByLabelText('QC reviewed only')).toBeEnabled();
  expect(screen.getByLabelText('Show on map')).toBeEnabled();
  expect(screen.getByRole('button', { name: 'Export DAT (zip)' })).toBeEnabled();
});

test('zero radar opacity and comparison split remain valid displayed control values', () => {
  const { container } = render(<RadarControls projectKey="audit" radar={{ ...radar, opacity: 0, compare: true, compareField: 'velocity', compareSplit: 0, loop: { ...radar.loop, fields: ['reflectivity','velocity'] } }} />);
  expect(screen.getByLabelText('Radar comparison split')).toHaveValue('0');
  expect(screen.getByLabelText('Radar opacity')).toHaveValue('0');
});

test('DAT window provenance comes only from the selected frozen snapshot and stays unknown for legacy evidence', () => {
  const view = render(<DamageControls projectKey="audit" damage={{ ...damage, snapshot: { ...damage.snapshot, metadata: { window: { start: '2026-05-06T12:00:00Z', end: '2026-05-07T12:00:00Z' } } } }} />);
  expect(screen.getByText(/Saved DAT storm-date window:/)).toHaveTextContent('2026-05-06 12:00:00 UTC → 2026-05-07 12:00:00 UTC');
  view.rerender(<DamageControls projectKey="audit" damage={damage} />);
  expect(screen.getByText(/Saved DAT storm-date window:/)).toHaveTextContent('not recorded → not recorded');
});

test('DAT calendar controls send inclusive UTC days and reject reversed input before sync', () => {
  const sync = jest.fn();
  render(<DamageControls projectKey="audit" damage={{ ...damage, sync }} />);
  fireEvent.click(screen.getByRole('button', { name: 'Re-sync DAT' }));
  expect(sync).toHaveBeenLastCalledWith({ start: undefined, end: undefined });
  fireEvent.change(screen.getByLabelText('From (UTC date)'), { target: { value: '2026-11-07' } });
  fireEvent.change(screen.getByLabelText('Through (UTC date)'), { target: { value: '2026-11-07' } });
  fireEvent.click(screen.getByRole('button', { name: 'Re-sync DAT' }));
  expect(sync).toHaveBeenLastCalledWith({ start: '2026-11-07T00:00:00.000Z', end: '2026-11-07T23:59:59.999Z' });
  fireEvent.change(screen.getByLabelText('From (UTC date)'), { target: { value: '2026-11-08' } });
  fireEvent.click(screen.getByRole('button', { name: 'Re-sync DAT' }));
  expect(screen.getByRole('alert')).toHaveTextContent('on or before');
  expect(sync).toHaveBeenCalledTimes(2);
});
