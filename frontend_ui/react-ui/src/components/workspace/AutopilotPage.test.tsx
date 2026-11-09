import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { AutopilotPage, newAutomationActivity, newAutomationPolicy, policyErrors } from './AutopilotPage';
import { AutomationPolicy, automationAPI } from '../../services/workspace';
import { domainsAPI, projectsAPI } from '../../services/api';
import { useIdentity } from '../../context/TeamContext';

jest.mock('react-router-dom', () => {
  (globalThis as any).TextEncoder = require('util').TextEncoder;
  return jest.requireActual('react-router');
});
jest.mock('react-leaflet', () => ({ MapContainer: () => null, TileLayer: () => null, GeoJSON: () => null, useMap: jest.fn() }));
jest.mock('../../context/TeamContext', () => ({ useIdentity: jest.fn() }));
jest.mock('./WorkspaceNav', () => ({ WorkspaceNav: () => null, time: (value: unknown) => String(value || 'Not reported') }));
jest.mock('../../services/api', () => ({ domainsAPI: { get: jest.fn() }, projectsAPI: { list: jest.fn() } }));
jest.mock('../../services/workspace', () => ({ automationAPI: {
  policies: jest.fn(), status: jest.fn(), runs: jest.fn(), save: jest.fn(),
  preview: jest.fn(), pause: jest.fn(), evaluate: jest.fn(), cancel: jest.fn(), retry: jest.fn(),
} }));

const actor = { id: 'analyst:owner', name: 'Owner', is_admin: false };
const area: GeoJSON.FeatureCollection = { type: 'FeatureCollection', features: [{
  type: 'Feature', properties: {}, geometry: { type: 'Polygon', coordinates: [[
    [-98, 35], [-97, 35], [-97, 36], [-98, 36], [-98, 35],
  ]] },
}] };
function policy(enabled = false): AutomationPolicy {
  return { id: 'policy-one', revision: 4, owner_id: actor.id, owner_name: actor.name,
    name: 'Tornado area', enabled, aoi: area, aoi_name: 'Oklahoma area',
    day1: { enabled: true, probability: 10 }, day2: { enabled: false, probability: 5 },
    limits: { max_results_per_run: 200, max_runtime_seconds: 1800, max_runs_per_day: 3, max_requests_per_day: 100 },
    collection: { min_likes: 0, media_required: true, location_keywords: [] } };
}
function result(value: any) { return { data: { success: true, ...value } }; }
function mount() { return render(<MemoryRouter><AutopilotPage /></MemoryRouter>); }

beforeEach(() => {
  jest.resetAllMocks();
  (useIdentity as jest.Mock).mockReturnValue({ actor });
  (automationAPI.policies as jest.Mock).mockResolvedValue(result({ policies: [] }));
  (automationAPI.status as jest.Mock).mockResolvedValue(result({ status: { scheduler_enabled: true, enabled_policies: 0 } }));
  (automationAPI.runs as jest.Mock).mockResolvedValue(result({ runs: [] }));
  (automationAPI.preview as jest.Mock).mockResolvedValue(result({ preview: {
    state: 'qualified', matches: [], run_domain: area, area_km2: 100,
    reason: 'Tornado probability intersects the configured area', will_spend: false,
  } }));
  (projectsAPI.list as jest.Mock).mockResolvedValue(result({ projects: [{ id: 'project-one', key: 'project-one', name: 'Existing event' }] }));
  (domainsAPI.get as jest.Mock).mockResolvedValue(result({ domain: { geojson: area, executed_at: '2026-11-08T00:00:00Z' } }));
  (automationAPI.save as jest.Mock).mockImplementation(async (draft) => result({ policy: { ...draft, id: draft.id || 'new-policy', revision: (draft.revision || 0) + 1, owner_id: actor.id } }));
});

