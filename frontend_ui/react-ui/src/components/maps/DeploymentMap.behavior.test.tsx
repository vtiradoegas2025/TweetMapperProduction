import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { DeploymentMap } from './DeploymentMap';
import { useApp } from '../../context/AppContext';
import { mapsAPI } from '../../services/api';
import { serializeDisplayFilters } from './mapViewState';
import { DEFAULT_MAP_TWEET_FILTERS } from './defaults';

jest.mock('../../context/AppContext', () => ({ useApp: jest.fn() }));
jest.mock('../../services/api', () => ({ mapsAPI: { saveState: jest.fn() } }));
let mockLiveMap: any = null;
jest.mock('react-leaflet', () => {
  const React = require('react');
  return {
    MapContainer: React.forwardRef((_props: any, ref: any) => {
      React.useImperativeHandle(ref, () => mockLiveMap);
      return null;
    }),
    CircleMarker: () => null, Popup: () => null, GeoJSON: () => null, useMap: () => null,
  };
});
jest.mock('./DrawAnnotations', () => ({ DrawAnnotations: () => null }));
jest.mock('./damage/useDamageData', () => ({ useDamageData: () => ({}) }));
jest.mock('./damage/DamageControls', () => ({ DamageControls: () => null }));
jest.mock('./damage/DamageAlert', () => ({ DamageAlert: () => null }));
jest.mock('./radar/useRadarLoop', () => ({ useRadarLoop: () => ({}) }));
jest.mock('./radar/RadarControls', () => ({ RadarControls: () => null }));

const empty = { type: 'FeatureCollection', features: [] };
let state: any;
const dispatch = jest.fn();

beforeEach(() => {
  mockLiveMap = null;
  localStorage.clear();
  jest.clearAllMocks();
  dispatch.mockImplementation((action) => {
    if (action.type === 'SET_MAP_VIEW_SETTINGS') state.mapViewSettings = action.payload;
    if (action.type === 'SET_SAVED_MAP_STATE') state.savedMapState = action.payload;
    if (action.type === 'SET_MAP') state.mapData = action.payload;
  });
  state = {
    currentProject: { key: 'p' }, activeDomain: { geojson: empty }, domainState: null,
    tweets: [], mapData: { geojson: empty }, mapViewSettings: null,
    savedMapState: null, savedMapStateLoaded: false,
  };
  (useApp as jest.Mock).mockImplementation(() => ({ state, dispatch }));
});

test('applies saved filters, basemap and visibility after a pending read resolves', async () => {
  const { rerender } = render(<DeploymentMap />);
  expect(state.mapViewSettings).toBeNull();
  expect(screen.getByRole('button', { name: 'Save my view' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: 'Save my view' }));
  expect(mapsAPI.saveState).not.toHaveBeenCalled();
  state = {
    ...state,
    savedMapStateLoaded: true,
    savedMapState: {
      basemap: 'streets', domain_visible: false, tweets_visible: false,
      display_filters: { min_likes: 42, location_class: ['exact'], photos_only: true, verified_only: true, keyword: 'hail' },
    },
  };
  await act(async () => { rerender(<DeploymentMap />); });
  expect(state.mapViewSettings.filters).toMatchObject({ minLikes: 42, photosOnly: true, verifiedOnly: true, keyword: 'hail' });
  expect(state.mapViewSettings.showDomainLayers).toBe(false);
  expect(state.mapViewSettings.showTweetLayers).toBe(false);
  expect(state.mapViewSettings.basemap).toBe('streets');
});

test('saving and change detection include every displayed filter', async () => {
  const displayFilters = serializeDisplayFilters(DEFAULT_MAP_TWEET_FILTERS);
  state.savedMapStateLoaded = true;
  state.savedMapState = {
    display_filters: displayFilters, basemap: 'hybrid', domain_visible: true,
    tweets_visible: true, center: [39.8283, -98.5795], zoom: 8,
  };
  (mapsAPI.saveState as jest.Mock).mockImplementation(async (payload) => ({
    data: { success: true, state: { ...payload, saved_at: '2026-11-08T00:00:00Z' } },
  }));
  render(<DeploymentMap />);
  expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument();
  fireEvent.click(screen.getByLabelText('Verified Users Only'));
  expect(screen.getByText('Unsaved changes')).toBeInTheDocument();
  fireEvent.click(screen.getByLabelText(/Photos Only/));
  fireEvent.change(screen.getByPlaceholderText('Search tweets...'), { target: { value: 'hail' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save my view' }));
  await waitFor(() => expect(mapsAPI.saveState).toHaveBeenCalledWith(expect.objectContaining({
    display_filters: expect.objectContaining({
      photos_only: true, videos_only: false, verified_only: true, keyword: 'hail', show_media_only: false,
    }),
  })));
});

test('Save Map reads the live viewport before a moveend update reaches React', async () => {
  mockLiveMap = { getCenter: () => ({ lat: 35.5, lng: -97.45 }), getZoom: () => 9, once: jest.fn() };
  state.savedMapStateLoaded = true;
  (mapsAPI.saveState as jest.Mock).mockImplementation(async (payload) => ({ data: { success: true, state: payload } }));
  render(<DeploymentMap />);
  fireEvent.click(screen.getByRole('button', { name: 'Save my view' }));
  await waitFor(() => expect(mapsAPI.saveState).toHaveBeenCalledWith(expect.objectContaining({ center: [35.5, -97.45], zoom: 9 })));
  await waitFor(() => expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument());
});

test('a saved world-view zoom of zero is restored and retained by saving', async () => {
  state.savedMapStateLoaded = true;
  state.savedMapState = { center: [0, 0], zoom: 0 };
  (mapsAPI.saveState as jest.Mock).mockImplementation(async (payload) => ({ data: { success: true, state: payload } }));
  render(<DeploymentMap />);
  fireEvent.click(screen.getByRole('button', { name: 'Save my view' }));
  await waitFor(() => expect(mapsAPI.saveState).toHaveBeenCalledWith(expect.objectContaining({ center: [0, 0], zoom: 0 })));
});

jest.mock('../../context/AnnotationContext', () => ({ AnnotationProvider: ({ children }: any) => children, useAnnotationWorkspace: () => null }));
