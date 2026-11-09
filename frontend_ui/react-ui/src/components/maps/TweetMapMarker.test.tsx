import React from 'react';
import { render, screen } from '@testing-library/react';
import { TweetMapMarker } from './TweetMapMarker';
import { registerEvidenceMarker } from './mapLocate';

let mockMarkerProps: any[] = [];
const mockLayer = {};
jest.mock('react-leaflet', () => {
  const React = require('react');
  return {
    CircleMarker: React.forwardRef((props: any, ref: any) => {
      React.useImperativeHandle(ref, () => mockLayer, []);
      mockMarkerProps.push(props);
      return <div data-testid="tweet-marker">{props.children}</div>;
    }),
    Popup: ({ children }: any) => <div>{children}</div>,
  };
});
jest.mock('./TweetPopup', () => ({ TweetPopup: ({ tweet }: any) => <span>{tweet.text}</span> }));
jest.mock('./mapLocate', () => ({ registerEvidenceMarker: jest.fn() }));

const tweet: any = { id: 'one', text: 'Original report', geo: { coordinates: { coordinates: [-90.2, 38.6] } } };
beforeEach(() => { mockMarkerProps = []; jest.clearAllMocks(); });

test('equivalent coordinates and styling do not issue new Leaflet inputs when popup content changes', () => {
  const view = render(<TweetMapMarker tweet={tweet} color="#10b981" opacity={.8} />);
  const original = mockMarkerProps[mockMarkerProps.length - 1];
  view.rerender(<TweetMapMarker tweet={{ ...tweet, text: 'Updated report', geo: { coordinates: { coordinates: [-90.2, 38.6] } } } as any} color="#10b981" opacity={.8} />);
  const updated = mockMarkerProps[mockMarkerProps.length - 1];
  expect(updated.center).toBe(original.center);
  expect(updated.pathOptions).toBe(original.pathOptions);
  expect(screen.getByText('Updated report')).toBeInTheDocument();
  expect(registerEvidenceMarker).toHaveBeenCalledWith(mockLayer, 'tweet', 'one');
});

test('actual coordinate and opacity changes still reach Leaflet', () => {
  const view = render(<TweetMapMarker tweet={tweet} color="#10b981" opacity={.8} />);
  const original = mockMarkerProps[mockMarkerProps.length - 1];
  view.rerender(<TweetMapMarker tweet={tweet} color="#10b981" opacity={.3} />);
  const faded = mockMarkerProps[mockMarkerProps.length - 1];
  expect(faded.center).toBe(original.center);
  expect(faded.pathOptions).not.toBe(original.pathOptions);
  expect(faded.pathOptions.fillOpacity).toBe(.3);
  view.rerender(<TweetMapMarker tweet={{ ...tweet, geo: { coordinates: { coordinates: [-90.3, 38.7] } } } as any} color="#10b981" opacity={.3} />);
  expect(mockMarkerProps[mockMarkerProps.length - 1].center).toEqual([38.7, -90.3]);
});

test('missing or nonfinite coordinates never create a geographic marker', () => {
  const view = render(<TweetMapMarker tweet={{ id: 'bad', text: 'No location' } as any} color="#ef4444" opacity={1} />);
  expect(screen.queryByTestId('tweet-marker')).not.toBeInTheDocument();
  view.rerender(<TweetMapMarker tweet={{ ...tweet, geo: { coordinates: { coordinates: [Infinity, 38.6] } } } as any} color="#ef4444" opacity={1} />);
  expect(screen.queryByTestId('tweet-marker')).not.toBeInTheDocument();
});
