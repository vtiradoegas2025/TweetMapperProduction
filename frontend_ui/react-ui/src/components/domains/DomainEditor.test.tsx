import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { DomainEditor } from './DomainEditor';
import { useApp } from '../../context/AppContext';
import { domainsAPI } from '../../services/api';

jest.mock('../../context/AppContext', () => ({ useApp: jest.fn() }));
jest.mock('react-leaflet', () => ({ MapContainer: () => null, TileLayer: () => null, GeoJSON: () => null }));
jest.mock('./LayerTree', () => ({ LayerTree: () => null }));
jest.mock('../../services/api', () => ({ domainsAPI: { get: jest.fn(), export: jest.fn(), set: jest.fn() } }));

const feature = (name: string): GeoJSON.Feature => ({
  type: 'Feature', properties: { name }, geometry: { type: 'Point', coordinates: [-97, 35] },
});
const fc = (f: GeoJSON.Feature): GeoJSON.FeatureCollection => ({ type: 'FeatureCollection', features: [f] });
const oldFeature = feature('A'), newFeature = feature('B');
const dispatch = jest.fn();

beforeEach(() => {
  localStorage.clear();
  jest.clearAllMocks();
  (useApp as jest.Mock).mockReturnValue({
    dispatch,
    state: {
      currentProject: { key: 'p' }, activeDomain: { geojson: fc(oldFeature) },
      domainState: {
        layers: [{ key: 'A', name: 'A', geojson: fc(oldFeature) }, { key: 'B', name: 'B', geojson: fc(newFeature) }],
        selectedLayers: new Set(['A', 'B']), visibleLayers: new Set(['B']),
        collectionConfig: { mode: 'archive', start_time: '2026-03-01T00:00:00Z' }, executedAt: null,
      },
    },
  });
  // No initial backend selection: the current unsaved editor state stays intact.
  (domainsAPI.get as jest.Mock).mockResolvedValue({ data: { success: true, domain: null } });
  (domainsAPI.export as jest.Mock).mockImplementation(async (payload) => ({ data: {
    success: true, domain: { ...payload, executed_at: '2026-03-01T00:00:00Z' },
  } }));
  (domainsAPI.set as jest.Mock).mockImplementation(async (_key, domain) => ({ data: { success: true, domain } }));
});

async function execute() {
  render(<DomainEditor />);
  await act(async () => {});
  fireEvent.click(screen.getByRole('button', { name: 'Execute Domain' }));
  fireEvent.click(screen.getAllByRole('button', { name: 'Execute Domain' })[1]);
}

test('executing a revised selection refreshes the authoritative domain after persistence', async () => {
  await execute();
  await waitFor(() => expect(dispatch).toHaveBeenCalledWith({
    type: 'SET_DOMAIN', payload: expect.objectContaining({ geojson: fc(newFeature), executed_at: expect.any(String) }),
  }));
  expect((domainsAPI.set as jest.Mock).mock.calls[0][1].geojson).toEqual(fc(newFeature));
  expect((domainsAPI.set as jest.Mock).mock.calls[0][1].executed_at).toBeUndefined();
  expect((domainsAPI.export as jest.Mock).mock.invocationCallOrder[0]).toBeGreaterThan((domainsAPI.set as jest.Mock).mock.invocationCallOrder[0]);
  expect(dispatch).toHaveBeenCalledWith({ type: 'SET_MAP', payload: null });
});

test('a failed domain save does not lock the editor or publish the unsaved selection', async () => {
  (domainsAPI.set as jest.Mock).mockRejectedValue(new Error('Save unavailable'));
  await execute();
  await screen.findByText('Failed to execute: Save unavailable');
  expect(dispatch.mock.calls.some(([action]) => ['SET_DOMAIN', 'SET_EXECUTED_AT'].includes(action.type))).toBe(false);
});

test('saves current form dates rather than an older saved configuration', async () => {
  render(<DomainEditor />);
  await act(async () => {});
  fireEvent.change(document.querySelectorAll('input[type="datetime-local"]')[0], { target: { value: '2026-03-02T08:00' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save Layers' }));
  await waitFor(() => expect(domainsAPI.set).toHaveBeenCalledWith('p', expect.objectContaining({
    geojson: fc(newFeature), selected_layer_keys: ['B'],
    collection_config: expect.objectContaining({ start_time: new Date('2026-03-02T08:00').toISOString() }),
  })));
});

test('config-only changes persist with the unchanged authoritative geometry and execution', async () => {
  const app = (useApp as jest.Mock)();
  const executed = { geojson: fc(oldFeature), selected_layer_keys: ['A'], executed_at: '2026-03-01T00:00:00Z' };
  (useApp as jest.Mock).mockReturnValue({ ...app, state: { ...app.state, activeDomain: executed, domainStateLoaded: true } });
  render(<DomainEditor />);
  await act(async () => {});
  fireEvent.change(document.querySelectorAll('input[type="datetime-local"]')[0], { target: { value: '2026-03-03T08:00' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save Config' }));
  await screen.findByText('Collection configuration saved');
  expect(domainsAPI.set).toHaveBeenCalledWith('p', expect.objectContaining({
    geojson: fc(oldFeature), selected_layer_keys: ['A'], executed_at: executed.executed_at,
    collection_config: expect.objectContaining({ start_time: new Date('2026-03-03T08:00').toISOString() }),
  }));
});

test('failed execution after a successful draft save cannot create a browser execution timestamp', async () => {
  (domainsAPI.export as jest.Mock).mockRejectedValue(new Error('Execution unavailable'));
  await execute();
  await screen.findByText('Failed to execute: Execution unavailable');
  expect(dispatch.mock.calls.filter(([action]) => action.type === 'SET_EXECUTED_AT').map(([action]) => action.payload)).toEqual([null]);
});

test('invalid date ordering is rejected before a domain save or execution', async () => {
  render(<DomainEditor />);
  await act(async () => {});
  fireEvent.change(document.querySelectorAll('input[type="datetime-local"]')[1], { target: { value: '2026-02-01T08:00' } });
  fireEvent.click(screen.getByRole('button', { name: 'Execute Domain' }));
  expect(screen.getByText('End time must be after start time.')).toBeInTheDocument();
  expect(domainsAPI.set).not.toHaveBeenCalled();
  expect(domainsAPI.export).not.toHaveBeenCalled();
});
