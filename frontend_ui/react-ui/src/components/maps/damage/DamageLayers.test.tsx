import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { DamageLayers } from './DamageLayers';

let mockCircleProps: any[] = [];
let mockChangedProps: any[] = [];
jest.mock('react-leaflet', () => {
  const React = require('react');
  return {
    CircleMarker: React.forwardRef((props: any, _ref: any) => { mockCircleProps.push(props); return <div data-testid="damage-point">{props.children}</div>; }),
    Marker: (props: any) => { mockChangedProps.push(props); return <span />; },
    Popup: ({ children }: any) => <div>{children}</div>,
    GeoJSON: () => null,
  };
});
jest.mock('./DamagePopup', () => ({ DamagePopup: ({ properties, onToggleSelect }: any) => <button onClick={onToggleSelect}>{properties.damage_txt}</button> }));

const snapshot: any = { snapshot_id: 'dat_one', metadata: {}, attachments: {}, layers: {
  points: { type: 'FeatureCollection', features: [{ type: 'Feature', properties: { objectid: 7, efscale: 'EF2', damage_txt: 'Roof damage' }, geometry: { type: 'Point', coordinates: [-90.2, 38.6] } }] },
  lines: { type: 'FeatureCollection', features: [] }, polygons: { type: 'FeatureCollection', features: [] },
} };
const props: any = { snapshot, visibility: { points: true, lines: false, polygons: false }, efEnabled: new Set(['EF2']),
  opacity: { points: .8, lines: .8, polygons: .3 }, timeMax: null, selectedOids: new Set(), changedOids: new Set([7]),
  filters: { wfo: '', damageType: '', qcOnly: false, hasPhoto: false } };
beforeEach(() => { mockCircleProps = []; mockChangedProps = []; });

test('unrelated renders and refreshed metadata keep DAT circle and changed-triangle coordinates stable', () => {
  const view = render(<DamageLayers {...props} />);
  const first = mockCircleProps[mockCircleProps.length - 1];
  const changed = mockChangedProps[mockChangedProps.length - 1];
  const updated = JSON.parse(JSON.stringify(snapshot)); updated.layers.points.features[0].properties.damage_txt = 'Revised survey';
  view.rerender(<DamageLayers {...props} snapshot={updated} />);
  const latest = mockCircleProps[mockCircleProps.length - 1];
  expect(latest.center).toBe(first.center);
  expect(latest.pathOptions).toBe(first.pathOptions);
  expect(mockChangedProps[mockChangedProps.length - 1].position).toBe(changed.position);
  expect(screen.getByText('Revised survey')).toBeInTheDocument();
});

test('selection and opacity still update without replacing geographic coordinates', () => {
  const toggle = jest.fn();
  const view = render(<DamageLayers {...props} onToggleSelect={toggle} />);
  const first = mockCircleProps[mockCircleProps.length - 1];
  view.rerender(<DamageLayers {...props} selectedOids={new Set([7])} opacity={{ ...props.opacity, points: .4 }} onToggleSelect={toggle} />);
  const selected = mockCircleProps[mockCircleProps.length - 1];
  expect(selected.center).toBe(first.center);
  expect(selected.radius).toBe(8);
  expect(selected.pathOptions).toMatchObject({ weight: 3, fillOpacity: .4 });
  fireEvent.click(screen.getByText('Roof damage'));
  expect(toggle).toHaveBeenCalledWith(7);
});

test('invalid DAT coordinates are excluded rather than moving a marker to an invalid point', () => {
  const invalid = JSON.parse(JSON.stringify(snapshot)); invalid.layers.points.features[0].geometry.coordinates = [NaN, 38.6];
  render(<DamageLayers {...props} snapshot={invalid} />);
  expect(screen.queryByTestId('damage-point')).not.toBeInTheDocument();
});
