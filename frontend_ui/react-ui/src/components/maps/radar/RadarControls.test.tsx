import { act, fireEvent, render as rtlRender, screen, within } from '@testing-library/react';
import { ReactElement } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { RadarControls } from './RadarControls';
import { useProjectTeam } from '../../../context/TeamContext';
import { setStorageScope } from '../../../utils/browserStorage';

jest.mock('../../../context/TeamContext', () => ({ useProjectTeam: jest.fn(() => null) }));
let team: any = null;
const render = (ui: ReactElement) => rtlRender(ui, { wrapper: MemoryRouter });
const candidates = { default_site: 'KLSX', candidates: [{ icao: 'KLSX', dist_km: 5 }, { icao: 'KNQA', dist_km: 120 }], window: { start: '2025-03-15T02:00:00Z', end: '2025-03-15T03:00:00Z', source: 'client' } };

const radar: any = {
  loop: { loop_id: 'saved', fields: ['reflectivity'], frames: [{ time_utc: '2025-03-15T02:00:00Z' }, { time_utc: '2025-03-15T02:05:00Z' }], site: 'KLSX', tilt: .5 },
  loops: [], candidates, loading: false, rendering: false, visible: true,
  field: 'reflectivity', opacity: .7, frameIndex: 1, displayedFrameIndex: 0,
  playing: true, fps: 5, compare: false, compareField: 'velocity',
  legendUrl: () => null,
};

beforeEach(() => { localStorage.clear(); setStorageScope(''); team = null; jest.clearAllMocks(); (useProjectTeam as jest.Mock).mockImplementation(() => team); jest.useFakeTimers(); });
afterEach(() => { jest.useRealTimers(); });

test('cached frames keep one status row without flashing a loading announcement', () => {
  const view = render(<RadarControls radar={{ ...radar, buffering: false }} />);
  const status = screen.getByRole('status', { name: 'Radar frame status' });
  view.rerender(<RadarControls radar={{ ...radar, buffering: true }} />);
  act(() => { jest.advanceTimersByTime(100); });
  expect(status).toBeEmptyDOMElement();
  view.rerender(<RadarControls radar={{ ...radar, buffering: false }} />);
  act(() => { jest.advanceTimersByTime(350); });
  expect(screen.getByRole('status', { name: 'Radar frame status' })).toBe(status);
  expect(status).toBeEmptyDOMElement();
});

test('sustained loading announces the requested frame while timing still describes the displayed frame', () => {
  const view = render(<RadarControls radar={{ ...radar, buffering: true }} />);
  act(() => { jest.advanceTimersByTime(350); });
  expect(screen.getByRole('status', { name: 'Radar frame status' })).toHaveTextContent('Loading frame 2…');
  expect(screen.getByLabelText('Displayed radar time')).toHaveTextContent('Volume: 2025-03-15 02:00:00 UTC');
  expect(screen.getByLabelText('Displayed radar time')).not.toHaveTextContent('02:05:00');
  view.rerender(<RadarControls radar={{ ...radar, buffering: false, displayedFrameIndex: 1 }} />);
  expect(screen.getByRole('status', { name: 'Radar frame status' })).toBeEmptyDOMElement();
  expect(screen.getByLabelText('Displayed radar time')).toHaveTextContent('Volume: 2025-03-15 02:05:00 UTC');
});

test('the basic panel shows one displayed sweep time and defers provenance, rendering and exports', () => {
  const processing = { mode: 'raw', actual_tilt: .5, requested_tilt: .5, tilt_fallback: false, sweep_start_time: '2025-03-15T02:01:00Z', sweep_end_time: '2025-03-15T02:01:30Z' };
  render(<RadarControls radar={{ ...radar, loop: { ...radar.loop, frames: [{ time_utc: '2025-03-15T02:00:00Z', processing_by_field: { reflectivity: processing } }] } }} />);
  expect(screen.getByLabelText('Displayed radar time')).toHaveTextContent('Sweep: 2025-03-15 02:01:00 UTC');
  expect(screen.getByLabelText('Frame 1 of 1')).toBeVisible();
  expect(screen.getByText(/Volume start:/)).not.toBeVisible();
  expect(screen.getByText('Raw measured field')).not.toBeVisible();
  expect(screen.getByRole('button', { name: 'Render radar loop' })).not.toBeVisible();
  expect(screen.getByRole('button', { name: 'Export radar loop' })).not.toBeVisible();
  expect(screen.getByLabelText('Radar render quality')).not.toBeVisible();
  fireEvent.click(screen.getByText('Radar details', { exact: true }));
  expect(screen.getByText(/Volume start:/)).toBeVisible();
  expect(screen.getByText('Raw measured field')).toBeVisible();
});

