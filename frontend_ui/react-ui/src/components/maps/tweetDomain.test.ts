import { Tweet } from '../../types';
import { getTweetLonLat, isTweetWithinDomain } from './tweetDomain';

const tweet = (lon: number, lat: number): Tweet => ({
  id: `${lon},${lat}`,
  text: 'storm report',
  geo: { coordinates: { coordinates: [lon, lat] } },
});

const domain: GeoJSON.FeatureCollection = {
  type: 'FeatureCollection',
  features: [{
    type: 'Feature',
    properties: {},
    geometry: {
      type: 'Polygon',
      coordinates: [
        [[-98, 35], [-97, 35], [-97, 36], [-98, 36], [-98, 35]],
        [[-97.8, 35.2], [-97.2, 35.2], [-97.2, 35.8], [-97.8, 35.8], [-97.8, 35.2]],
      ],
    },
  }],
};

describe('tweet domain containment', () => {
  test('includes interior and exact boundary points, excluding outside points', () => {
    expect(isTweetWithinDomain(tweet(-97.9, 35.5), domain)).toBe(true);
    expect(isTweetWithinDomain(tweet(-98, 35.5), domain)).toBe(true);
    expect(isTweetWithinDomain(tweet(-96.9, 35.5), domain)).toBe(false);
  });

  test('excludes hole interiors but includes the hole boundary', () => {
    expect(isTweetWithinDomain(tweet(-97.5, 35.5), domain)).toBe(false);
    expect(isTweetWithinDomain(tweet(-97.8, 35.5), domain)).toBe(true);
  });

  test('duplicate KML outlines do not fill holes in actual polygon areas', () => {
    const polygon = domain.features[0].geometry as GeoJSON.Polygon;
    const mixed: GeoJSON.FeatureCollection = {
      ...domain,
      features: [...domain.features, {
        type: 'Feature', properties: {},
        geometry: { type: 'LineString', coordinates: polygon.coordinates[0] },
      }],
    };
    expect(isTweetWithinDomain(tweet(-97.5, 35.5), mixed)).toBe(false);
    expect(isTweetWithinDomain(tweet(-97.9, 35.5), mixed)).toBe(true);
  });

  test('uses every MultiLineString outline without admitting points in the bounding box gaps', () => {
    const outlines: GeoJSON.FeatureCollection = {
      type: 'FeatureCollection', features: [{
        type: 'Feature', properties: {}, geometry: {
          type: 'GeometryCollection', geometries: [{
            type: 'MultiLineString', coordinates: [
              [[0, 0], [2, 0], [0, 2], [0, 0]],
              [[10, 10], [12, 10], [10, 12], [10, 10]],
            ],
          }],
        },
      }],
    };
    expect(isTweetWithinDomain(tweet(0.5, 0.5), outlines)).toBe(true);
    expect(isTweetWithinDomain(tweet(10.5, 10.5), outlines)).toBe(true);
    expect(isTweetWithinDomain(tweet(1.5, 1.5), outlines)).toBe(false);
    expect(isTweetWithinDomain(tweet(5, 5), outlines)).toBe(false);
  });

  test('fails closed for malformed tweet coordinates when a domain exists', () => {
    const malformed = { id: 'bad', text: 'bad', geo: { coordinates: { coordinates: [NaN, 35] } } } as Tweet;
    expect(getTweetLonLat(malformed)).toBeNull();
    expect(isTweetWithinDomain(malformed, domain)).toBe(false);
  });

  test('keeps ad-hoc display behavior when no executed domain is available', () => {
    expect(isTweetWithinDomain(tweet(-97.5, 35.5), null)).toBe(true);
  });
});