test('a new policy stays disabled and preview does not save, enable, or dispatch collection', async () => {
  mount();
  await screen.findByText(/No policies yet/);
  expect(screen.getByRole('checkbox', { name: 'Day 1 tornado outlook' })).toBeChecked();
  expect(screen.getByRole('checkbox', { name: 'Day 2 tornado outlook' })).not.toBeChecked();
  fireEvent.change(screen.getByRole('textbox', { name: 'Policy name' }), { target: { value: 'New monitored area' } });
  fireEvent.change(screen.getByRole('combobox', { name: 'Use an executed project area' }), { target: { value: 'project-one' } });
  fireEvent.click(screen.getByRole('button', { name: 'Use project area' }));
  await waitFor(() => expect(domainsAPI.get).toHaveBeenCalledWith('project-one'));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Preview intersection' })).toBeEnabled());
  fireEvent.click(screen.getByRole('button', { name: 'Preview intersection' }));
  await screen.findByText('Preview completed without collecting tweets.');
  expect(automationAPI.preview).toHaveBeenCalledWith(expect.objectContaining({ enabled: false, aoi: area }));
  expect(automationAPI.save).not.toHaveBeenCalled();
  expect(automationAPI.evaluate).not.toHaveBeenCalled();
  expect(screen.queryByRole('button', { name: 'Enable policy' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Save disabled draft' }));
  await screen.findByText('Disabled draft saved. It will not collect tweets.');
  expect(automationAPI.save).toHaveBeenCalledWith(expect.objectContaining({ enabled: false }));
  expect(screen.getByRole('button', { name: 'Enable policy' })).toBeDisabled();
  expect(automationAPI.evaluate).not.toHaveBeenCalled();
});

test('Day 1 and Day 2 toggles and tornado thresholds remain independent in preview requests', async () => {
  (automationAPI.policies as jest.Mock).mockResolvedValue(result({ policies: [policy()] }));
  mount();
  fireEvent.click(await screen.findByRole('button', { name: 'View / edit' }));
  const day1 = screen.getByRole('checkbox', { name: 'Day 1 tornado outlook' });
  const day2 = screen.getByRole('checkbox', { name: 'Day 2 tornado outlook' });
  fireEvent.click(day2);
  const thresholds = screen.getAllByRole('combobox', { name: 'Minimum tornado probability' });
  fireEvent.change(thresholds[0], { target: { value: '5' } });
  fireEvent.change(thresholds[1], { target: { value: '10' } });
  fireEvent.click(screen.getByRole('button', { name: 'Preview intersection' }));
  await waitFor(() => expect(automationAPI.preview).toHaveBeenLastCalledWith(expect.objectContaining({
    day1: { enabled: true, probability: 5 }, day2: { enabled: true, probability: 10 }, enabled: false,
  })));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Preview intersection' })).toBeEnabled());
  fireEvent.click(day1);
  expect(day2).toBeChecked();
  fireEvent.click(screen.getByRole('button', { name: 'Preview intersection' }));
  await waitFor(() => expect(automationAPI.preview).toHaveBeenLastCalledWith(expect.objectContaining({
    day1: { enabled: false, probability: 5 }, day2: { enabled: true, probability: 10 },
  })));
  expect(automationAPI.evaluate).not.toHaveBeenCalled();
});

test('pausing an open policy uses the returned revision for the next save', async () => {
  let server = policy(true);
  (automationAPI.policies as jest.Mock).mockImplementation(async () => result({ policies: [server] }));
  (automationAPI.pause as jest.Mock).mockImplementation(async () => {
    server = { ...server, enabled: false, revision: 5 };
    return result({ policy: server });
  });
  (automationAPI.save as jest.Mock).mockImplementation(async (draft) => {
    if (draft.revision !== server.revision) throw { response: { status: 412, data: { error: 'Stale policy revision' } } };
    server = { ...draft, revision: 6 };
    return result({ policy: server });
  });
  mount();
  fireEvent.click(await screen.findByRole('button', { name: 'View / edit' }));
  fireEvent.click(screen.getByRole('button', { name: 'Pause policy' }));
  await screen.findByText('Policy paused. Pending work and its active collection are being stopped.');
  expect(automationAPI.pause).toHaveBeenCalledWith('policy-one', 4);
  fireEvent.change(screen.getByRole('textbox', { name: 'Policy name' }), { target: { value: 'Revised area policy' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save disabled draft' }));
  await screen.findByText('Disabled draft saved. It will not collect tweets.');
  expect(automationAPI.save).toHaveBeenCalledWith(expect.objectContaining({ revision: 5, name: 'Revised area policy', enabled: false }));
  expect(screen.queryByText('Stale policy revision')).not.toBeInTheDocument();
});

test('the owner can cancel a run while it is dispatching', async () => {
  (automationAPI.policies as jest.Mock).mockResolvedValue(result({ policies: [policy(true)] }));
  let run = { id: 'run-one', policy_id: 'policy-one', policy_name: 'Launch in progress', state: 'dispatching', created_at: '2026-11-08T12:00:00Z' };
  (automationAPI.runs as jest.Mock).mockImplementation(async () => result({ runs: [run] }));
  (automationAPI.cancel as jest.Mock).mockImplementation(async () => { run = { ...run, state: 'cancelled' }; return result({ run }); });
  mount();
  const row = (await screen.findByText('dispatching')).closest('tr')!;
  fireEvent.click(within(row).getByRole('button', { name: 'Cancel' }));
  await waitFor(() => expect(automationAPI.cancel).toHaveBeenCalledWith('run-one'));
  await screen.findByText('cancelled');
});

async function configureNewArea() {
  fireEvent.change(screen.getByRole('textbox', { name: 'Policy name' }), { target: { value: 'Activity event' } });
  fireEvent.change(screen.getByRole('combobox', { name: 'Use an executed project area' }), { target: { value: 'project-one' } });
  fireEvent.click(screen.getByRole('button', { name: 'Use project area' }));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Preview intersection' })).toBeEnabled());
}

test('new activity policies have separate readable quiet and hard limits and preview never arms them', async () => {
  mount();
  await screen.findByText(/No policies yet/);
  expect(screen.getByRole('checkbox', { name: 'Follow tornado activity' })).toBeChecked();
  expect(screen.getByRole('checkbox', { name: 'Also allow Day 1 / Day 2 outlooks to start a run' })).not.toBeChecked();
  expect(screen.getByRole('checkbox', { name: 'Day 1 tornado outlook' })).toBeDisabled();
  expect(screen.getByRole('spinbutton', { name: 'Hard maximum runtime per run' })).toHaveValue(12);
  expect(screen.getByRole('spinbutton', { name: 'Quiet period after qualifying activity' })).toHaveValue(1);
  await configureNewArea();
  fireEvent.change(screen.getByRole('spinbutton', { name: 'Hard maximum runtime per run' }), { target: { value: '6' } });
  fireEvent.change(screen.getByRole('combobox', { name: 'Quiet period after qualifying activity unit' }), { target: { value: 'minutes' } });
  expect(screen.getByRole('spinbutton', { name: 'Quiet period after qualifying activity' })).toHaveValue(60);
  fireEvent.change(screen.getByRole('spinbutton', { name: 'Quiet period after qualifying activity' }), { target: { value: '90' } });
  fireEvent.change(screen.getByRole('combobox', { name: 'Tornado report maximum age unit' }), { target: { value: 'minutes' } });
  fireEvent.change(screen.getByRole('spinbutton', { name: 'Tornado report maximum age' }), { target: { value: '30' } });
  fireEvent.click(screen.getByRole('button', { name: 'Preview intersection' }));
  await screen.findByText('Preview completed without collecting tweets.');
  expect(automationAPI.preview).toHaveBeenLastCalledWith(expect.objectContaining({ enabled: false, activity: {
    enabled: true, include_outlook: false, quiet_period_seconds: 5400,
    sources: { watches: true, warnings: true, discussions: true, reports: true },
    report_max_age_seconds: 1800, report_radius_km: 25, min_report_count: 1,
  }, limits: expect.objectContaining({ max_runtime_seconds: 21600 }) }));
  expect(automationAPI.save).not.toHaveBeenCalled();
  expect(automationAPI.evaluate).not.toHaveBeenCalled();
});

test('activity-only policies permit both outlook days off and require an enabled trigger', async () => {
  const current = { ...policy(), day1: { enabled: false, probability: 10 }, activity: newAutomationActivity() };
  (automationAPI.policies as jest.Mock).mockResolvedValue(result({ policies: [current] }));
  mount();
  fireEvent.click(await screen.findByRole('button', { name: 'View / edit' }));
  expect(screen.getByRole('button', { name: 'Preview intersection' })).toBeEnabled();
  for (const name of ['Official tornado watches','NWS tornado warnings','SPC discussions concerning a tornado watch','Fresh typed tornado reports']) fireEvent.click(screen.getByRole('checkbox', { name }));
  expect(screen.getByRole('button', { name: 'Preview intersection' })).toBeDisabled();
  expect(screen.getByText('Choose at least one tornado activity source or include outlooks.')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('checkbox', { name: 'Also allow Day 1 / Day 2 outlooks to start a run' }));
  expect(screen.getByText('Enable Day 1, Day 2, or both outlook windows.')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('checkbox', { name: 'Day 2 tornado outlook' }));
  expect(screen.getByRole('button', { name: 'Preview intersection' })).toBeEnabled();
  expect(automationAPI.evaluate).not.toHaveBeenCalled();
});

test('legacy outlook policies preserve their runtime until the analyst chooses activity timing', async () => {
  (automationAPI.policies as jest.Mock).mockResolvedValue(result({ policies: [policy()] }));
  mount();
  fireEvent.click(await screen.findByRole('button', { name: 'View / edit' }));
  expect(screen.getByRole('checkbox', { name: 'Follow tornado activity' })).not.toBeChecked();
  expect(screen.getByRole('checkbox', { name: 'Day 1 tornado outlook' })).toBeEnabled();
  expect(screen.queryByRole('spinbutton', { name: 'Quiet period after qualifying activity' })).not.toBeInTheDocument();
  fireEvent.change(screen.getByRole('combobox', { name: 'Hard maximum runtime per run unit' }), { target: { value: 'minutes' } });
  expect(screen.getByRole('spinbutton', { name: 'Hard maximum runtime per run' })).toHaveValue(30);
  fireEvent.click(screen.getByRole('button', { name: 'Save disabled draft' }));
  await screen.findByText('Disabled draft saved. It will not collect tweets.');
  expect(automationAPI.save).toHaveBeenLastCalledWith(expect.objectContaining({ enabled: false, limits: expect.objectContaining({ max_runtime_seconds: 1800 }) }));
  expect((automationAPI.save as jest.Mock).mock.calls[0][0].activity).toBeUndefined();
});

test('changing activity timing requires a fresh preview and enabling confirmation', async () => {
  (automationAPI.policies as jest.Mock).mockResolvedValue(result({ policies: [{ ...policy(), activity: newAutomationActivity() }] }));
  mount();
  fireEvent.click(await screen.findByRole('button', { name: 'View / edit' }));
  fireEvent.click(screen.getByRole('button', { name: 'Preview intersection' }));
  await screen.findByText('Preview completed without collecting tweets.');
  fireEvent.click(screen.getByRole('checkbox', { name: 'I authorize automatic collection for this policy within the limits above.' }));
  expect(screen.getByRole('button', { name: 'Enable policy' })).toBeEnabled();
  fireEvent.change(screen.getByRole('spinbutton', { name: 'Quiet period after qualifying activity' }), { target: { value: '2' } });
  expect(screen.getByRole('button', { name: 'Enable policy' })).toBeDisabled();
  expect(screen.getByRole('checkbox', { name: 'I authorize automatic collection for this policy within the limits above.' })).not.toBeChecked();
  expect(automationAPI.save).not.toHaveBeenCalled();
});

test('preview and run history show authoritative stop deadlines and unavailable source checks', async () => {
  (automationAPI.policies as jest.Mock).mockResolvedValue(result({ policies: [{ ...policy(), activity: newAutomationActivity() }] }));
  (automationAPI.preview as jest.Mock).mockResolvedValue(result({ preview: {
    state: 'qualified', matches: [], run_domain: area, area_km2: 100, reason: 'Typed tornado warning intersects area', will_spend: false,
    signals: [{ id: 'tor-warning', kind: 'warnings', title: 'Tornado warning for the test area', issued: '2026-11-08T16:00:00Z', valid: '2026-11-08T16:00:00Z', expire: '2026-11-08T16:30:00Z' }],
    source_status: [{ source: 'warnings', state: 'available', reason: 'One qualifying tornado warning' }, { source: 'discussions', state: 'unavailable', reason: 'Discussion feed temporarily unavailable' }],
    timing: { mode: 'activity', quiet_period_seconds: 3600, hard_max_runtime_seconds: 43200, projected_stop: '2026-11-08T17:00:00Z', hard_stop: '2026-11-09T04:00:00Z', stop_reason: 'quiet_period' },
  } }));
  (automationAPI.runs as jest.Mock).mockResolvedValue(result({ runs: [{ id: 'event-run', policy_id: 'policy-one', policy_name: 'Event run', state: 'running', created_at: '2026-11-08T16:00:00Z', last_activity_at: '2026-11-08T16:20:00Z', quiet_deadline: '2026-11-08T17:20:00Z', hard_deadline: '2026-11-09T04:00:00Z', effective_stop: '2026-11-08T17:20:00Z', stop_reason: 'quiet_period' }] }));
  mount();
  fireEvent.click(await screen.findByRole('button', { name: 'View / edit' }));
  fireEvent.click(screen.getByRole('button', { name: 'Preview intersection' }));
  const timing = await screen.findByRole('region', { name: 'Preview timing' });
  expect(timing).toHaveTextContent('2026-11-08T17:00:00Z');
  expect(timing).toHaveTextContent('2026-11-09T04:00:00Z');
  expect(timing).toHaveTextContent('12 hours');
  expect(screen.getByRole('region', { name: 'Qualifying tornado signals' })).toHaveTextContent('Tornado warning for the test area');
  expect(screen.getByRole('region', { name: 'Tornado source checks' })).toHaveTextContent('Discussion feed temporarily unavailable');
  const row = screen.getByText('Event run').closest('tr')!;
  expect(row).toHaveTextContent('Last qualifying activity');
  expect(row).toHaveTextContent('2026-11-08T16:20:00Z');
  expect(row).toHaveTextContent('2026-11-08T17:20:00Z');
  expect(automationAPI.evaluate).not.toHaveBeenCalled();
});

test('activity timing bounds reject unsafe durations and report criteria', () => {
  const valid = { ...newAutomationPolicy(), name: 'Activity policy', aoi: area };
  expect(policyErrors(valid)).toEqual([]);
  for (const activity of [
    { ...valid.activity!, quiet_period_seconds: 599 }, { ...valid.activity!, quiet_period_seconds: 21601 },
    { ...valid.activity!, report_max_age_seconds: 7201 }, { ...valid.activity!, report_radius_km: 0 },
    { ...valid.activity!, min_report_count: 21 },
  ]) expect(policyErrors({ ...valid, activity }).length).toBeGreaterThan(0);
  expect(policyErrors({ ...valid, limits: { ...valid.limits, max_runtime_seconds: 86401 } })).toContain('Hard maximum runtime must be from 1 minute to 24 hours.');
});

test('a pending source preview keeps policy switching locked so results cannot appear under another policy', async () => {
  (automationAPI.policies as jest.Mock).mockResolvedValue(result({ policies: [policy(), { ...policy(), id: 'policy-two', name: 'Other area' }] }));
  let finish!: (value: unknown) => void;
  (automationAPI.preview as jest.Mock).mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  mount();
  fireEvent.click((await screen.findAllByRole('button', { name: 'View / edit' }))[0]);
  fireEvent.click(screen.getByRole('button', { name: 'Preview intersection' }));
  await waitFor(() => expect(automationAPI.preview).toHaveBeenCalled());
  const switchButtons = [...screen.getAllByRole('button', { name: 'View / edit' }), screen.getByRole('button', { name: 'New disabled policy' })];
  const locked = switchButtons.every((button) => button.hasAttribute('disabled'));
  fireEvent.click(screen.getByRole('button', { name: 'New disabled policy' }));
  const retainedPolicy = (screen.getByRole('textbox', { name: 'Policy name' }) as HTMLInputElement).value;
  finish(result({ preview: { state: 'clear', matches: [], run_domain: area, reason: 'No qualifying signals', will_spend: false } }));
  await screen.findByText('Preview completed without collecting tweets.');
  expect(locked).toBe(true);
  expect(retainedPolicy).toBe('Tornado area');
  for (const button of switchButtons) expect(button).toBeEnabled();
});