test('station selection and map visibility use controlled callbacks without relabeling the displayed loop', async () => {
  const onSiteChange = jest.fn(), onToggleStations = jest.fn(), renderLoop = jest.fn();
  const state = { ...radar, render: renderLoop, candidates: { default_site: 'KLSX', candidates: [{ icao: 'KLSX', lat:38.7,lon:-90.7, dist_km: 5 }, { icao: 'KPAH', lat:37.1,lon:-88.8, dist_km: 150 }], window: { start: '2025-03-15T02:00:00Z', end: '2025-03-15T03:00:00Z' } } };
  const view = render(<RadarControls radar={state} selectedSite="KLSX" onSiteChange={onSiteChange} onToggleStations={onToggleStations} />);
  expect(screen.getByText(/^Loaded/)).toHaveTextContent('KLSX');
  fireEvent.change(screen.getByLabelText('Radar station'), { target: { value: 'KPAH' } });
  expect(onSiteChange).toHaveBeenCalledWith('KPAH');
  expect(renderLoop).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Show radar stations' }));
  expect(onToggleStations).toHaveBeenCalledTimes(1);
  view.rerender(<RadarControls radar={state} selectedSite="KPAH" onSiteChange={onSiteChange} onToggleStations={onToggleStations} showStations stationNeedsRender />);
  expect(screen.getByText(/^Selected/)).toHaveTextContent('KPAH');
  expect(screen.getByText(/^Displayed/)).toHaveTextContent('KLSX');
  expect(screen.getByRole('button', { name: 'Hide radar stations' })).toHaveAttribute('aria-pressed', 'true');
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Load KPAH radar' })); });
  expect(renderLoop).toHaveBeenCalledWith(expect.objectContaining({ site: 'KPAH', quality: 'analysis' }));
  expect(renderLoop.mock.calls[0][0]).not.toHaveProperty('force_refresh');
});

test('a same-station loop with a stale window still exposes a pending render action', () => {
  const view = render(<RadarControls radar={radar} selectedSite="KLSX" />);
  expect(screen.getByRole('button', { name: 'Render radar loop' })).not.toBeVisible();
  view.rerender(<RadarControls radar={radar} selectedSite="KLSX" stationNeedsRender />);
  expect(screen.getByText('This saved loop uses a different area or event window.')).toBeVisible();
  expect(screen.getByText(/^Selected/)).toHaveTextContent('KLSX');
  expect(screen.getByRole('button', { name: 'Load KLSX radar' })).toBeVisible();
});

test.each(['scrub', 'previous', 'next'])('manual %s pauses playback before moving the requested frame', (action) => {
  const calls: (string | number)[] = [];
  const togglePlay = jest.fn(() => { calls.push('pause'); });
  const setFrameIndex = jest.fn((index) => { calls.push(index); });
  render(<RadarControls radar={{ ...radar, togglePlay, setFrameIndex, loop: { ...radar.loop, frames: [...radar.loop.frames, radar.loop.frames[0]] } }} />);
  if (action === 'scrub') fireEvent.change(screen.getByLabelText('Radar frame'), { target: { value: '0' } });
  else fireEvent.click(screen.getByRole('button', { name: action === 'previous' ? 'Prev' : 'Next' }));
  expect(calls[0]).toBe('pause');
  expect(togglePlay).toHaveBeenCalledTimes(1);
  expect(setFrameIndex).toHaveBeenCalledTimes(1);
});

test('rapid scrub events cannot toggle playback back on before the paused state arrives', () => {
  const togglePlay = jest.fn(), setFrameIndex = jest.fn();
  render(<RadarControls radar={{ ...radar, togglePlay, setFrameIndex, loop: { ...radar.loop, frames: [...radar.loop.frames, radar.loop.frames[0]] } }} />);
  fireEvent.change(screen.getByLabelText('Radar frame'), { target: { value: '0' } });
  fireEvent.change(screen.getByLabelText('Radar frame'), { target: { value: '2' } });
  expect(togglePlay).toHaveBeenCalledTimes(1);
  expect(setFrameIndex.mock.calls).toEqual([[0], [2]]);
});

test('material processing fallbacks stay visible while the detailed provenance is collapsed', () => {
  const processing = { mode: 'raw_fallback', actual_tilt: .9, requested_tilt: .5, tilt_fallback: true, sweep_start_time: '2025-03-15T02:01:00Z' };
  render(<RadarControls radar={{ ...radar, field: 'velocity', loop: { ...radar.loop, fields: ['velocity'], frames: [{ time_utc: '2025-03-15T02:00:00Z', processing_by_field: { velocity: processing } }] } }} />);
  expect(screen.getByText('Velocity: raw velocity fallback. See Radar details.')).toBeVisible();
  expect(screen.getByText('Velocity: nearest available elevation 0.9° (requested 0.5°).')).toBeVisible();
});

