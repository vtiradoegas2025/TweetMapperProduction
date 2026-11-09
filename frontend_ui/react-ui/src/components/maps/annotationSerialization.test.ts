import { serializeAnnotationLayers } from './annotationSerialization';

describe('serializeAnnotationLayers', () => {
  it('preserves Geoman text marker content in GeoJSON properties', () => {
    const layer = {
      options: { textMarker: true },
      pm: { getText: () => 'Survey note' },
      toGeoJSON: () => ({
        type: 'Feature',
        geometry: { type: 'Point', coordinates: [-97.0, 35.0] },
        properties: {},
      }),
    };

    const fc = serializeAnnotationLayers([layer]);

    expect(fc.features).toHaveLength(1);
    expect(fc.features[0].properties).toMatchObject({
      _shape: 'Text',
      text: 'Survey note',
    });
  });

  it('keeps existing text properties when the layer no longer exposes getText', () => {
    const layer = {
      options: { textMarker: true },
      toGeoJSON: () => ({
        type: 'Feature',
        geometry: { type: 'Point', coordinates: [-97.0, 35.0] },
        properties: { text: 'Reloaded note' },
      }),
    };

    const fc = serializeAnnotationLayers([layer]);

    expect(fc.features[0].properties).toMatchObject({
      _shape: 'Text',
      text: 'Reloaded note',
    });
  });
});
