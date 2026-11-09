import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import L from 'leaflet';
import { useMap } from 'react-leaflet';
import { warningsAPI } from '../../services/api';
import { WeatherOverlay } from './WeatherOverlay';

jest.mock('react-leaflet', () => ({ useMap: jest.fn() }));
jest.mock('../../services/api', () => ({ warningsAPI: { get: jest.fn() } }));
let map: L.Map;
let container: HTMLDivElement;
const eventWindow = { start: '2024-05-25T23:00:00Z', end: '2024-05-26T00:00:00Z' };
function response(event = 'Tornado Warning', extra = {}) {
  return { data: { success: true, count: 1, window: { ...eventWindow, source: 'client', mode: 'interval', ...extra },
    warnings: { type: 'FeatureCollection', features: [{ type: 'Feature', properties: { event }, geometry: {
      type: 'Polygon', coordinates: [[[-98, 35], [-97, 35], [-97, 36], [-98, 35]]],
    } }] } } };
}
beforeEach(() => {
  jest.clearAllMocks();
  (L.Browser as any).svg = true;
  container = document.createElement('div');
  document.body.appendChild(container);
  map = L.map(container).setView([35.5, -97.5], 9);
  (useMap as jest.Mock).mockReturnValue(map);
  (warningsAPI.get as jest.Mock).mockResolvedValue(response());
});
afterEach(() => { map.remove(); container.remove(); });

test('warning menu states its coverage limits and keeps per-type visibility across close/open', async () => {
  (warningsAPI.get as jest.Mock).mockResolvedValue(response('Tornado Warning', { truncated: true, unknown_validity_count: 1 }));
  render(<WeatherOverlay projectKey="event" eventWindow={eventWindow} />);
  fireEvent.click(screen.getByRole('button', { name: 'Warnings' }));
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Coverage is limited'));
  expect(screen.getByRole('status')).toHaveTextContent('not synchronized to the radar frame');
  expect(screen.getByRole('status')).toHaveTextContent('lack individual validity metadata');
  const checkbox = screen.getByRole('checkbox', { name: 'Tornado Warning (1)' });
  fireEvent.click(checkbox);
  expect(checkbox).not.toBeChecked();
  fireEvent.click(screen.getByRole('button', { name: 'Warnings' }));
  fireEvent.click(screen.getByRole('button', { name: 'Warnings' }));
  expect(screen.getByRole('checkbox', { name: 'Tornado Warning (1)' })).not.toBeChecked();
  expect(warningsAPI.get).toHaveBeenCalledTimes(1);
});

test('late warning response cannot populate another project map', async () => {
  let resolveOld: (value: unknown) => void = () => {};
  (warningsAPI.get as jest.Mock).mockReturnValueOnce(new Promise((resolve) => { resolveOld = resolve; }))
    .mockResolvedValueOnce(response('New Warning'));
  const view = render(<WeatherOverlay projectKey="old" eventWindow={eventWindow} />);
  fireEvent.click(screen.getByRole('button', { name: 'Warnings' }));
  view.rerender(<WeatherOverlay projectKey="new" eventWindow={eventWindow} />);
  fireEvent.click(screen.getByRole('button', { name: 'Warnings' }));
  await screen.findByRole('checkbox', { name: 'New Warning (1)' });
  await act(async () => { resolveOld(response('Old Warning')); });
  expect(screen.queryByRole('checkbox', { name: 'Old Warning (1)' })).not.toBeInTheDocument();
  expect(screen.getByRole('checkbox', { name: 'New Warning (1)' })).toBeInTheDocument();
});

test('new domain revision invalidates old warning context even with the same time window', async () => {
  const view = render(<WeatherOverlay projectKey="event" eventWindow={eventWindow} domainVersion="first" />);
  fireEvent.click(screen.getByRole('button', { name: 'Warnings' }));
  await screen.findByRole('checkbox');
  view.rerender(<WeatherOverlay projectKey="event" eventWindow={eventWindow} domainVersion="second" />);
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Warnings' }));
  await screen.findByRole('checkbox');
  expect(warningsAPI.get).toHaveBeenCalledTimes(2);
});

test('archive errors remain visible and allow a clean retry', async () => {
  const warning = jest.spyOn(console, 'warn').mockImplementation(() => {});
  (warningsAPI.get as jest.Mock).mockRejectedValueOnce({ response: { data: { error: 'Narrow the warning event window.' } } })
    .mockResolvedValueOnce(response());
  try {
    render(<WeatherOverlay projectKey="event" eventWindow={eventWindow} />);
    fireEvent.click(screen.getByRole('button', { name: 'Warnings' }));
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Narrow the warning event window.'));
    expect(screen.getByRole('button', { name: 'Warnings' })).toBeEnabled();
    fireEvent.click(screen.getByRole('button', { name: 'Warnings' }));
    fireEvent.click(screen.getByRole('button', { name: 'Warnings' }));
    await screen.findByRole('checkbox');
    expect(screen.getByRole('status')).not.toHaveTextContent('unavailable');
  } finally { warning.mockRestore(); }
});

test('stale shared context blocks new provider reads without resetting frozen controls', async () => {
  const view = render(<WeatherOverlay projectKey="event" eventWindow={eventWindow} canFetch={false} />);
  fireEvent.click(screen.getByRole('button', { name: 'Warnings' }));
  expect(screen.getByRole('status')).toHaveTextContent('reload the shared project context');
  expect(warningsAPI.get).not.toHaveBeenCalled();
  view.rerender(<WeatherOverlay projectKey="event" eventWindow={eventWindow} canFetch />);
  fireEvent.click(screen.getByRole('button', { name: 'Warnings' }));
  fireEvent.click(screen.getByRole('button', { name: 'Warnings' }));
  await screen.findByRole('checkbox');
  expect(warningsAPI.get).toHaveBeenCalledTimes(1);
});
