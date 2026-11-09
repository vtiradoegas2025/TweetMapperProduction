import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { TweetControls } from './TweetControls';
import { useApp } from '../../context/AppContext';
import { jobsAPI, streamingAPI, tweetsAPI } from '../../services/api';
import { DEFAULT_TWEET_CONTROLS_CONFIG } from './defaults';

jest.mock('../../context/AppContext', () => ({ useApp: jest.fn() }));
jest.mock('../../services/api', () => ({
  tweetsAPI: { listCollections: jest.fn(), getAllTweets: jest.fn(), collectAsync: jest.fn(), activateCollection: jest.fn() },
  jobsAPI: { getActive: jest.fn(), getStatus: jest.fn(), getPreview: jest.fn(), cancel: jest.fn() },
  streamingAPI: { start: jest.fn(), stop: jest.fn(), status: jest.fn(), eventsUrl: jest.fn(), stopBeacon: jest.fn() },
}));

const NOW = '2026-06-01T12:00:00Z';
const geojson: GeoJSON.FeatureCollection = { type: 'FeatureCollection', features: [{
  type: 'Feature', properties: {}, geometry: { type: 'Polygon', coordinates: [[[-98, 35], [-97, 35], [-97, 36], [-98, 35]]] },
}] };
const dispatch = jest.fn();
let state: any;
function deferred() {
  let resolve!: (value: any) => void;
  const promise = new Promise<any>((r) => { resolve = r; });
  return { promise, resolve };
}
class FakeEventSource {
  static CLOSED = 2;
  static instances: FakeEventSource[] = [];
  readyState = 1;
  onerror: (() => void) | null = null;
  listeners = new Map<string, ((event: any) => void)[]>();
  constructor(_url: string) { FakeEventSource.instances.push(this); }
  addEventListener(type: string, handler: (event: any) => void) {
    this.listeners.set(type, [...(this.listeners.get(type) || []), handler]);
  }
  emit(type: string, data: any) { this.listeners.get(type)?.forEach((handler) => handler({ data: JSON.stringify(data) })); }
  close() { this.readyState = FakeEventSource.CLOSED; }
}
const result = (value: any) => ({ data: { success: true, ...value } });
const entry = (id: string) => ({ id, created_at: NOW, counts: { raw: 1, filtered: 1 }, config_summary: id });
function realtime() {
  state.activeDomain.collection_config = { mode: 'realtime', start_time: '2026-06-01T11:00:00Z' };
}
async function ready() {
  const view = render(<TweetControls />);
  await waitFor(() => expect(view.container.querySelector('.btn-collect')).not.toBeDisabled());
  return view;
}
async function tick(ms: number) { await act(async () => { jest.advanceTimersByTime(ms); }); }

beforeEach(() => {
  jest.useFakeTimers('modern');
  jest.setSystemTime(new Date(NOW));
  localStorage.clear();
  jest.clearAllMocks();
  FakeEventSource.instances = [];
  (globalThis as any).EventSource = FakeEventSource;
  state = {
    currentProject: { key: 'logic-project', name: 'Logic' }, domainStateLoaded: true,
    activeDomain: { geojson, selected_layer_keys: ['executed'], executed_at: NOW,
      collection_config: { mode: 'archive', start_time: '2026-05-31T10:00:00Z', end_time: '2026-05-31T11:00:00Z' } },
    domainState: { layers: [], visibleLayers: new Set(), collectionConfig: { mode: 'realtime', start_time: '2026-01-01T00:00:00Z' }, executedAt: 'cached' },
    tweets: [],
  };
  (useApp as jest.Mock).mockImplementation(() => ({ state, dispatch }));
  (tweetsAPI.listCollections as jest.Mock).mockResolvedValue(result({ collections: [], active_collection_id: null }));
  (tweetsAPI.getAllTweets as jest.Mock).mockResolvedValue(result({ tweets: [{ id: 'persisted', text: 'saved' }] }));
  (tweetsAPI.activateCollection as jest.Mock).mockResolvedValue(result({}));
  (tweetsAPI.collectAsync as jest.Mock).mockResolvedValue(result({ job_id: 'new-job' }));
  (jobsAPI.getActive as jest.Mock).mockResolvedValue(result({ jobs: [] }));
  (streamingAPI.status as jest.Mock).mockResolvedValue(result({ active: false, session: null }));
  (streamingAPI.start as jest.Mock).mockResolvedValue(result({}));
  (streamingAPI.stop as jest.Mock).mockResolvedValue(result({ session: { collection_id: 'saved-stream', tweets_filtered: 1 } }));
  (streamingAPI.eventsUrl as jest.Mock).mockReturnValue('/events');
});
afterEach(() => { jest.useRealTimers(); delete (globalThis as any).EventSource; });

