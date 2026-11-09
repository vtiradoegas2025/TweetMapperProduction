import { fireEvent, render, screen } from '@testing-library/react';
import { RadarExtentNotice } from './RadarExtentNotice';

const domain: GeoJSON.FeatureCollection = { type:'FeatureCollection', features:[{ type:'Feature', properties:{}, geometry:{type:'Polygon',coordinates:[[[-93,31],[-87,31],[-87,42],[-93,42],[-93,31]]]}}] };

test('a previously cropped selection is explicit and the analyst can open the published loop', () => {
  const open = jest.fn();
  render(<RadarExtentNotice domain={domain} bbox={[-91,38,-90,39]} loopId="cropped" defaultLoopId="full-domain" onOpenDefault={open} />);
  expect(screen.getByRole('status')).toHaveTextContent('Saved radar uses a different area');
  expect(open).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', {name:'Open project default radar loop'}));
  expect(open).toHaveBeenCalledWith('full-domain');
});

test('a matching saved extent does not raise a warning', () => {
  render(<RadarExtentNotice domain={domain} bbox={[-93,31,-87,42]} loopId="full-domain" onOpenDefault={jest.fn()} />);
  expect(screen.queryByRole('status')).not.toBeInTheDocument();
});

test('older evidence with unknown bounds is not misrepresented as a mismatch', () => {
  render(<RadarExtentNotice domain={domain} loopId="legacy" onOpenDefault={jest.fn()} />);
  expect(screen.queryByRole('status')).not.toBeInTheDocument();
});

test('a mismatched default offers selection or rerendering without reopening itself', () => {
  render(<RadarExtentNotice domain={domain} bbox={[-91,38,-90,39]} loopId="cropped" defaultLoopId="cropped" onOpenDefault={jest.fn()} />);
  expect(screen.getByRole('status')).toHaveTextContent('Choose another saved loop');
  expect(screen.queryByRole('button')).not.toBeInTheDocument();
});
