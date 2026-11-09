import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { SharedDomainNotice } from './SharedDomainNotice';
import { domainsAPI } from '../../services/api';
jest.mock('../../services/api', () => ({ domainsAPI: { get: jest.fn() } }));
const original: any = { geojson: { type: 'FeatureCollection', features: [{ type: 'Feature', geometry: { type: 'Point', coordinates: [-97,35] }, properties: {} }] }, collection_config: { start_time: '2026-11-07T16:00:00Z' }, executed_at: '2026-11-08T12:00:00Z' };
beforeEach(() => jest.resetAllMocks());

test.each(['window', 'geometry', 'draft'])('a shared %s change warns the viewer without silently replacing analysis context', async (kind) => {
  const reload = jest.fn();
  (domainsAPI.get as jest.Mock).mockResolvedValue({ data: { success: true, domain: original } });
  const view = render(<SharedDomainNotice projectKey="p" domain={original} loaded revision={1} onReload={reload} />);
  await waitFor(() => expect(domainsAPI.get).toHaveBeenCalledTimes(1));
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  const changed = kind === 'window' ? { ...original, collection_config: { start_time: '2026-11-08T16:00:00Z' } } : kind === 'draft' ? { ...original, executed_at: null } : { ...original, geojson: { ...original.geojson, features: [{ ...original.geojson.features[0], geometry: { type: 'Point', coordinates: [-100,31] } }] } };
  (domainsAPI.get as jest.Mock).mockResolvedValue({ data: { success: true, domain: changed } });
  view.rerender(<SharedDomainNotice projectKey="p" domain={original} loaded revision={2} onReload={reload} />);
  expect(await screen.findByRole('alert')).toHaveTextContent('This map still shows the context you opened');
  expect(reload).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Reload project context' }));
  expect(reload).toHaveBeenCalledTimes(1);
});

test('shared annotation or publication revisions do not produce a false domain warning', async () => {
  const stale = jest.fn();
  (domainsAPI.get as jest.Mock).mockResolvedValue({ data: { success: true, domain: original } });
  const view = render(<SharedDomainNotice projectKey="p" domain={original} loaded revision={1} onStaleChange={stale} />);
  await waitFor(() => expect(domainsAPI.get).toHaveBeenCalledTimes(1));
  view.rerender(<SharedDomainNotice projectKey="p" domain={original} loaded revision={2} onStaleChange={stale} />);
  await waitFor(() => expect(domainsAPI.get).toHaveBeenCalledTimes(2));
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(stale).toHaveBeenLastCalledWith(false);
});
