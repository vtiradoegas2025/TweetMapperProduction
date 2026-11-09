import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { TweetControls } from './TweetControls';
import { useApp } from '../../context/AppContext';
import { useIdentity, useProjectTeam } from '../../context/TeamContext';
import { jobsAPI, streamingAPI, tweetsAPI } from '../../services/api';

jest.mock('../../context/AppContext', () => ({ useApp: jest.fn() }));
jest.mock('../../context/TeamContext', () => ({ useIdentity: jest.fn(), useProjectTeam: jest.fn() }));
jest.mock('../../services/api', () => ({
  tweetsAPI: { listCollections: jest.fn(), getAllTweets: jest.fn(), collectAsync: jest.fn(), activateCollection: jest.fn() },
  jobsAPI: { getActive: jest.fn(), getStatus: jest.fn(), getPreview: jest.fn(), cancel: jest.fn() },
  streamingAPI: { start: jest.fn(), stop: jest.fn(), status: jest.fn(), eventsUrl: jest.fn(), stopBeacon: jest.fn() },
}));
const result = (data: any) => ({ data: { success: true, ...data } });
const deferred = () => { let resolve!: (value: any) => void; const promise = new Promise<any>((done) => { resolve = done; }); return { resolve, promise }; };
const collection = (id: string) => ({ id, created_at: '2026-06-01T10:00:00Z', counts: { raw: 1, filtered: 1 }, config_summary: id });
const otherStream = { session_id: 'other', actor_id: 'b', actor_name: 'Analyst B', is_running: true, is_connected: true, tweets_received: 4, tweets_filtered: 2 };
const dispatch = jest.fn(), savePersonalView = jest.fn();
let state: any;
class EventStream {
  static CLOSED = 2;
  static instances: EventStream[] = [];
  readyState = 1; onerror: (() => void) | null = null;
  handlers = new Map<string, ((event: any) => void)[]>();
  constructor(_url: string) { EventStream.instances.push(this); }
  addEventListener(name: string, handler: (event: any) => void) { this.handlers.set(name, [...(this.handlers.get(name) || []), handler]); }
  emit(name: string, data: any) { this.handlers.get(name)?.forEach((handler) => handler({ data: JSON.stringify(data) })); }
  close() { this.readyState = 2; }
}
beforeEach(() => {
  jest.useFakeTimers(); jest.setSystemTime(new Date('2026-06-01T12:00:00Z'));
  localStorage.clear(); jest.clearAllMocks(); EventStream.instances = []; (globalThis as any).EventSource = EventStream;
  (useIdentity as jest.Mock).mockReturnValue({ actor: { id: 'a', name: 'Analyst A', is_admin: false } });
  (useProjectTeam as jest.Mock).mockReturnValue({ isOwner: false, hasLease: false });
  state = { currentProject: { key: 'shared', name: 'Shared' }, savedMapStateLoaded: true, activeCollectionId: 'A', personalView: { collection_id: 'A' }, domainStateLoaded: true, domainState: null, tweets: [],
    activeDomain: { executed_at: '2026-06-01T10:00:00Z', geojson: { type: 'FeatureCollection', features: [{ type: 'Feature', properties: {}, geometry: { type: 'Point', coordinates: [-97,35] } }] }, collection_config: { mode: 'realtime', start_time: '2026-06-01T10:00:00Z' } } };
  savePersonalView.mockResolvedValue({}); (useApp as jest.Mock).mockImplementation(() => ({ state, dispatch, savePersonalView }));
  (tweetsAPI.listCollections as jest.Mock).mockResolvedValue(result({ collections: [collection('A'), collection('C')], active_collection_id: 'A' }));
  (tweetsAPI.getAllTweets as jest.Mock).mockImplementation(async (_key, id) => result({ tweets: [{ id: id || 'default', text: 'saved' }] }));
  (jobsAPI.getActive as jest.Mock).mockResolvedValue(result({ jobs: [] }));
  (streamingAPI.status as jest.Mock).mockResolvedValue(result({ active: true, session: otherStream }));
  (streamingAPI.eventsUrl as jest.Mock).mockReturnValue('/events');
});
afterEach(() => { jest.useRealTimers(); delete (globalThis as any).EventSource; });