test('frame errors remain immediate and visible during a loading retry', () => {
  const message = 'The requested radar frame did not load. The timestamp still describes the image shown.';
  render(<RadarControls radar={{ ...radar, buffering: true, frameError: message }} />);
  expect(screen.getByRole('status', { name: 'Radar frame status' })).toHaveTextContent(message);
  act(() => { jest.advanceTimersByTime(350); });
  expect(screen.getByRole('status', { name: 'Radar frame status' })).toHaveTextContent(message);
  expect(screen.queryByText('Loading frame 2…')).not.toBeInTheDocument();
});

function owner(overrides: any = {}) {
  return { isOwner: true, hasLease: false, loading: false, error: null, acquire: jest.fn().mockResolvedValue(undefined), refresh: jest.fn().mockResolvedValue(undefined), claim: jest.fn().mockResolvedValue(undefined), state: { owner_id: 'owner', owner_name: 'Owner', lease: null }, ...overrides };
}

test('an owner without a lease gets an enabled Load action that waits for fresh permission before rendering once', async () => {
  const start = jest.fn(); team = owner();
  const props = { radar: { ...radar, render: start }, projectKey: 'audit', selectedSite: 'KNQA', stationNeedsRender: true };
  const view = render(<RadarControls {...props} />);
  expect(screen.getByRole('button', { name: 'Load KNQA radar' })).toBeEnabled();
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Load KNQA radar' })); });
  expect(team.acquire).toHaveBeenCalledTimes(1);
  expect(start).not.toHaveBeenCalled();
  expect(within(screen.getByRole('region', { name: 'Load selected radar' })).getByRole('status')).toHaveTextContent('Acquiring shared editing');
  team = { ...team, hasLease: true };
  await act(async () => { view.rerender(<RadarControls {...props} />); });
  expect(start).toHaveBeenCalledTimes(1);
  expect(start).toHaveBeenCalledWith(expect.objectContaining({ site: 'KNQA' }));
});

test('a swallowed lease failure cancels loading and leaves an actionable retry', async () => {
  const start = jest.fn(); team = owner();
  const props = { radar: { ...radar, render: start }, projectKey: 'audit', selectedSite: 'KNQA', stationNeedsRender: true };
  const view = render(<RadarControls {...props} />);
  fireEvent.click(screen.getByText('Render settings', { exact: true }));
  fireEvent.click(screen.getByLabelText('Rebuild from source'));
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Load KNQA radar' })); });
  team = { ...team, error: 'Shared editing is unavailable. Recheck access.' };
  view.rerender(<RadarControls {...props} />);
  expect(start).not.toHaveBeenCalled();
  expect(screen.getByRole('alert')).toHaveTextContent('Shared editing is unavailable');
  expect(screen.getByRole('button', { name: 'Load KNQA radar' })).toBeEnabled();
  expect(screen.getByLabelText('Rebuild from source')).toBeChecked();
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Recheck editing access' })); });
  expect(team.refresh).toHaveBeenCalledTimes(1);
});

test('a lease acknowledgement that never arrives times out without a provider call', async () => {
  const start = jest.fn(); team = owner();
  render(<RadarControls radar={{ ...radar, render: start }} selectedSite="KNQA" stationNeedsRender />);
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Load KNQA radar' })); });
  act(() => { jest.advanceTimersByTime(5000); });
  expect(start).not.toHaveBeenCalled();
  expect(screen.getByRole('alert')).toHaveTextContent('Shared editing was not acquired');
  expect(screen.getByRole('button', { name: 'Load KNQA radar' })).toBeEnabled();
});

test.each(['station', 'project', 'window', 'domain', 'unmount'])('a pending acquisition cannot render after the %s changes', async (change) => {
  let finish!: () => void;
  const start = jest.fn(); team = owner({ acquire: jest.fn(() => new Promise<void>((resolve) => { finish = resolve; })) });
  const props = { radar: { ...radar, render: start }, projectKey: 'audit', selectedSite: 'KNQA', stationNeedsRender: true };
  const view = render(<RadarControls {...props} />);
  fireEvent.click(screen.getByRole('button', { name: 'Load KNQA radar' }));
  if (change === 'unmount') view.unmount();
  else if (change === 'station') view.rerender(<RadarControls {...props} selectedSite="KPAH" />);
  else if (change === 'project') view.rerender(<RadarControls {...props} projectKey="other" />);
  else if (change === 'domain') view.rerender(<RadarControls {...props} domainExecuted={false} />);
  else view.rerender(<RadarControls {...props} radar={{ ...props.radar, candidates: { ...candidates, window: { ...candidates.window, end: '2025-03-15T04:00:00Z' } } }} />);
  team = { ...team, hasLease: true };
  await act(async () => { finish(); });
  expect(start).not.toHaveBeenCalled();
});

