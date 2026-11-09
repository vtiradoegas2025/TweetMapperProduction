const getLayerText = (layer: any): string | null => {
  const candidates = [
    typeof layer?.pm?.getText === 'function' ? layer.pm.getText() : undefined,
    layer?.options?.text,
    layer?.options?.textMarkerText,
  ];
  for (const value of candidates) {
    if (typeof value === 'string' && value.length > 0) return value;
  }
  return null;
};

const isTextLayer = (layer: any, feature?: GeoJSON.Feature): boolean => {
  const props = feature?.properties as any;
  return Boolean(
    getLayerText(layer) ||
    layer?.options?.textMarker ||
    props?._shape === 'Text' ||
    typeof props?.text === 'string'
  );
};

export const serializeAnnotationLayers = (layers: any[]): GeoJSON.FeatureCollection => {
  const features: GeoJSON.Feature[] = [];
  layers.forEach((layer: any) => {
    const gj = layer.toGeoJSON?.();
    const addFeature = (feature: GeoJSON.Feature) => {
      const text = getLayerText(layer);
      if (isTextLayer(layer, feature)) {
        feature.properties = {
          ...((feature.properties as any) || {}),
          _shape: 'Text',
          text: text ?? String(((feature.properties as any)?.text ?? '')),
        };
      }
      features.push(feature);
    };
    if (gj?.type === 'FeatureCollection') {
      (gj.features || []).forEach(addFeature);
    } else if (gj?.type === 'Feature') {
      addFeature(gj);
    }
  });
  return { type: 'FeatureCollection', features };
};
