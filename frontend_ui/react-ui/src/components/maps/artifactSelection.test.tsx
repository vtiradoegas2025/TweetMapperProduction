import { act, render, screen } from '@testing-library/react';
import { damageAPI, jobsAPI, radarAPI } from '../../services/api';
import { useDamageData, UseDamageData } from './damage/useDamageData';
import { useRadarLoop, UseRadarLoop } from './radar/useRadarLoop';

jest.mock('../../services/api', () => ({ damageAPI: { get: jest.fn(), status: jest.fn(), listSnapshots: jest.fn(), sync: jest.fn(), diff: jest.fn() }, radarAPI: { get: jest.fn(), sites: jest.fn(), listLoops: jest.fn(), render: jest.fn() }, jobsAPI: { getStatus: jest.fn() } }));
let damage: UseDamageData;
let radar: UseRadarLoop;
const snapshot = (id: string): any => ({ snapshot_id: id, metadata: {}, layers: { points: { type: 'FeatureCollection', features: [] } }, attachments: {} });
const loop = (id: string): any => ({ loop_id: id, frames: [], fields: [] });
const response = (key: string, value: any): any => ({ data: { success: true, [key]: value } });
const deferred = () => { let resolve!: (value: any) => void; const promise = new Promise<any>((done) => { resolve = done; }); return { promise, resolve }; };
function DamageHarness({ personal }: { personal?: any }) { damage = useDamageData('selection-test', personal); return <><p>{damage.snapshot?.snapshot_id}</p><p role="alert">{damage.error}</p></>; }
function RadarHarness({ personal }: { personal?: any }) { radar = useRadarLoop('selection-test', undefined, personal); return <><p>{radar.loop?.loop_id}</p><p role="alert">{radar.error}</p></>; }
beforeEach(() => {
  jest.resetAllMocks(); localStorage.clear();
  (damageAPI.get as jest.Mock).mockResolvedValue(response('snapshot', snapshot('old')));
  (damageAPI.status as jest.Mock).mockResolvedValue(response('status', { has_new: false }));
  (damageAPI.listSnapshots as jest.Mock).mockResolvedValue(response('snapshots', []));
  (radarAPI.get as jest.Mock).mockResolvedValue(response('loop', loop('old')));
  (radarAPI.sites as jest.Mock).mockResolvedValue(response('candidates', []));
  (radarAPI.listLoops as jest.Mock).mockResolvedValue(response('loops', []));
});
afterEach(() => jest.useRealTimers());

test('a removed DAT snapshot leaves the displayed and remembered pin unchanged and explains the failure', async () => {
  render(<DamageHarness />); await screen.findByText('old');
  (damageAPI.get as jest.Mock).mockRejectedValue({ response: { status: 404, data: { error: 'Selected DAT snapshot no longer exists.' } } });
  await act(async () => { await damage.loadSnapshot('removed'); });
  expect(screen.getByText('old')).toBeInTheDocument();
  expect(localStorage.getItem('dat:pin:selection-test')).toBe(JSON.stringify('old'));
  expect(damage.pinnedSnapshotId).toBe('old');
  expect(screen.getByRole('alert')).toHaveTextContent('Selected DAT snapshot no longer exists.');
});

test('the latest DAT selection wins even when an earlier snapshot responds last', async () => {
  render(<DamageHarness />); await screen.findByText('old');
  const first = deferred(), second = deferred();
  (damageAPI.get as jest.Mock).mockImplementation((_project, id) => id === 'first' ? first.promise : second.promise);
  let pendingFirst!: Promise<void>, pendingSecond!: Promise<void>;
  act(() => { pendingFirst = damage.loadSnapshot('first'); pendingSecond = damage.loadSnapshot('second'); });
  await act(async () => { second.resolve(response('snapshot', snapshot('second'))); await pendingSecond; });
  await act(async () => { first.resolve(response('snapshot', snapshot('first'))); await pendingFirst; });
  expect(damage.snapshot?.snapshot_id).toBe('second');
  expect(damage.pinnedSnapshotId).toBe('second');
  expect(localStorage.getItem('dat:pin:selection-test')).toBe(JSON.stringify('second'));
});