test('another holder offers a real recheck action and never starts a render', async () => {
  const start = jest.fn(); team = owner({ state: { owner_id: 'owner', lease: { actor_id: 'other', actor_name: 'Dana' } } });
  render(<RadarControls radar={{ ...radar, render: start }} selectedSite="KNQA" stationNeedsRender />);
  expect(screen.getByText('Shared editing is held by Dana. Ask them to finish, then recheck access.')).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Load KNQA radar' })).not.toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Recheck editing access' })); });
  expect(team.refresh).toHaveBeenCalledTimes(1);
  expect(team.acquire).not.toHaveBeenCalled(); expect(start).not.toHaveBeenCalled();
});

test('nonowners see who must load radar, while an unexecuted domain has a direct configuration link', () => {
  team = owner({ isOwner: false });
  const view = render(<RadarControls projectKey="audit" radar={radar} selectedSite="KNQA" stationNeedsRender />);
  expect(screen.getByText('Owner must load radar for this project. Saved loops remain available.')).toBeVisible();
  expect(screen.getByRole('link', { name: 'View project ownership' })).toHaveAttribute('href', '/team');
  view.rerender(<RadarControls projectKey="audit" radar={radar} selectedSite="KNQA" stationNeedsRender domainExecuted={false} />);
  expect(screen.getByRole('link', { name: 'Open Domain Selection' })).toHaveAttribute('href', '/project/audit/domain');
  expect(team.acquire).not.toHaveBeenCalled();
});

test.each([true, false])('claiming an unassigned project is explicit and does not load radar (executed: %s)', async (domainExecuted) => {
  const start = jest.fn(); team = owner({ isOwner: false, state: { owner_id: null, lease: null } });
  const props = { radar: { ...radar, render: start }, projectKey: 'audit', selectedSite: 'KNQA', stationNeedsRender: true, domainExecuted };
  const view = render(<RadarControls {...props} />);
  expect(team.claim).not.toHaveBeenCalled();
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Claim unassigned project' })); });
  expect(team.claim).toHaveBeenCalledTimes(1);
  team = owner(); view.rerender(<RadarControls {...props} />);
  if (domainExecuted) expect(screen.getByRole('button', { name: 'Load KNQA radar' })).toBeEnabled();
  else expect(screen.getByRole('link', { name: 'Open Domain Selection' })).toBeVisible();
  expect(start).not.toHaveBeenCalled();
});

test('an explicit station choice reveals a collapsed radar panel and scrolls once after lookup', () => {
  const scroll = jest.fn(); HTMLElement.prototype.scrollIntoView = scroll;
  localStorage.setItem('tm.ui.radarCollapsed', 'true');
  const props = { radar, selectedSite: 'KNQA', stationNeedsRender: true };
  const view = render(<RadarControls {...props} stationSelectionRequest={0} />);
  expect(screen.queryByLabelText('Radar station')).not.toBeInTheDocument();
  view.rerender(<RadarControls {...props} stationSelectionRequest={1} selectingSite />);
  expect(screen.getByLabelText('Radar station')).toBeVisible();
  act(() => { jest.advanceTimersByTime(1); }); expect(scroll).not.toHaveBeenCalled();
  view.rerender(<RadarControls {...props} stationSelectionRequest={1} />);
  act(() => { jest.advanceTimersByTime(1); }); expect(scroll).toHaveBeenCalledTimes(1);
  view.rerender(<RadarControls {...props} stationSelectionRequest={1} radar={{ ...radar, frameIndex: 0 }} />);
  act(() => { jest.advanceTimersByTime(1000); }); expect(scroll).toHaveBeenCalledTimes(1);
});

test('a station choice made before remount reveals the prompt without changing code-only options', () => {
  HTMLElement.prototype.scrollIntoView = jest.fn();
  localStorage.setItem('tm.ui.radarCollapsed', 'true');
  render(<RadarControls radar={radar} selectedSite="KNQA" stationNeedsRender stationSelectionRequest={3} />);
  expect(screen.getByLabelText('Radar station')).toBeVisible();
  expect(within(screen.getByLabelText('Radar station')).getAllByRole('option').map((option) => option.textContent)).toEqual(['Auto', 'KLSX', 'KNQA']);
  expect(screen.getByRole('region', { name: 'Load selected radar' })).toBeVisible();
});