test('opening another analyst stream stays read-only and does not change a personal collection view', async () => {
  render(<TweetControls />);
  await screen.findByText('Started by Analyst B');
  expect(EventStream.instances).toHaveLength(0);
  expect(screen.getByTitle('Stop streaming')).toBeDisabled();
  fireEvent.click(screen.getByText('C', { selector: '.collection-id' }));
  await waitFor(() => expect(savePersonalView).toHaveBeenCalledWith({ collection_id: 'C' }));
  await screen.findByText('Your selected collection was updated. Other analysts’ views are unchanged.');
  expect(tweetsAPI.activateCollection).not.toHaveBeenCalled();
  window.dispatchEvent(new Event('pagehide'));
  document.dispatchEvent(new Event('visibilitychange'));
  expect(streamingAPI.stop).not.toHaveBeenCalled(); expect(streamingAPI.stopBeacon).not.toHaveBeenCalled();
});

test('a viewer explicitly following a preview restores saved evidence on a capacity error without stopping the collector', async () => {
  render(<TweetControls />);
  await screen.findByText('Started by Analyst B');
  fireEvent.click(screen.getByRole('button', { name: 'Follow live preview in my view' }));
  expect(EventStream.instances).toHaveLength(1);
  act(() => EventStream.instances[0].emit('tweet', { id: 'temporary', text: 'preview' }));
  expect(dispatch).toHaveBeenCalledWith({ type: 'APPEND_TWEETS', payload: [{ id: 'temporary', text: 'preview' }] });
  await act(async () => EventStream.instances[0].emit('error', { error: 'Too many viewers' }));
  await screen.findByText(/Too many viewers.*continues/);
  expect(dispatch).toHaveBeenCalledWith({ type: 'SET_TWEETS', collectionId: 'A', payload: [{ id: 'A', text: 'saved' }] });
  expect(streamingAPI.stop).not.toHaveBeenCalled();
});

test('creator tab close disconnects its preview; explicit Stop finalizes only its personal selection', async () => {
  state.activeCollectionId = null;
  (useProjectTeam as jest.Mock).mockReturnValue({ isOwner: true, hasLease: true });
  (tweetsAPI.listCollections as jest.Mock).mockResolvedValue(result({ collections: [], active_collection_id: null }));
  (streamingAPI.status as jest.Mock).mockResolvedValue(result({ active: false, session: null }));
  (streamingAPI.start as jest.Mock).mockResolvedValue(result({ session: { ...otherStream, actor_id: 'a', actor_name: 'Analyst A' } }));
  (streamingAPI.stop as jest.Mock).mockResolvedValue(result({ session: { collection_id: 'own-result', tweets_filtered: 1 } }));
  render(<TweetControls />);
  await waitFor(() => expect(screen.getByRole('button', { name: 'Collect Tweets' })).not.toBeDisabled());
  fireEvent.click(screen.getByRole('button', { name: 'Collect Tweets' }));
  await screen.findByTitle('Stop streaming');
  window.dispatchEvent(new Event('pagehide'));
  expect(streamingAPI.stop).not.toHaveBeenCalled(); expect(streamingAPI.stopBeacon).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTitle('Stop streaming'));
  await waitFor(() => expect(savePersonalView).toHaveBeenCalledWith({ collection_id: 'own-result' }));
  expect(tweetsAPI.activateCollection).not.toHaveBeenCalled();
});

