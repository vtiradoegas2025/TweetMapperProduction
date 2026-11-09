import { render, screen } from '@testing-library/react';

import { useApp } from '../../context/AppContext';
import { ActiveDomainBanner } from './ActiveDomainBanner';

jest.mock('../../context/AppContext', () => ({
  useApp: jest.fn(),
}));

const mockedUseApp = useApp as jest.Mock;

describe('ActiveDomainBanner', () => {
  test('canonical saved names and configuration replace stale cache labels after reload without modifying the editable draft', () => {
    const cached = { layers: [{ key: 'old', name: 'Old cached domain' }], visibleLayers: new Set(['old']), collectionConfig: { mode: 'realtime', start_time: '2024-01-01T00:00:00Z' }, executedAt: '2024-01-01T01:00:00Z' };
    mockedUseApp.mockReturnValue({ state: { domainStateLoaded: true, domainState: cached, activeDomain: { geojson: { type: 'FeatureCollection', features: [{ type: 'Feature', properties: { name: 'Current saved domain' }, geometry: { type: 'Point', coordinates: [-100,31] } }] }, collection_config: { mode: 'archive', start_time: '2024-05-20T20:00:00Z' }, executed_at: '2024-05-20T22:00:00Z' } } });
    render(<ActiveDomainBanner />);
    expect(screen.getByText('Current saved domain')).toBeInTheDocument();
    expect(screen.queryByText('Old cached domain')).not.toBeInTheDocument();
    expect(screen.getByText('archive')).toBeInTheDocument();
    expect(cached.layers[0].name).toBe('Old cached domain');
  });
  test('uses the persisted backend domain when local layer cache is empty', () => {
    mockedUseApp.mockReturnValue({
      state: {
        domainState: {
          layers: [],
          selectedLayers: new Set(),
          visibleLayers: new Set(),
          collectionConfig: null,
          loadedFilename: null,
          executedAt: null,
        },
        activeDomain: {
          geojson: {
            type: 'FeatureCollection',
            features: [{
              type: 'Feature',
              properties: { name: 'Persisted domain' },
              geometry: {
                type: 'Polygon',
                coordinates: [[[-98, 35], [-97, 35], [-97, 36], [-98, 35]]],
              },
            }],
          },
          selected_layer_keys: ['persisted-domain'],
          collection_config: {
            mode: 'archive',
            start_time: '2024-05-20T20:00:00Z',
            end_time: '2024-05-20T21:00:00Z',
          },
          executed_at: '2024-05-20T22:00:00Z',
        },
      },
    });

    render(<ActiveDomainBanner />);

    expect(screen.getByText('Domain Active')).toBeInTheDocument();
    expect(screen.getByText('archive')).toBeInTheDocument();
    expect(screen.getByText('1 selected')).toBeInTheDocument();
    expect(screen.queryByText(/No domain configured/)).not.toBeInTheDocument();
  });
});