test.each([
  [null, 'Preparing KNQA radar…'],
  [{ status: 'pending', current: 0, total: 0 }, 'Queued for KNQA radar…'],
  [{ status: 'queued', current: 0, total: 0 }, 'Queued for KNQA radar…'],
  [{ status: 'running', current: 0, total: 0 }, 'Preparing KNQA radar…'],
  [{ status: 'running', current: 99, total: 11 }, 'Loading KNQA radar · 11/11…'],
  [{ status: 'running', current: -2, total: 11 }, 'Loading KNQA radar · 1/11…'],
])('load progress describes queue/preparation and bounds positive counters (%j)', (progress, label) => {
  render(<RadarControls radar={{ ...radar, rendering: true, progress }} selectedSite="KNQA" stationNeedsRender />);
  const card = screen.getByRole('region', { name: 'Load selected radar' });
  expect(within(card).getByRole('status')).toHaveTextContent(label as string);
  expect(card).not.toHaveTextContent('1/0');
});

test('new renders default to analysis 4096 and maximum 8192 is an explicit bounded choice', async () => {
  const start = jest.fn();
  render(<RadarControls radar={{ ...radar, render: start }} selectedSite="KNQA" stationNeedsRender />);
  fireEvent.click(screen.getByText('Render settings', { exact: true }));
  const menu = screen.getByLabelText('Radar render quality');
  expect(menu).toHaveValue('analysis');
  expect(within(menu).getByRole('option', { name: 'Analysis · 4096 px' })).toBeInTheDocument();
  expect(within(menu).getByRole('option', { name: 'Maximum · 8192 px (slower/larger)' })).toBeInTheDocument();
  fireEvent.change(menu, { target: { value: 'maximum' } });
  expect(screen.getByText('Maximum is slower and produces larger files. It uses the configured server frame limit; omitted and failed volumes are recorded in Radar details.')).toBeVisible();
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Load KNQA radar' })); });
  expect(start).toHaveBeenCalledWith(expect.objectContaining({ site: 'KNQA', quality: 'maximum' }));
});

test('legacy analysis loops retain their recorded 2000px resolution in details', () => {
  render(<RadarControls radar={{ ...radar, loop: { ...radar.loop, quality: 'analysis', render_px: 2000 } }} />);
  expect(screen.getByText(/^Loaded/)).toHaveTextContent('KLSX · 2000px');
  fireEvent.click(screen.getByText('Radar details', { exact: true }));
  const details = screen.getByText('Radar details', { exact: true }).closest('details')!;
  expect(within(details).getByText('Analysis · 2000 px')).toBeVisible();
  expect(details).not.toHaveTextContent('4096');
});