test('another analyst completing a job refreshes available results without moving the selected private collection', async () => {
  state.activeDomain.collection_config.mode = 'archive';
  (streamingAPI.status as jest.Mock).mockResolvedValue(result({ active: false, session: null }));
  (jobsAPI.getActive as jest.Mock).mockResolvedValue(result({ jobs: [{ job_id: 'other-job', actor_id: 'b', actor_name: 'Analyst B', status: 'running', config: { mode: 'archive' }, progress: {} }] }));
  (jobsAPI.getStatus as jest.Mock).mockResolvedValue(result({ job: { job_id: 'other-job', actor_id: 'b', status: 'completed', worker_active: false, result: { collection_id: 'new-result', counts: { filtered: 1 } } } }));
  render(<TweetControls />);
  await screen.findByTitle('Cancel collection');
  expect(screen.getByTitle('Cancel collection')).toBeDisabled();
  (tweetsAPI.listCollections as jest.Mock).mockResolvedValue(result({ collections: [collection('A'), collection('C'), collection('new-result')], active_collection_id: 'new-result' }));
  await act(async () => { jest.advanceTimersByTime(5001); });
  await screen.findByText('new-result', { selector: '.collection-id' });
  expect(tweetsAPI.getAllTweets).not.toHaveBeenCalledWith('shared', 'new-result', 'filtered');
  expect(savePersonalView).not.toHaveBeenCalled();
});

test('a selected collection persists immediately and finishes loading after leaving TweetControls', async () => {
  const pending = deferred();
  (tweetsAPI.getAllTweets as jest.Mock).mockImplementation((_key,id) => id === 'C' ? pending.promise : Promise.resolve(result({ tweets: [{ id: 'A', text: 'saved' }] })));
  const page = render(<TweetControls />); await screen.findByText('Started by Analyst B');
  await screen.findByText('C',{ selector: '.collection-id' }); dispatch.mockClear();
  fireEvent.click(screen.getByText('C',{ selector: '.collection-id' }));
  expect(savePersonalView).toHaveBeenCalledWith({ collection_id: 'C' });
  expect(dispatch).not.toHaveBeenCalledWith({ type: 'SET_TWEETS', payload: [] });
  page.unmount();
  await act(async () => { pending.resolve(result({ tweets: [{ id: 'C', text: 'chosen' }] })); });
  expect(dispatch).toHaveBeenCalledWith({ type: 'LOAD_TWEETS', collectionId: 'C', payload: [{ id: 'C', text: 'chosen' }] });
});

test('an initial saved read cannot replace a live preview followed while it was pending', async () => {
  const pending = deferred();
  (tweetsAPI.getAllTweets as jest.Mock).mockReturnValue(pending.promise);
  render(<TweetControls />); await screen.findByText('Started by Analyst B');
  fireEvent.click(screen.getByRole('button',{ name: 'Follow live preview in my view' }));
  dispatch.mockClear();
  await act(async () => { pending.resolve(result({ tweets: [{ id: 'old-history', text: 'saved' }] })); });
  expect(dispatch.mock.calls.some(([action]) => action.type === 'SET_TWEETS' && action.payload.some((tweet: any) => tweet.id === 'old-history'))).toBe(false);
});

test('a pending unfollow restore cannot overwrite a resumed live preview', async () => {
  render(<TweetControls />); await screen.findByText('Started by Analyst B');
  fireEvent.click(screen.getByRole('button',{ name: 'Follow live preview in my view' }));
  const pending = deferred(); (tweetsAPI.getAllTweets as jest.Mock).mockReturnValue(pending.promise);
  fireEvent.click(screen.getByRole('button',{ name: 'Stop following preview' }));
  expect(dispatch).toHaveBeenCalledWith({ type: 'SET_ACTIVE_COLLECTION', payload: 'A', reload: true });
  fireEvent.click(screen.getByRole('button',{ name: 'Follow live preview in my view' }));
  dispatch.mockClear();
  await act(async () => { pending.resolve(result({ tweets: [{ id: 'late-history', text: 'saved' }] })); });
  expect(dispatch.mock.calls.some(([action]) => action.type === 'SET_TWEETS' && action.payload.some((tweet: any) => tweet.id === 'late-history'))).toBe(false);
});