test('waits for saved collection lookup before allowing a realtime start', async () => {
  realtime();
  const pending = deferred();
  (tweetsAPI.listCollections as jest.Mock).mockReturnValue(pending.promise);
  const { container } = render(<TweetControls />);
  await act(async () => {});
  expect(container.querySelector('.btn-collect')).toBeDisabled();
  await act(async () => { pending.resolve(result({ collections: [entry('old')], active_collection_id: 'old' })); });
  expect(screen.getByRole('button', { name: /Collection Saved/ })).toBeDisabled();
  expect(streamingAPI.start).not.toHaveBeenCalled();
});

test('uses executed backend selection and window rather than stale visible cache', async () => {
  await ready();
  fireEvent.click(screen.getByRole('button', { name: 'Collect Tweets' }));
  await waitFor(() => expect(tweetsAPI.collectAsync).toHaveBeenCalledWith(expect.objectContaining({
    mode: 'archive', start_time: '2026-05-31T10:00:00Z', end_time: '2026-05-31T11:00:00Z',
    domain_bounds: { west: -98, east: -97, south: 35, north: 36 }, media_required: true,
  })));
});

test('a cached execution marker cannot make a backend draft collectable', async () => {
  delete state.activeDomain.executed_at;
  const { container } = render(<TweetControls />);
  await act(async () => {});
  expect(container.querySelector('.btn-collect')).toBeDisabled();
  expect(tweetsAPI.collectAsync).not.toHaveBeenCalled();
});

test('rejects an expired realtime deadline without attempting a provider start or fallback', async () => {
  realtime();
  state.activeDomain.collection_config.end_time = '2026-06-01T11:30:00Z';
  await ready();
  fireEvent.click(screen.getByRole('button', { name: 'Collect Tweets' }));
  expect(screen.getByText(/realtime end time has passed/)).toBeInTheDocument();
  expect(streamingAPI.start).not.toHaveBeenCalled();
  expect(tweetsAPI.collectAsync).not.toHaveBeenCalled();
});

test('raw mode preserves the entered query while omitting guided terms and presets', async () => {
  localStorage.setItem('tweetmapper_tweet_config_logic-project', JSON.stringify({
    ...DEFAULT_TWEET_CONTROLS_CONFIG, queryMode: 'raw', rawQuery: ' (hail OR tornado) lang:en ',
    hashtags: ['ignored'], extraTerms: ['ignored'], verifiedOnly: true, mediaRequired: true,
  }));
  await ready();
  fireEvent.click(screen.getByRole('button', { name: 'Collect Tweets' }));
  await waitFor(() => expect(tweetsAPI.collectAsync).toHaveBeenCalledWith(expect.objectContaining({
    query_mode: 'raw', raw_query: '(hail OR tornado) lang:en', hashtags: [], extra_terms: [],
    guided_presets: undefined, verified_only: true, media_required: true,
  })));
});

test('start is single-flight while the pre-start session check is pending', async () => {
  await ready();
  const pending = deferred();
  (streamingAPI.status as jest.Mock).mockReturnValue(pending.promise);
  const button = screen.getByRole('button', { name: 'Collect Tweets' });
  fireEvent.click(button);
  fireEvent.click(button);
  expect(streamingAPI.status).toHaveBeenCalledTimes(2); // mount + one explicit start
  await act(async () => { pending.resolve(result({ active: false, session: null })); });
  expect(tweetsAPI.collectAsync).toHaveBeenCalledTimes(1);
});

test('a validation failure from streaming does not silently start polling', async () => {
  realtime();
  (streamingAPI.start as jest.Mock).mockRejectedValue({ response: { status: 400, data: { error: 'Invalid query' } } });
  await ready();
  fireEvent.click(screen.getByRole('button', { name: 'Collect Tweets' }));
  await screen.findByText('Failed to start collection: Invalid query');
  expect(tweetsAPI.collectAsync).not.toHaveBeenCalled();
});

test('no-end realtime leaves the deadline to the backend and cannot arm fallback after unmount', async () => {
  realtime();
  const { unmount } = await ready();
  fireEvent.click(screen.getByRole('button', { name: 'Collect Tweets' }));
  await waitFor(() => expect(streamingAPI.start).toHaveBeenCalledWith('logic-project', expect.objectContaining({ end_time: undefined })));
  unmount();
  await tick(60_000);
  expect(tweetsAPI.collectAsync).not.toHaveBeenCalled();
});

test('silent-stream fallback requires a confirmed stop', async () => {
  realtime();
  (streamingAPI.stop as jest.Mock).mockRejectedValue(new Error('Offline'));
  await ready();
  fireEvent.click(screen.getByRole('button', { name: 'Collect Tweets' }));
  await screen.findByText(/Live stream connected/);
  await tick(30_000);
  expect(tweetsAPI.collectAsync).not.toHaveBeenCalled();
  expect(screen.getByText(/Polling was not started/)).toBeInTheDocument();
  expect(FakeEventSource.instances).toHaveLength(2); // reattach instead of concurrent collectors
});

