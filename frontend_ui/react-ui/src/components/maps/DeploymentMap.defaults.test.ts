import { DEFAULT_MAP_TWEET_FILTERS, readyDomainFeatureCount } from './defaults';

describe('DeploymentMap defaults', () => {
  test('shows exact and approximate tweets by default', () => {
    expect(DEFAULT_MAP_TWEET_FILTERS.locationClasses.exact).toBe(true);
    expect(DEFAULT_MAP_TWEET_FILTERS.locationClasses.approximate).toBe(true);
    expect(DEFAULT_MAP_TWEET_FILTERS.locationClasses.unknown).toBe(false);
    expect(DEFAULT_MAP_TWEET_FILTERS.minLikes).toBe(0);
  });

  test('treats a backend-loaded domain as map-ready without local layer cache', () => {
    const persistedDomain: GeoJSON.FeatureCollection = {
      type: 'FeatureCollection',
      features: [{
        type: 'Feature',
        properties: {},
        geometry: {
          type: 'Polygon',
          coordinates: [[[-98, 35], [-97, 35], [-97, 36], [-98, 35]]],
        },
      }],
    };

    expect(readyDomainFeatureCount(persistedDomain, 0)).toBe(1);
    expect(readyDomainFeatureCount(null, 2)).toBe(2);
  });
});
