import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { TweetControls } from './TweetControls';
import { useApp } from '../../context/AppContext';
import { tweetsAPI, jobsAPI } from '../../services/api';

jest.mock('../../context/AppContext', () => ({
  useApp: jest.fn(),
}));

jest.mock('../../services/api', () => ({
  tweetsAPI: {
    listCollections: jest.fn(),
    getAllTweets: jest.fn(),
    collectAsync: jest.fn(),
    activateCollection: jest.fn(),
  },
  jobsAPI: {
    getActive: jest.fn(),
    getStatus: jest.fn(),
    getPreview: jest.fn(),
    cancel: jest.fn(),
  },
  streamingAPI: {
    start: jest.fn(),
    stop: jest.fn(),
    status: jest.fn(),
    eventsUrl: jest.fn().mockReturnValue('http://test/events'),
    stopBeacon: jest.fn().mockReturnValue(true),
  },
}));

describe('TweetControls behavior', () => {
  const mockDispatch = jest.fn();

  beforeEach(() => {
    jest.clearAllMocks();
    localStorage.clear();

    (useApp as jest.Mock).mockReturnValue({
      state: {
        currentProject: { key: 'test-project', name: 'Test Project' },
        domainState: {
          collectionConfig: {
            mode: 'archive',
            start_time: '2026-03-01T00:00:00Z',
            end_time: '2026-03-01T01:00:00Z',
          },
          executedAt: '2026-03-01T00:00:00Z',
          visibleLayers: new Set(['layer-1']),
          layers: [
            {
              key: 'layer-1',
              name: 'Layer 1',
              visible: true,
              geojson: {
                type: 'FeatureCollection',
                features: [
                  {
                    type: 'Feature',
                    properties: {},
                    geometry: {
                      type: 'Point',
                      coordinates: [-97.5, 35.5],
                    },
                  },
                ],
              },
            },
          ],
        },
        tweets: [],
      },
      dispatch: mockDispatch,
    });

    (tweetsAPI.listCollections as jest.Mock).mockResolvedValue({
      data: { success: true, collections: [], active_collection_id: null },
    });
    (tweetsAPI.activateCollection as jest.Mock).mockResolvedValue({ data: { success: true } });
    (jobsAPI.getActive as jest.Mock).mockResolvedValue({
      data: { success: true, jobs: [] },
    });
    const { streamingAPI } = require('../../services/api');
    (streamingAPI.status as jest.Mock).mockResolvedValue({
      data: { success: true, active: false, session: null },
    });
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  test('collects from a backend executed domain without a local layer cache', async () => {
    const context = (useApp as jest.Mock)();
    (useApp as jest.Mock).mockReturnValue({
      ...context,
      state: {
        ...context.state,
        domainState: null,
        activeDomain: {
          geojson: context.state.domainState.layers[0].geojson,
          selected_layer_keys: ['layer-1'],
          collection_config: context.state.domainState.collectionConfig,
          executed_at: context.state.domainState.executedAt,
        },
      },
    });
    (tweetsAPI.collectAsync as jest.Mock).mockResolvedValue({ data: { success: true, job_id: 'fresh-browser-job' } });
    render(<TweetControls />);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Collect Tweets' })).not.toBeDisabled());
    fireEvent.click(screen.getByRole('button', { name: 'Collect Tweets' }));
    await waitFor(() => expect(tweetsAPI.collectAsync).toHaveBeenCalledWith(expect.objectContaining({
      project_key: 'test-project',
      mode: 'archive',
      start_time: '2026-03-01T00:00:00Z',
      domain_bounds: { west: -97.5, east: -97.5, south: 35.5, north: 35.5 },
    })));
  });

  test('defaults to guided mode with preset cards, switches to advanced and raw', async () => {
    render(<TweetControls />);

    await waitFor(() => {
      expect(tweetsAPI.listCollections).toHaveBeenCalled();
    });

    const modeSelect = screen.getByDisplayValue('Guided') as HTMLSelectElement;
    expect(modeSelect.value).toBe('guided');
    // Guided mode shows preset category cards
    expect(screen.getByText('What are you looking for?')).toBeInTheDocument();
    expect(screen.queryByText('Weather Presets (Quick Add):')).not.toBeInTheDocument();
    expect(screen.queryByText('Raw Query:')).not.toBeInTheDocument();

    // Switch to advanced (old guided)
    fireEvent.change(modeSelect, { target: { value: 'advanced' } });
    expect(modeSelect.value).toBe('advanced');
    expect(screen.getByText('Weather Presets (Quick Add):')).toBeInTheDocument();
    expect(screen.queryByText('What are you looking for?')).not.toBeInTheDocument();

    // Switch to raw
    fireEvent.change(modeSelect, { target: { value: 'raw' } });
    expect(modeSelect.value).toBe('raw');
    expect(screen.getByText('Raw Query:')).toBeInTheDocument();
    expect(screen.queryByText('Weather Presets (Quick Add):')).not.toBeInTheDocument();
    expect(screen.queryByText('What are you looking for?')).not.toBeInTheDocument();
  });

  test('severe weather relevance toggle is off by default', async () => {
    render(<TweetControls />);

    await waitFor(() => {
      expect(tweetsAPI.listCollections).toHaveBeenCalled();
    });

    const checkbox = screen.getByLabelText('Severe weather relevance only') as HTMLInputElement;
    expect(checkbox.checked).toBe(false);
  });

  test('blocks collection when domain bounds are unavailable', async () => {
    (useApp as jest.Mock).mockReturnValue({
      state: {
        currentProject: { key: 'test-project', name: 'Test Project' },
        domainState: {
          collectionConfig: {
            mode: 'archive',
            start_time: '2026-03-01T00:00:00Z',
            end_time: '2026-03-01T01:00:00Z',
          },
          executedAt: '2026-03-01T00:00:00Z',
          visibleLayers: new Set(),
          layers: [],
        },
        tweets: [],
      },
      dispatch: mockDispatch,
    });

    render(<TweetControls />);

    await waitFor(() => {
      expect(tweetsAPI.listCollections).toHaveBeenCalled();
    });

    fireEvent.click(screen.getByRole('button', { name: 'Collect Tweets' }));

    expect(tweetsAPI.collectAsync).not.toHaveBeenCalled();
    expect(screen.getByText(/Domain bounds are required for collection/i)).toBeInTheDocument();
  });

  test('realtime falls back to polling when streaming is unavailable', async () => {
    jest.useFakeTimers();

    (useApp as jest.Mock).mockReturnValue({
      state: {
        currentProject: { key: 'test-project', name: 'Test Project' },
        domainState: {
          collectionConfig: {
            mode: 'realtime',
            start_time: '2026-03-01T00:00:00Z',
            end_time: undefined,
          },
          executedAt: '2026-03-01T00:00:00Z',
          visibleLayers: new Set(['layer-1']),
          layers: [
            {
              key: 'layer-1',
              name: 'Layer 1',
              visible: true,
              geojson: {
                type: 'FeatureCollection',
                features: [
                  {
                    type: 'Feature',
                    properties: {},
                    geometry: { type: 'Point', coordinates: [-97.5, 35.5] },
                  },
                ],
              },
            },
          ],
        },
        tweets: [],
      },
      dispatch: mockDispatch,
    });

    const { streamingAPI } = require('../../services/api');
    // WebSocket handshake fails (e.g. the key lacks streaming entitlement → 503).
    (streamingAPI.start as jest.Mock).mockRejectedValue({
      response: { status: 503 },
      message: 'Live streaming is unavailable',
    });
    (tweetsAPI.collectAsync as jest.Mock).mockResolvedValue({
      data: { success: true, job_id: 'poll-1', message: 'started' },
    });

    render(<TweetControls />);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Collect Tweets' })).not.toBeDisabled();
    });

    fireEvent.click(screen.getByRole('button', { name: 'Collect Tweets' }));

    // Tried WebSocket streaming first, then automatically fell back to the
    // near-real-time polling job — the user is never asked to choose.
    await waitFor(() => {
      expect(streamingAPI.start).toHaveBeenCalled();
    });
    await waitFor(() => {
      expect(tweetsAPI.collectAsync).toHaveBeenCalled();
    });
    await waitFor(() => {
      expect(screen.getByText(/near-real-time/i)).toBeInTheDocument();
    });
  });

  test('realtime falls back to polling when a connected stream delivers no tweets', async () => {
    jest.useFakeTimers();

    // jsdom has no EventSource; provide a minimal mock that connects but never
    // delivers a 'tweet' event (simulates a dead/wrong-protocol stream).
    class MockEventSource {
      static CLOSED = 2;
      url: string;
      readyState = 0;
      onerror: ((e: any) => void) | null = null;
      constructor(url: string) { this.url = url; }
      addEventListener() { /* no events delivered */ }
      close() { this.readyState = 2; }
    }
    (global as any).EventSource = MockEventSource;

    (useApp as jest.Mock).mockReturnValue({
      state: {
        currentProject: { key: 'test-project', name: 'Test Project' },
        domainState: {
          collectionConfig: {
            mode: 'realtime',
            start_time: '2026-03-01T00:00:00Z',
            end_time: undefined,
          },
          executedAt: '2026-03-01T00:00:00Z',
          visibleLayers: new Set(['layer-1']),
          layers: [
            {
              key: 'layer-1',
              name: 'Layer 1',
              visible: true,
              geojson: {
                type: 'FeatureCollection',
                features: [
                  {
                    type: 'Feature',
                    properties: {},
                    geometry: { type: 'Point', coordinates: [-97.5, 35.5] },
                  },
                ],
              },
            },
          ],
        },
        tweets: [],
      },
      dispatch: mockDispatch,
    });

    const { streamingAPI } = require('../../services/api');
    // Handshake SUCCEEDS — the stream connects...
    (streamingAPI.start as jest.Mock).mockResolvedValue({ data: { success: true } });
    (streamingAPI.stop as jest.Mock).mockResolvedValue({ data: { success: true, session: null } });
    (tweetsAPI.collectAsync as jest.Mock).mockResolvedValue({
      data: { success: true, job_id: 'poll-2', message: 'started' },
    });

    render(<TweetControls />);
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Collect Tweets' })).not.toBeDisabled();
    });
    fireEvent.click(screen.getByRole('button', { name: 'Collect Tweets' }));

    // Stream connected (armed the watchdog), but no tweets arrive.
    await waitFor(() => {
      expect(screen.getByText(/Live stream connected/i)).toBeInTheDocument();
    });
    expect(tweetsAPI.collectAsync).not.toHaveBeenCalled();

    // Advance past the silence window → watchdog fires → polling fallback.
    await act(async () => {
      jest.advanceTimersByTime(90_000);
    });
    await waitFor(() => {
      expect(tweetsAPI.collectAsync).toHaveBeenCalled();
    });

    delete (global as any).EventSource;
  });

  test('completed archive job switches to persisted collection tweets', async () => {
    jest.useFakeTimers();

    (tweetsAPI.collectAsync as jest.Mock).mockResolvedValue({
      data: { success: true, job_id: 'job-2', message: 'started' },
    });
    (jobsAPI.getStatus as jest.Mock).mockResolvedValue({
      data: {
        success: true,
        job: {
          job_id: 'job-2',
          status: 'completed',
          config: { mode: 'archive', max_results: 200 },
          result: {
            collection_id: 'col-1',
            counts: { raw: 10, filtered: 2 },
            tweets: [{ id: 'fallback' }],
          },
          progress: { current: 200, total: 200, message: 'Done' },
        },
      },
    });
    (tweetsAPI.getAllTweets as jest.Mock).mockResolvedValue({
      data: {
        success: true,
        tweets: [{ id: 'persisted-1', text: 'saved tweet' }],
      },
    });

    const { unmount } = render(<TweetControls />);

    // Wait for mount-time checks to resolve so button becomes enabled
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Collect Tweets' })).not.toBeDisabled();
    });

    fireEvent.click(screen.getByRole('button', { name: 'Collect Tweets' }));

    await waitFor(() => {
      expect(tweetsAPI.collectAsync).toHaveBeenCalled();
    });

    await act(async () => {
      jest.advanceTimersByTime(5000);
    });

    await waitFor(() => {
      expect(tweetsAPI.getAllTweets).toHaveBeenCalledWith('test-project', 'col-1', 'filtered');
    });

    expect(mockDispatch).toHaveBeenCalledWith({
      type: 'SET_TWEETS',
      collectionId: 'col-1',
      payload: [{ id: 'persisted-1', text: 'saved tweet' }],
    });

    unmount();
  });
});