test('a new quality choice prompts explicit loading and scrolls once without relabeling a legacy loop', () => {
  const scroll = jest.fn(); HTMLElement.prototype.scrollIntoView = scroll;
  const start = jest.fn();
  const props = { radar: { ...radar, render: start, loop: { ...radar.loop, quality: 'analysis', render_px: 2000 } }, selectedSite: 'KLSX' };
  const view = render(<RadarControls {...props} />);
  expect(screen.queryByRole('region', { name: 'Load selected radar' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByText('Render settings', { exact: true }));
  fireEvent.change(screen.getByLabelText('Radar render quality'), { target: { value: 'maximum' } });
  expect(screen.getByText(/^Loaded/)).toHaveTextContent('KLSX · 2000px');
  expect(screen.getByText('Saved: 2000 px; requested: 8192 px. Load to apply the new quality.')).toBeVisible();
  expect(screen.getByRole('button', { name: 'Load KLSX radar' })).toBeVisible();
  expect(screen.queryByText('This saved loop uses a different area or event window.')).not.toBeInTheDocument();
  act(() => { jest.advanceTimersByTime(1); });
  expect(scroll).toHaveBeenCalledTimes(1);
  expect(start).not.toHaveBeenCalled();
  view.rerender(<RadarControls {...props} radar={{ ...props.radar, frameIndex: 0 }} />);
  act(() => { jest.advanceTimersByTime(1000); });
  expect(scroll).toHaveBeenCalledTimes(1);
  view.rerender(<RadarControls {...props} radar={{ ...props.radar, loop: { ...props.radar.loop, loop_id: 'another-history-loop' } }} />);
  expect(screen.queryByRole('region', { name: 'Load selected radar' })).not.toBeInTheDocument();
});

test('HD details distinguish capped volumes from failed attempts and retain actual raster and native sampling', () => {
  const processing = { mode: 'raw', actual_tilt: .5, requested_tilt: .5, tilt_fallback: false, sweep_start_time: '2025-03-15T02:01:00Z', native_gate_spacing_m: 250, native_ray_spacing_degrees: .5, render_width_px: 8192, render_height_px: 6144, render_meters_per_pixel: { x: 40, y: 41 }, projected_meters_per_pixel: { x: 50, y: 51 } };
  const frame = { time_utc: '2025-03-15T02:00:00Z', processing_by_field: { reflectivity: processing } };
  render(<RadarControls radar={{ ...radar, loop: { ...radar.loop, quality: 'maximum', render_px: 8192, frames: Array.from({ length: 22 }, () => frame), frame_count: 22, frames_available: 60, frames_attempted: 24, frames_failed: 2, frame_limit: { requested: 120, effective: 24, quality_cap: 24 }, incomplete: true, truncated: true } }} />);
  expect(screen.getByText('Some source volumes could not be rendered. See Radar details.')).toBeVisible();
  expect(screen.getByText('Maximum · 8192 px')).not.toBeVisible();
  fireEvent.click(screen.getByText('Radar details', { exact: true }));
  expect(screen.getByText('22 rendered / 60 available')).toBeVisible();
  expect(screen.getByText('24 attempted · 2 failed')).toBeVisible();
  expect(screen.getByText('24 effective / 120 requested · quality cap 24')).toBeVisible();
  expect(screen.getByText('Native gate spacing: 250 m · rays 0.5°')).toBeVisible();
  expect(screen.getByText('Raster: 8192 × 6144 px')).toBeVisible();
  expect(screen.getByText('Ground pixel size at station: ≈40 × 41 m')).toBeVisible();
  expect(screen.getByText('Projected pixel size: 50 × 51 m')).toBeVisible();
});

test('velocity extrema disclose whole-sweep scope and values outside the fixed legend without claiming domain-only statistics', () => {
  const processing = { mode: 'dealiased', actual_tilt: .5, requested_tilt: .5, tilt_fallback: false, sweep_start_time: '2025-03-15T02:01:00Z', native_value_min: -29, native_value_max: 29, rendered_value_min: -85, rendered_value_max: 92, out_of_scale_gate_count: 12, valid_gate_count: 1000, value_statistics_scope: 'entire_selected_sweep' };
  render(<RadarControls radar={{ ...radar, field: 'velocity', loop: { ...radar.loop, fields: ['velocity'], field_meta: { velocity: { units: 'm/s' } }, frames: [{ time_utc: '2025-03-15T02:00:00Z', processing_by_field: { velocity: processing } }] } }} />);
  fireEvent.click(screen.getByText('Radar details', { exact: true }));
  expect(screen.getByText('Value statistics cover the entire selected sweep, including areas outside the displayed domain.')).toBeVisible();
  expect(screen.getByText('Decoded native values: -29 to 29 m/s')).toBeVisible();
  expect(screen.getByText('Rendered values: -85 to 92 m/s')).toBeVisible();
  expect(screen.getByText('12 of 1000 valid sweep gates outside the fixed legend range.')).toBeVisible();
});

test('correlation extrema keep sub-tenth precision in the recorded value details', () => {
  const processing = { mode: 'raw', actual_tilt: .5, requested_tilt: .5, tilt_fallback: false, native_value_min: .986, native_value_max: 1.003, rendered_value_min: .986, rendered_value_max: 1.003 };
  render(<RadarControls radar={{ ...radar, field: 'cc', loop: { ...radar.loop, fields: ['cc'], frames: [{ time_utc: '2025-03-15T02:00:00Z', processing_by_field: { cc: processing } }] } }} />);
  fireEvent.click(screen.getByText('Radar details', { exact: true }));
  expect(screen.getByText('Decoded native values: 0.986 to 1.003')).toBeVisible();
  expect(screen.getByText('Rendered values: 0.986 to 1.003')).toBeVisible();
});

test('a regular product chip uses the atomic single-product action even for the already active left field', () => {
  const showProduct = jest.fn(), setField = jest.fn(), setCompare = jest.fn();
  render(<RadarControls radar={{ ...radar, compare: true, showProduct, setField, setCompare, loop: { ...radar.loop, fields: ['reflectivity','velocity'] } }} />);
  expect(showProduct).not.toHaveBeenCalled();
  fireEvent.click(within(screen.getByLabelText('Displayed radar product')).getByRole('button', { name: 'Reflectivity' }));
  expect(showProduct).toHaveBeenCalledWith('reflectivity');
  expect(setField).not.toHaveBeenCalled(); expect(setCompare).not.toHaveBeenCalled();
});

test('the isolated-fixture fallback changes the product and exits comparison', () => {
  const setField = jest.fn(), setCompare = jest.fn();
  render(<RadarControls radar={{ ...radar, compare: true, setField, setCompare, loop: { ...radar.loop, fields: ['reflectivity','velocity'] } }} />);
  fireEvent.click(within(screen.getByLabelText('Displayed radar product')).getByRole('button', { name: 'Velocity' }));
  expect(setField).toHaveBeenCalledWith('velocity');
  expect(setCompare).toHaveBeenCalledWith(false);
});

test('active comparison stays visible in a collapsed radar panel until its explicit single-product action', () => {
  localStorage.setItem('tm.ui.radarCollapsed', 'true');
  const showProduct = jest.fn();
  render(<RadarControls radar={{ ...radar, compare: true, showProduct }} />);
  expect(screen.queryByLabelText('Radar station')).not.toBeInTheDocument();
  const mode = screen.getByRole('status', { name: 'Radar comparison mode' });
  expect(mode).toHaveTextContent('Left: Reflectivity · Right: Velocity');
  expect(showProduct).not.toHaveBeenCalled();
  fireEvent.click(within(mode).getByRole('button', { name: 'Single product' }));
  expect(showProduct).toHaveBeenCalledWith('reflectivity');
});

test('the explicit comparison left selector changes only the comparison product pair', () => {
  const showProduct = jest.fn(), setField = jest.fn(), setCompare = jest.fn();
  render(<RadarControls radar={{ ...radar, compare: true, showProduct, setField, setCompare, loop: { ...radar.loop, fields: ['reflectivity','velocity'] } }} />);
  fireEvent.change(screen.getByLabelText('Radar comparison left product'), { target: { value: 'velocity' } });
  expect(setField).toHaveBeenCalledWith('velocity');
  expect(showProduct).not.toHaveBeenCalled(); expect(setCompare).not.toHaveBeenCalled();
});

test('rebuild is an explicit one-shot option and never starts work merely by checking it', async () => {
  const start = jest.fn();
  render(<RadarControls radar={{ ...radar, render: start }} selectedSite="KNQA" stationNeedsRender />);
  fireEvent.click(screen.getByText('Render settings', { exact: true }));
  const rebuild = screen.getByLabelText('Rebuild from source');
  expect(rebuild).not.toBeChecked();
  fireEvent.click(rebuild);
  expect(start).not.toHaveBeenCalled();
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Load KNQA radar' })); });
  expect(start.mock.calls[0][0]).toMatchObject({ site: 'KNQA', force_refresh: true });
  expect(rebuild).not.toBeChecked();
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Load KNQA radar' })); });
  expect(start.mock.calls[1][0]).not.toHaveProperty('force_refresh');
});

test('station discovery cannot block the saved movie or current station and keeps a stable feedback row', () => {
  const togglePlay = jest.fn(), onToggleStations = jest.fn();
  const props = { radar: { ...radar, candidates: null, sitesLoading: true, playing: false, togglePlay }, selectedSite: 'KLSX', onToggleStations };
  const view = render(<RadarControls {...props} />);
  const status = screen.getByRole('status', { name: 'Radar station availability' });
  expect(status).toHaveTextContent('Checking station locations…');
  expect(screen.getByRole('button', { name: 'Show radar stations' })).toBeDisabled();
  expect(screen.getByLabelText('Radar station')).toHaveValue('KLSX');
  expect(screen.getByLabelText('Radar station')).toBeEnabled();
  fireEvent.click(screen.getByRole('button', { name: 'Play' }));
  expect(togglePlay).toHaveBeenCalledTimes(1);
  view.rerender(<RadarControls {...props} radar={{ ...props.radar, sitesLoading: false, candidates: { ...candidates, candidates: [{ icao: 'KLSX', lat:38.7,lon:-90.7 }] } }} />);
  expect(screen.getByRole('status', { name: 'Radar station availability' })).toBe(status);
  expect(status).toBeEmptyDOMElement();
  fireEvent.click(screen.getByRole('button', { name: 'Show radar stations' }));
  expect(onToggleStations).toHaveBeenCalledTimes(1);
});

test('unavailable station locations show the API error without disabling saved playback', () => {
  render(<RadarControls radar={{ ...radar, candidates: null, sitesLoading: false, error: 'Station discovery is temporarily unavailable.', playing: false }} selectedSite="KLSX" onToggleStations={jest.fn()} />);
  expect(screen.getByRole('status', { name: 'Radar station availability' })).toHaveTextContent('Station locations unavailable.');
  expect(screen.getByRole('alert')).toHaveTextContent('Station discovery is temporarily unavailable.');
  expect(screen.getByRole('button', { name: 'Show radar stations' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Play' })).toBeEnabled();
});

test('a resumed job caption uses its recorded station before selected-site restoration finishes', () => {
  render(<RadarControls radar={{ ...radar, rendering: true, renderSite: 'KNQA', progress: { status: 'pending', current: 0, total: 0 } }} selectedSite="KLSX" />);
  const card = screen.getByRole('region', { name: 'Load selected radar' });
  expect(within(card).getByRole('status')).toHaveTextContent('Queued for KNQA radar…');
  expect(card).not.toHaveTextContent('Queued for KLSX');
  expect(screen.getByLabelText('Radar station')).toHaveValue('KLSX');
});

const filterCapability = { supported:true, options:[10,15,20] };
function filteredLoop() { return { ...radar.loop, display_tiles:{ weak_echo_filter:filterCapability } }; }
const appliedFilter = { ...filterCapability, loopId:'saved', frameIndex:0, floor:15 };

test('supported reflectivity cutoff is personal/display-only and the legend reports the applied rather than requested value', () => {
  const setReflectivityFloor=jest.fn(),start=jest.fn();
  render(<RadarControls radar={{...radar,loop:filteredLoop(),reflectivityFloor:20,reflectivityDisplay:appliedFilter,setReflectivityFloor,render:start,legendUrl:()=>'/legend.png'}} />);
  const menu=screen.getByLabelText('Minimum reflectivity');
  expect(menu).toHaveValue('20');expect(menu).toBeEnabled();
  expect(screen.getByText('Weak-echo cutoff: 15 dBZ')).toBeVisible();
  expect(screen.queryByText('Weak-echo cutoff: 20 dBZ')).not.toBeInTheDocument();
  fireEvent.change(menu,{target:{value:'0'}});
  expect(setReflectivityFloor).toHaveBeenCalledWith(0);expect(start).not.toHaveBeenCalled();
  expect(screen.getByText('Hides weak echoes and some light precipitation. Off restores all returns.')).toBeVisible();
});

test('right-side reflectivity has the cutoff control and badge without labeling the velocity legend filtered', () => {
  render(<RadarControls radar={{...radar,field:'velocity',compare:true,compareField:'reflectivity',loop:{...filteredLoop(),fields:['velocity','reflectivity']},reflectivityFloor:15,reflectivityDisplay:appliedFilter,setReflectivityFloor:jest.fn(),legendUrl:()=>'/legend.png'}} />);
  expect(screen.getByLabelText('Minimum reflectivity')).toBeEnabled();
  expect(screen.getByAltText('Velocity legend').closest('.radar-legend')).not.toHaveTextContent('Weak-echo cutoff');
  expect(screen.getByAltText('Reflectivity right comparison legend').closest('.radar-legend')).toHaveTextContent('Weak-echo cutoff: 15 dBZ');
});

test.each(['velocity','cc','zdr'])('a single %s product never exposes a reflectivity control', (field) => {
  render(<RadarControls radar={{...radar,field,loop:{...filteredLoop(),fields:[field]},reflectivityDisplay:appliedFilter}} />);
  expect(screen.queryByLabelText('Minimum reflectivity')).not.toBeInTheDocument();
});

test('legacy rasters stay explicitly unfiltered even if old applied-filter state remains', () => {
  render(<RadarControls radar={{...radar,reflectivityFloor:20,reflectivityDisplay:appliedFilter,setReflectivityFloor:jest.fn(),legendUrl:()=>'/legend.png'}} />);
  expect(screen.getByLabelText('Minimum reflectivity')).toBeDisabled();
  expect(screen.getByRole('note')).toHaveTextContent('This saved raster cannot apply a display cutoff; showing unfiltered returns.');
  expect(screen.queryByText(/Weak-echo cutoff:/)).not.toBeInTheDocument();
  expect(screen.getByAltText('Reflectivity legend').closest('.radar-legend')).toHaveTextContent('Unfiltered');
});

test('unsupported prepared metadata overrides an optimistic descriptor and never claims filtering', () => {
  render(<RadarControls radar={{...radar,loop:filteredLoop(),reflectivityDisplay:{...appliedFilter,floor:0,supported:false,unsupported_reason:'Unknown saved color scale.'},setReflectivityFloor:jest.fn(),legendUrl:()=>'/legend.png'}} />);
  expect(screen.getByLabelText('Minimum reflectivity')).toBeDisabled();
  expect(screen.getByRole('note')).toHaveTextContent('Unknown saved color scale.');
  expect(screen.queryByText(/Weak-echo cutoff:/)).not.toBeInTheDocument();
});