test('stream errors remain visible after saved collection finalization', async () => {
  realtime();
  await ready();
  fireEvent.click(screen.getByRole('button', { name: 'Collect Tweets' }));
  await screen.findByText(/Live stream connected/);
  await act(async () => FakeEventSource.instances[0].emit('status', {
    status: 'stopped', error: 'Provider disconnected', collection_id: 'saved-stream', tweets_filtered: 1,
  }));
  await screen.findByText('Stream error: Provider disconnected');
  expect(dispatch).toHaveBeenCalledWith({ type: 'SET_TWEETS', collectionId: 'saved-stream', payload: [{ id: 'persisted', text: 'saved' }] });
  expect(streamingAPI.stop).not.toHaveBeenCalled();
});

test('cancelled jobs stay attached until their worker persists its result', async () => {
  const job = { job_id: 'active-job', status: 'running', config: { mode: 'archive' }, progress: { current: 1, total: 10 } };
  (jobsAPI.getActive as jest.Mock).mockResolvedValue(result({ jobs: [job] }));
  (jobsAPI.getStatus as jest.Mock).mockResolvedValueOnce(result({ job: { ...job, status: 'cancelled', worker_active: true } }))
    .mockResolvedValueOnce(result({ job: { ...job, status: 'cancelled', worker_active: false, result: { collection_id: 'partial' } } }));
  render(<TweetControls />);
  await screen.findByRole('button', { name: '✕ Cancel' });
  await tick(5000);
  expect(screen.getByText('Saving results…')).toBeInTheDocument();
  expect(tweetsAPI.activateCollection).not.toHaveBeenCalled();
  await tick(5000);
  await screen.findByText('Collection stopped and its saved results are ready.');
  expect(tweetsAPI.getAllTweets).toHaveBeenCalledWith('logic-project', 'partial', 'filtered');
});

test('job status requests cannot overlap or continue after route unmount', async () => {
  const pending = deferred();
  (jobsAPI.getActive as jest.Mock).mockResolvedValue(result({ jobs: [{ job_id: 'active-job', status: 'running', config: {}, progress: {} }] }));
  (jobsAPI.getStatus as jest.Mock).mockReturnValue(pending.promise);
  const { unmount } = render(<TweetControls />);
  await screen.findByRole('button', { name: '✕ Cancel' });
  await tick(15_000);
  expect(jobsAPI.getStatus).toHaveBeenCalledTimes(1);
  unmount();
  await act(async () => pending.resolve(result({ job: { status: 'completed', result: { collection_id: 'late' } } })));
  expect(tweetsAPI.activateCollection).not.toHaveBeenCalled();
});

test('serializes personal collection reads without activating a project default', async () => {
  (tweetsAPI.listCollections as jest.Mock).mockResolvedValue(result({ collections: ['A', 'B', 'C'].map(entry), active_collection_id: 'A' }));
  const read = deferred();
  (tweetsAPI.getAllTweets as jest.Mock).mockImplementation((_key, id) => id === 'B' ? read.promise : Promise.resolve(result({ tweets: [{ id: 'A', text: 'A' }] })));
  await ready();
  fireEvent.click(screen.getByText('B', { selector: '.collection-id' }));
  fireEvent.click(screen.getByText('C', { selector: '.collection-id' }));
  expect(tweetsAPI.activateCollection).not.toHaveBeenCalled();
  expect(tweetsAPI.getAllTweets).toHaveBeenCalledWith('logic-project', 'B', 'filtered');
  expect(tweetsAPI.getAllTweets).not.toHaveBeenCalledWith('logic-project', 'C', 'filtered');
  await act(async () => read.resolve(result({ tweets: [{ id: 'B', text: 'B' }] })));
  expect(dispatch).toHaveBeenCalledWith({ type: 'SET_ACTIVE_COLLECTION', payload: 'B', reload: true });
});

test('late initial streaming status after unmount cannot open a new event source', async () => {
  const pending = deferred();
  (streamingAPI.status as jest.Mock).mockReturnValue(pending.promise);
  const { unmount } = render(<TweetControls />);
  unmount();
  await act(async () => pending.resolve(result({ active: true, session: { is_running: true } })));
  expect(FakeEventSource.instances).toHaveLength(0);
});

test('reload during stream finalization waits for its saved result without opening another stream', async () => {
  realtime();
  const stopping = deferred();
  (streamingAPI.status as jest.Mock).mockResolvedValue(result({ active: false, session: { is_finalizing: true, error: null } }));
  (streamingAPI.stop as jest.Mock).mockReturnValue(stopping.promise);
  const { container } = render(<TweetControls />);
  await screen.findByRole('button', { name: '✕ Stop' });
  expect(container.querySelector('.btn-collect')).toBeDisabled();
  expect(FakeEventSource.instances).toHaveLength(0);
  await act(async () => stopping.resolve(result({ session: { collection_id: 'finalized', tweets_filtered: 1 } })));
  await screen.findByText('Streaming ended. Saved 1 tweets to a new collection.');
  expect(tweetsAPI.getAllTweets).toHaveBeenCalledWith('logic-project', 'finalized', 'filtered');
  expect(streamingAPI.start).not.toHaveBeenCalled();
});