test('a slow DAT refresh cannot overwrite a newly selected snapshot', async () => {
  render(<DamageHarness />); await screen.findByText('old');
  const refresh = deferred();
  (damageAPI.get as jest.Mock).mockImplementation((_project, id) => id === 'second' ? Promise.resolve(response('snapshot', snapshot('second'))) : refresh.promise);
  let pending!: Promise<void>;
  act(() => { pending = damage.reload(); });
  await act(async () => { await damage.loadSnapshot('second'); });
  await act(async () => { refresh.resolve(response('snapshot', snapshot('old'))); await pending; });
  expect(damage.snapshot?.snapshot_id).toBe('second');
});

test('a removed radar loop preserves the previous view and presents its backend error', async () => {
  render(<RadarHarness />); await screen.findByText('old');
  (radarAPI.get as jest.Mock).mockRejectedValue({ response: { status: 404, data: { error: 'Selected radar loop no longer exists.' } } });
  await act(async () => { await radar.activateLoop('removed'); });
  expect(radar.loop?.loop_id).toBe('old');
  expect(localStorage.getItem('radar:pin:selection-test')).toBe(JSON.stringify('old'));
  expect(screen.getByRole('alert')).toHaveTextContent('Selected radar loop no longer exists.');
});

test('the latest radar selection wins even when an earlier loop responds last', async () => {
  render(<RadarHarness />); await screen.findByText('old');
  const first = deferred(), second = deferred();
  (radarAPI.get as jest.Mock).mockImplementation((_project, id) => id === 'first' ? first.promise : second.promise);
  let pendingFirst!: Promise<void>, pendingSecond!: Promise<void>;
  act(() => { pendingFirst = radar.activateLoop('first'); pendingSecond = radar.activateLoop('second'); });
  await act(async () => { second.resolve(response('loop', loop('second'))); await pendingSecond; });
  await act(async () => { first.resolve(response('loop', loop('first'))); await pendingFirst; });
  expect(radar.loop?.loop_id).toBe('second');
  expect(localStorage.getItem('radar:pin:selection-test')).toBe(JSON.stringify('second'));
});

test('a slow radar refresh cannot overwrite a newly selected loop', async () => {
  render(<RadarHarness />); await screen.findByText('old');
  const refresh = deferred();
  (radarAPI.get as jest.Mock).mockImplementation((_project, id) => id === 'second' ? Promise.resolve(response('loop', loop('second'))) : refresh.promise);
  let pending!: Promise<void>;
  act(() => { pending = radar.reload(); });
  await act(async () => { await radar.activateLoop('second'); });
  await act(async () => { refresh.resolve(response('loop', loop('old'))); await pending; });
  expect(radar.loop?.loop_id).toBe('second');
});

test('an earlier personal-view acknowledgement does not replace newer radar choices', async () => {
  const view = render(<RadarHarness personal={{ preferences: { radar_field: 'reflectivity' } }} />);
  await screen.findByText('old');
  act(() => { radar.setField('velocity'); });
  act(() => { radar.setField('cc'); });
  view.rerender(<RadarHarness personal={{ preferences: { radar_field: 'velocity' } }} />);
  expect(radar.field).toBe('cc');
});

test('an earlier personal-view acknowledgement does not replace newer DAT filters', async () => {
  const view = render(<DamageHarness personal={{ preferences: { filters: { wfo: '', damageType: '' } } }} />);
  await screen.findByText('old');
  act(() => { damage.setFilter('damageType', 'roof'); });
  act(() => { damage.setFilter('damageType', 'tree'); });
  view.rerender(<DamageHarness personal={{ preferences: { filters: { wfo: '', damageType: 'roof' } } }} />);
  expect(damage.filters.damageType).toBe('tree');
});

test('a stale personal-view pin echo cannot move a viewer off their selected radar loop', async () => {
  const view = render(<RadarHarness personal={{ initialLoopId: 'old' }} />);
  await screen.findByText('old');
  (radarAPI.get as jest.Mock).mockImplementation(async (_project, id) => response('loop', loop(id)));
  await act(async () => { await radar.activateLoop('second'); });
  view.rerender(<RadarHarness personal={{ initialLoopId: 'old-acknowledgement' }} />);
  await act(async () => { await Promise.resolve(); await Promise.resolve(); });
  expect(radar.loop?.loop_id).toBe('second');
});