test('selecting the same saved collection exits a live preview and reloads its actual rows', async () => {
  render(<TweetControls />); await screen.findByText('Started by Analyst B');
  fireEvent.click(screen.getByRole('button',{ name: 'Follow live preview in my view' }));
  dispatch.mockClear();
  fireEvent.click(screen.getByText('A',{ selector: '.collection-id' }));
  await screen.findByText('Your selected collection was updated. Other analysts’ views are unchanged.');
  expect(dispatch).toHaveBeenCalledWith({ type: 'SET_LIVE_PREVIEW', payload: null });
  expect(dispatch).toHaveBeenCalledWith({ type: 'SET_ACTIVE_COLLECTION', payload: 'A', reload: true });
  expect(dispatch).toHaveBeenCalledWith({ type: 'LOAD_TWEETS', collectionId: 'A', payload: [{ id: 'A', text: 'saved' }] });
});

test('a pending job preview is discarded after unfollowing while status observation continues', async () => {
  (streamingAPI.status as jest.Mock).mockResolvedValue(result({ active: false, session: null }));
  const job = { job_id: 'job-live', actor_id: 'b', status: 'running', config: { mode: 'realtime' }, progress: {} };
  (jobsAPI.getActive as jest.Mock).mockResolvedValue(result({ jobs: [job] }));
  (jobsAPI.getStatus as jest.Mock).mockResolvedValue(result({ job }));
  const preview = deferred(); (jobsAPI.getPreview as jest.Mock).mockReturnValue(preview.promise);
  render(<TweetControls />);
  fireEvent.click(await screen.findByRole('button',{ name: 'Follow this collection in my view' }));
  await act(async () => { jest.advanceTimersByTime(5001); });
  expect(jobsAPI.getPreview).toHaveBeenCalled();
  await act(async () => fireEvent.click(screen.getByRole('button',{ name: 'Stop following preview' })));
  dispatch.mockClear();
  await act(async () => preview.resolve(result({ tweets: [{ id: 'late-preview', text: 'stale' }] })));
  expect(dispatch.mock.calls.some(([action]) => action.type === 'SET_TWEETS' && action.payload.some((tweet: any) => tweet.id === 'late-preview'))).toBe(false);
  await act(async () => { jest.advanceTimersByTime(5001); });
  expect(jobsAPI.getStatus).toHaveBeenCalledTimes(2);
});

test('a pending finalized-result read cannot replace a newer explicit saved selection', async () => {
  (streamingAPI.status as jest.Mock).mockResolvedValue(result({ active: false, session: null }));
  (jobsAPI.getActive as jest.Mock).mockResolvedValue(result({ jobs: [{ job_id: 'job-live', actor_id: 'b', status: 'running', config: { mode: 'realtime' }, progress: {} }] }));
  (jobsAPI.getStatus as jest.Mock).mockResolvedValue(result({ job: { job_id: 'job-live', status: 'completed', worker_active: false, result: { collection_id: 'finished' } } }));
  const saved = deferred();
  (tweetsAPI.getAllTweets as jest.Mock).mockImplementation((_key,id) => id === 'finished' ? saved.promise : Promise.resolve(result({ tweets: [{ id, text: 'saved' }] })));
  render(<TweetControls />);
  fireEvent.click(await screen.findByRole('button',{ name: 'Follow this collection in my view' }));
  await act(async () => { jest.advanceTimersByTime(5001); });
  expect(tweetsAPI.getAllTweets).toHaveBeenCalledWith('shared','finished','filtered');
  fireEvent.click(screen.getByText('C',{ selector: '.collection-id' }));
  await screen.findByText('Your selected collection was updated. Other analysts’ views are unchanged.');
  dispatch.mockClear();
  await act(async () => saved.resolve(result({ tweets: [{ id: 'late-finished', text: 'stale' }] })));
  expect(dispatch.mock.calls.some(([action]) => action.type === 'SET_TWEETS' && action.payload.some((tweet: any) => tweet.id === 'late-finished'))).toBe(false);
});