test('restoration finishes before loading evidence or publishing default preferences', async () => {
  const remember = jest.fn();
  const view = render(<RadarHarness personal={{ viewRestored: false, onViewChange: remember }} />);
  expect(radarAPI.get).not.toHaveBeenCalled();
  (radarAPI.get as jest.Mock).mockImplementation(async (_project, id) => response('loop', loop(id)));
  view.rerender(<RadarHarness personal={{ viewRestored: true, initialLoopId: 'restored', preferences: { radar_field: 'cc' }, onViewChange: remember }} />);
  await screen.findByText('restored');
  expect(radar.field).toBe('cc');
  expect(radarAPI.get).toHaveBeenCalledWith('selection-test', 'restored');
  expect(remember).not.toHaveBeenCalled();
});

test('a completed radar render does not move a viewer off a loop chosen while the job was running', async () => {
  jest.useFakeTimers();
  render(<RadarHarness />); await screen.findByText('old');
  (radarAPI.get as jest.Mock).mockImplementation(async (_project, id) => response('loop', loop(id)));
  (radarAPI.render as jest.Mock).mockResolvedValue({ data: { success: true, job_id: 'render-job' } });
  (jobsAPI.getStatus as jest.Mock).mockResolvedValue(response('job', { status: 'completed', result: { loop_id: 'job-result' } }));
  let pending!: Promise<void>;
  await act(async () => { pending = radar.render(); await Promise.resolve(); });
  await act(async () => { await radar.activateLoop('chosen-history'); });
  await act(async () => { jest.advanceTimersByTime(2000); await pending; });
  expect(radar.loop?.loop_id).toBe('chosen-history');
  expect(localStorage.getItem('radar:pin:selection-test')).toBe(JSON.stringify('chosen-history'));
});

test('a completed DAT sync does not move a viewer off a snapshot chosen while the job was running', async () => {
  jest.useFakeTimers();
  render(<DamageHarness />); await screen.findByText('old');
  (damageAPI.get as jest.Mock).mockImplementation(async (_project, id) => response('snapshot', snapshot(id)));
  (damageAPI.sync as jest.Mock).mockResolvedValue({ data: { success: true, job_id: 'sync-job' } });
  (damageAPI.diff as jest.Mock).mockResolvedValue(response('diff', { layers: {} }));
  (jobsAPI.getStatus as jest.Mock).mockResolvedValue(response('job', { status: 'completed', result: { snapshot_id: 'job-result' } }));
  let pending!: Promise<void>;
  await act(async () => { pending = damage.sync(); await Promise.resolve(); });
  await act(async () => { await damage.loadSnapshot('chosen-history'); });
  await act(async () => { jest.advanceTimersByTime(2000); await pending; });
  expect(damage.snapshot?.snapshot_id).toBe('chosen-history');
  expect(localStorage.getItem('dat:pin:selection-test')).toBe(JSON.stringify('chosen-history'));
});

test('radar completion without an artifact reports failure and preserves the current view', async () => {
  jest.useFakeTimers();
  render(<RadarHarness />); await screen.findByText('old');
  (radarAPI.render as jest.Mock).mockResolvedValue({ data: { success: true, job_id: 'empty-job' } });
  (jobsAPI.getStatus as jest.Mock).mockResolvedValue(response('job', { status: 'completed', result: {} }));
  let pending!: Promise<void>;
  await act(async () => { pending = radar.render(); await Promise.resolve(); });
  await act(async () => { jest.advanceTimersByTime(2000); await pending; });
  expect(radar.loop?.loop_id).toBe('old');
  expect(radar.visible).toBe(false);
  expect(radar.error).toMatch(/without a loop/);
});

test('unverified shared context blocks new provider jobs while saved evidence remains readable', async () => {
  const view = render(<RadarHarness personal={{ canRender: false }} />);
  await screen.findByText('old');
  await act(async () => { await radar.render(); });
  expect(radarAPI.render).not.toHaveBeenCalled();
  view.unmount();
  render(<DamageHarness personal={{ canSync: false }} />);
  await screen.findByText('old');
  await act(async () => { await damage.sync(); });
  expect(damageAPI.sync).not.toHaveBeenCalled();
});
