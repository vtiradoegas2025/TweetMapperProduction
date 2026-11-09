import { workspaceAPI } from '../services/workspace';
import { act, render, screen, waitFor } from '@testing-library/react';
import { AppProvider, useApp } from './AppContext';
import { domainsAPI, mapsAPI, tweetsAPI } from '../services/api';
import { setStorageScope } from '../utils/browserStorage';
import { knownInterruptedViewWrite, personalViewWriteKey, recordPersonalViewWrite } from '../utils/personalViewWrites';

jest.mock('../services/api', () => ({
  domainsAPI: { get: jest.fn(), set: jest.fn() },
  mapsAPI: { getState: jest.fn() },
  tweetsAPI: { getAllTweets: jest.fn() },
}));

let app: ReturnType<typeof useApp>;
function Probe() { app = useApp(); return <span>workspace available</span>; }
const project = (key: string) => ({ id: key, key, name: key, date: '', status: 'Local' });
function deferred() {
  let resolve!: (value: any) => void;
  const promise = new Promise<any>((r) => { resolve = r; });
  return { promise, resolve };
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear(); setStorageScope('');
  jest.clearAllMocks();
  (workspaceAPI.view as jest.Mock).mockResolvedValue({ data: { success: true, view: {}, revision: 0 } });
  (workspaceAPI.state as jest.Mock).mockResolvedValue({ data: { success: true, owner_id: null, revision: 1, lease: null, published_view: {}, presence: [] } });
  (workspaceAPI.saveView as jest.Mock).mockImplementation(async (_key, view) => ({ data: { success: true, view, revision: 1 } }));
  (domainsAPI.get as jest.Mock).mockResolvedValue({ data: { success: true, domain: null } });
  (mapsAPI.getState as jest.Mock).mockResolvedValue({ data: { success: true, state: null } });
  (tweetsAPI.getAllTweets as jest.Mock).mockResolvedValue({ data: { success: true, tweets: [] } });
});

test('late domain, tweet and saved-map reads cannot populate another project', async () => {
  const domain = deferred(), tweets = deferred(), map = deferred();
  (domainsAPI.get as jest.Mock).mockImplementation((key) => key === 'A' ? domain.promise : Promise.resolve({ data: { success: true, domain: { loaded_filename: 'B.geojson' } } }));
  (tweetsAPI.getAllTweets as jest.Mock).mockImplementation((key) => key === 'A' ? tweets.promise : Promise.resolve({ data: { success: true, tweets: [{ id: 'tweet-B' }] } }));
  (mapsAPI.getState as jest.Mock).mockImplementation((key) => key === 'A' ? map.promise : Promise.resolve({ data: { success: true, state: { basemap: 'streets' } } }));
  render(<AppProvider><Probe /></AppProvider>);
  act(() => app.dispatch({ type: 'SET_PROJECT', payload: project('A') }));
  await waitFor(() => expect(domainsAPI.get).toHaveBeenCalledWith('A'));
  const oldDispatch = app.dispatch;
  act(() => app.dispatch({ type: 'SET_PROJECT', payload: project('B') }));
  await waitFor(() => expect(app.state.activeDomain?.loaded_filename).toBe('B.geojson'));
  await act(async () => {
    domain.resolve({ data: { success: true, domain: { loaded_filename: 'A.geojson' } } });
    tweets.resolve({ data: { success: true, tweets: [{ id: 'tweet-A' }] } });
    map.resolve({ data: { success: true, state: { basemap: 'satellite' } } });
    oldDispatch({ type: 'SET_TWEETS', payload: [{ id: 'stream-A', text: '' }] });
  });
  expect(app.state.currentProject?.key).toBe('B');
  expect(app.state.activeDomain?.loaded_filename).toBe('B.geojson');
  expect(app.state.tweets.map((tweet) => tweet.id)).toEqual(['tweet-B']);
  expect(app.state.savedMapState?.basemap).toBe('streets');
});

test('domain cache quota exhaustion leaves the project usable in memory', async () => {
  render(<AppProvider><Probe /></AppProvider>);
  act(() => app.dispatch({ type: 'SET_PROJECT', payload: project('large') }));
  await waitFor(() => expect(domainsAPI.get).toHaveBeenCalledWith('large'));
  act(() => app.dispatch({ type: 'SET_DOMAIN_STATE', payload: {
    layers: [{ key: 'one', name: 'one', visible: true, geojson: { type: 'FeatureCollection', features: [{
      type: 'Feature', geometry: { type: 'Point', coordinates: [-97, 35] }, properties: { description: 'x'.repeat(5_100_000) },
    }] } }],
    selectedLayers: new Set(['one']), visibleLayers: new Set(['one']), collectionConfig: null, loadedFilename: 'large.geojson', executedAt: null,
  } }));
  expect(screen.getByText('workspace available')).toBeInTheDocument();
  expect(app.state.domainState?.layers).toHaveLength(1);
  expect(localStorage.getItem('domainState_large')).toBeNull();
});

test('switching projects clears unsaved domain layers immediately', async () => {
  render(<AppProvider><Probe /></AppProvider>);
  act(() => app.dispatch({ type: 'SET_PROJECT', payload: project('A') }));
  await waitFor(() => expect(domainsAPI.get).toHaveBeenCalledWith('A'));
  act(() => app.dispatch({ type: 'SET_DOMAIN_STATE', payload: {
    layers: [], selectedLayers: new Set(), visibleLayers: new Set(), collectionConfig: null, loadedFilename: 'A.geojson', executedAt: null,
  } }));
  act(() => app.dispatch({ type: 'SET_PROJECT', payload: project('B') }));
  expect(app.state.domainState?.loadedFilename).not.toBe('A.geojson');
  expect(localStorage.getItem('domainState_B')).not.toContain('A.geojson');
  await act(async () => {});
});

test('a late initial tweet read cannot refill an explicitly selected empty collection', async () => {
  const tweets = deferred();
  (tweetsAPI.getAllTweets as jest.Mock).mockReturnValue(tweets.promise);
  render(<AppProvider><Probe /></AppProvider>);
  act(() => app.dispatch({ type: 'SET_PROJECT', payload: project('A') }));
  await waitFor(() => expect(tweetsAPI.getAllTweets).toHaveBeenCalledWith('A'));
  act(() => { app.dispatch({ type: 'SET_ACTIVE_COLLECTION', payload: 'empty-selected' }); app.dispatch({ type: 'SET_TWEETS', payload: [] }); });
  await act(async () => tweets.resolve({ data: { success: true, collection_id: 'old-default', tweets: [{ id: 'old-active', text: 'stale' }] } }));
  expect(app.state.tweets).toEqual([]);
  expect(app.state.activeCollectionId).toBe('empty-selected');
});

test('late historical reads cannot fill a newly followed preview before its first row', async () => {
  render(<AppProvider><Probe /></AppProvider>);
  act(() => app.dispatch({ type: 'SET_PROJECT', payload: project('A') }));
  await waitFor(() => expect(app.state.savedMapStateLoaded).toBe(true));
  act(() => { app.dispatch({ type: 'SET_ACTIVE_COLLECTION', payload: 'selected' }); app.dispatch({ type: 'SET_LIVE_PREVIEW', payload: { kind: 'stream' } }); });
  act(() => app.dispatch({ type: 'LOAD_TWEETS', collectionId: 'selected', payload: [{ id: 'history', text: 'stale' }] }));
  expect(app.state.tweets).toEqual([]);
});

test('scoped saved restores and errors cannot affect another collection or a resumed preview', async () => {
  render(<AppProvider><Probe /></AppProvider>);
  act(() => app.dispatch({ type: 'SET_PROJECT', payload: project('A') }));
  await waitFor(() => expect(app.state.savedMapStateLoaded).toBe(true));
  act(() => app.dispatch({ type: 'SET_ACTIVE_COLLECTION', payload: 'new' }));
  act(() => {
    app.dispatch({ type: 'SET_TWEETS', collectionId: 'old', payload: [{ id: 'old', text: 'stale' }] });
    app.dispatch({ type: 'SET_ERROR', collectionId: 'old', payload: { message: 'old error' } });
    app.dispatch({ type: 'SET_LIVE_PREVIEW', payload: { kind: 'stream' } });
    app.dispatch({ type: 'SET_TWEETS', collectionId: 'new', payload: [{ id: 'history', text: 'stale' }] });
    app.dispatch({ type: 'SET_ERROR', collectionId: 'new', payload: { message: 'stale restore error' } });
  });
  expect(app.state.tweets).toEqual([]); expect(app.state.error).toBeNull();
  act(() => { app.dispatch({ type: 'SET_LIVE_PREVIEW', payload: null }); app.dispatch({ type: 'SET_ACTIVE_COLLECTION', payload: 'new', reload: true }); });
  expect(app.state.tweetsLoaded).toBe(false);
  act(() => app.dispatch({ type: 'SET_TWEETS', collectionId: 'new', payload: [{ id: 'saved-new', text: 'current' }] }));
  expect(app.state.tweets[0].id).toBe('saved-new');
});

test('a missing backend domain clears cached execution without automatically recreating it', async () => {
  localStorage.setItem('domainState_missing', JSON.stringify({
    layers: [], selectedLayers: [], visibleLayers: [], executedAt: '2026-03-01T00:00:00Z',
    collectionConfig: { mode: 'archive', start_time: '2026-03-01T00:00:00Z' },
  }));
  (domainsAPI.get as jest.Mock).mockRejectedValue({ response: { status: 404 } });
  render(<AppProvider><Probe /></AppProvider>);
  act(() => app.dispatch({ type: 'SET_PROJECT', payload: project('missing') }));
  await waitFor(() => expect(app.state.domainStateLoaded).toBe(true));
  expect(app.state.domainState?.executedAt).toBeNull();
  expect(app.state.activeDomain).toBeNull();
  expect(domainsAPI.set).not.toHaveBeenCalled();
});

test('stream replay deduplicates both existing tweets and duplicates within a batch', async () => {
  render(<AppProvider><Probe /></AppProvider>);
  act(() => app.dispatch({ type: 'SET_PROJECT', payload: project('A') }));
  await waitFor(() => expect(tweetsAPI.getAllTweets).toHaveBeenCalledWith('A'));
  act(() => app.dispatch({ type: 'SET_TWEETS', payload: [{ id: 'one', text: 'one' }] }));
  act(() => app.dispatch({ type: 'APPEND_TWEETS', payload: [
    { id: 'one', text: 'one' }, { id: 'two', text: 'two' }, { id: 'two', text: 'two' },
  ] }));
  expect(app.state.tweets.map((tweet) => tweet.id)).toEqual(['one', 'two']);
});

jest.mock('../services/workspace', () => ({ workspaceAPI: { view: jest.fn(), state: jest.fn(), saveView: jest.fn(), presence: jest.fn() } }));

test('restores the analyst personal evidence pin before the project published default', async () => {
  (workspaceAPI.view as jest.Mock).mockResolvedValue({ data: { success: true, view: { collection_id: 'my-collection', basemap: 'streets' }, revision: 3 } });
  (workspaceAPI.state as jest.Mock).mockResolvedValue({ data: { success: true, published_view: { collection_id: 'shared-default' }, revision: 8 } });
  render(<AppProvider><Probe /></AppProvider>);
  act(() => app.dispatch({ type: 'SET_PROJECT', payload: project('P') }));
  await waitFor(() => expect(tweetsAPI.getAllTweets).toHaveBeenCalledWith('P', 'my-collection'));
  expect(app.state.activeCollectionId).toBe('my-collection');
  expect(app.state.savedMapState?.basemap).toBe('streets');
  expect(workspaceAPI.saveView).not.toHaveBeenCalled();
});

test('serializes independent personal view patches without losing a preceding evidence pin', async () => {
  (workspaceAPI.view as jest.Mock).mockResolvedValue({ data: { success: true, view: { basemap: 'streets' }, revision: 3 } });
  const first = deferred();
  (workspaceAPI.saveView as jest.Mock).mockReturnValueOnce(first.promise).mockImplementationOnce(async (_key, view, revision) => ({ data: { success: true, view, revision: revision + 1 } }));
  render(<AppProvider><Probe /></AppProvider>);
  act(() => app.dispatch({ type: 'SET_PROJECT', payload: project('P') }));
  await waitFor(() => expect(app.state.savedMapStateLoaded).toBe(true));
  let a!: Promise<any>, b!: Promise<any>;
  act(() => { a = app.savePersonalView({ collection_id: 'B' }); b = app.savePersonalView({ radar_loop_id: 'R' }); });
  await waitFor(() => expect(workspaceAPI.saveView).toHaveBeenCalledTimes(1));
  await act(async () => { first.resolve({ data: { success: true, view: { basemap: 'streets', collection_id: 'B' }, revision: 4 } }); await a; await b; });
  expect(workspaceAPI.saveView).toHaveBeenLastCalledWith('P', { basemap: 'streets', collection_id: 'B', radar_loop_id: 'R' }, 4);
  expect(app.state.personalView?.radar_loop_id).toBe('R');
});

test('a personal view conflict stops automatic retries until the latest view is reloaded', async () => {
  (workspaceAPI.saveView as jest.Mock).mockRejectedValue({ response: { status: 412 } });
  render(<AppProvider><Probe /></AppProvider>);
  act(() => app.dispatch({ type: 'SET_PROJECT', payload: project('P') }));
  await waitFor(() => expect(app.state.savedMapStateLoaded).toBe(true));
  await act(async () => { await expect(app.savePersonalView({ collection_id: 'B' })).rejects.toEqual({ response: { status: 412 } }); });
  await act(async () => { await expect(app.savePersonalView({ radar_loop_id: 'R' })).rejects.toThrow(/another tab/); });
  expect(workspaceAPI.saveView).toHaveBeenCalledTimes(1);
});

async function personalWorkspace(key = 'P') {
  const mounted = render(<AppProvider><Probe /></AppProvider>);
  act(() => app.dispatch({ type: 'SET_PROJECT', payload: project(key) }));
  await waitFor(() => expect(app.state.currentProject?.key === key && app.state.savedMapStateLoaded).toBe(true));
  return mounted;
}

test('an interrupted own write permits exactly one fresh-CAS rebase after immediate reload, even when the stale snapshot already matches the patch', async () => {
  const initial: any = { basemap: 'streets', radar_compare: false, radar_field: 'reflectivity', unknown: { values: [0, false, null] } };
  let server = { view: initial, revision: 1 }, reads = 0, sends = 0, held: any;
  (workspaceAPI.view as jest.Mock).mockImplementation(async () => ({ data: { success: true, ...(++reads <= 2 ? { view: initial, revision: 1 } : server) } }));
  (workspaceAPI.saveView as jest.Mock).mockImplementation(async (_key, view, revision) => {
    if (++sends === 1) { held = JSON.parse(JSON.stringify(view)); return new Promise(() => {}); }
    if (revision !== server.revision) throw { response: { status: 412 } };
    server = { view, revision: revision + 1 }; return { data: { success: true, ...server } };
  });
  const first = await personalWorkspace();
  act(() => { void app.savePersonalView({ radar_compare: true }); });
  await waitFor(() => expect(sends).toBe(1)); first.unmount();
  await personalWorkspace();
  server = { view: Object.fromEntries(Object.entries(held).reverse()), revision: 2 };
  await act(async () => { await app.savePersonalView({ radar_compare: false }, { baseView: initial }); });
  expect((workspaceAPI.saveView as jest.Mock).mock.calls.map((call) => call[2])).toEqual([1, 1, 2]);
  expect(server).toEqual({ view: initial, revision: 3 });
  expect(app.state.personalView?.radar_compare).toBe(false);
  expect(sessionStorage.getItem(personalViewWriteKey('P'))).toBeNull();
});

test('two rapid reloads retain the original interrupted request identity until the newest intent acknowledges', async () => {
  const initial = { radar_compare: false, basemap: 'streets' };
  let server = { view: initial, revision: 1 }, reads = 0, sends = 0, held: any;
  (workspaceAPI.view as jest.Mock).mockImplementation(async () => ({ data: { success: true, ...( ++reads <= 3 ? { view: initial, revision: 1 } : server) } }));
  (workspaceAPI.saveView as jest.Mock).mockImplementation(async (_key, view, revision) => {
    sends++;
    if (sends <= 2) { if (sends === 1) held = JSON.parse(JSON.stringify(view)); return new Promise(() => {}); }
    if (revision !== server.revision) throw { response: { status: 412 } };
    server = { view, revision: revision + 1 }; return { data: { success: true, ...server } };
  });
  const first = await personalWorkspace();
  act(() => { void app.savePersonalView({ radar_compare: true }); });
  await waitFor(() => expect(sends).toBe(1)); first.unmount();
  const second = await personalWorkspace();
  act(() => { void app.savePersonalView({ radar_compare: false }, { baseView: initial }); });
  await waitFor(() => expect(sends).toBe(2)); second.unmount();
  await personalWorkspace(); server = { view: held, revision: 2 };
  await act(async () => { await app.savePersonalView({ radar_compare: false }, { baseView: initial }); });
  expect((workspaceAPI.saveView as jest.Mock).mock.calls.map((call) => call[2])).toEqual([1, 1, 1, 2]);
  expect(server.view.radar_compare).toBe(false); expect(server.revision).toBe(3);
});

test.each(['payload', 'revision'])('an unknown conflict stays blocked when the fresh %s does not prove the old own request', async (change) => {
  const initial = { radar_compare: false, zoom: 3 };
  const old = { radar_compare: true, zoom: 3 };
  recordPersonalViewWrite(personalViewWriteKey('P'), 'previous-document', 1, old);
  (workspaceAPI.view as jest.Mock).mockResolvedValueOnce({ data: { success: true, view: initial, revision: 1 } }).mockResolvedValue({ data: { success: true, view: change === 'payload' ? { ...old, zoom: 4 } : old, revision: change === 'revision' ? 3 : 2 } });
  (workspaceAPI.saveView as jest.Mock).mockRejectedValue({ response: { status: 412 } });
  await personalWorkspace();
  await act(async () => { await expect(app.savePersonalView({ radar_compare: false }, { baseView: initial })).rejects.toEqual({ response: { status: 412 } }); });
  await act(async () => { await expect(app.savePersonalView({ zoom: 5 })).rejects.toMatchObject({ code: 'personal_view_conflict' }); });
  expect(workspaceAPI.saveView).toHaveBeenCalledTimes(1);
});

test('a second conflict is never retried and rejected requests cannot become recovery evidence', async () => {
  const initial = { radar_compare: false }, old = { radar_compare: true };
  const key = personalViewWriteKey('P'); recordPersonalViewWrite(key, 'previous-document', 1, old);
  (workspaceAPI.view as jest.Mock).mockResolvedValueOnce({ data: { success: true, view: initial, revision: 1 } }).mockResolvedValue({ data: { success: true, view: old, revision: 2 } });
  (workspaceAPI.saveView as jest.Mock).mockRejectedValue({ response: { status: 412 } });
  await personalWorkspace();
  await act(async () => { await expect(app.savePersonalView({ radar_compare: false }, { baseView: initial })).rejects.toEqual({ response: { status: 412 } }); });
  expect(workspaceAPI.saveView).toHaveBeenCalledTimes(2);
  await act(async () => { await expect(app.savePersonalView({ zoom: 5 })).rejects.toMatchObject({ code: 'personal_view_conflict' }); });
  expect(knownInterruptedViewWrite(key, 'later-document', { radar_compare: false }, 3)).toBeUndefined();
});

test.each([{}, { baseView: undefined }, { baseView: { radar_compare: false, zoom: 2 } }])('unknown replay is rejected before sending any PUT (%j)', async (replay) => {
  (workspaceAPI.view as jest.Mock).mockResolvedValue({ data: { success: true, view: { radar_compare: true, zoom: 4 }, revision: 5 } });
  await personalWorkspace();
  await act(async () => { await expect(app.savePersonalView({ radar_compare: false }, replay)).rejects.toMatchObject({ code: 'personal_view_conflict' }); });
  expect(workspaceAPI.saveView).not.toHaveBeenCalled();
});

test('a replay whose interrupted own write already committed can pass preflight without knowing the old base', async () => {
  const old = { radar_compare: true, zoom: 4 };
  recordPersonalViewWrite(personalViewWriteKey('P'), 'previous-document', 1, old);
  (workspaceAPI.view as jest.Mock).mockResolvedValue({ data: { success: true, view: old, revision: 2 } });
  (workspaceAPI.saveView as jest.Mock).mockImplementation(async (_key, view, revision) => ({ data: { success: true, view, revision: revision + 1 } }));
  await personalWorkspace();
  await act(async () => { await app.savePersonalView({ radar_compare: false }, {}); });
  expect(workspaceAPI.saveView).toHaveBeenCalledWith('P', { radar_compare: false, zoom: 4 }, 2);
});

test('A to B to A restoration waits every appended old-A save before replacing its queue and revision', async () => {
  const initial = { radar_compare: false, zoom: 3 };
  let server = { view: initial as any, revision: 1 };
  const first = deferred(), second = deferred();
  (workspaceAPI.view as jest.Mock).mockImplementation(async (key) => ({ data: { success: true, ...(key === 'A' ? server : { view: {}, revision: 0 }) } }));
  (workspaceAPI.saveView as jest.Mock).mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise).mockImplementation(async (_key, view, revision) => ({ data: { success: true, view, revision: revision + 1 } }));
  await personalWorkspace('A');
  let a!: Promise<any>, b!: Promise<any>;
  act(() => { a = app.savePersonalView({ radar_compare: true }); });
  await waitFor(() => expect(workspaceAPI.saveView).toHaveBeenCalledTimes(1));
  act(() => app.dispatch({ type: 'SET_PROJECT', payload: project('B') }));
  await waitFor(() => expect(app.state.savedMapStateLoaded).toBe(true));
  act(() => app.dispatch({ type: 'SET_PROJECT', payload: project('A') }));
  act(() => { b = app.savePersonalView({ radar_loop_id: 'new-loop' }); });
  server = { view: { ...initial, radar_compare: true }, revision: 2 };
  await act(async () => { first.resolve({ data: { success: true, ...server } }); await a; });
  expect((workspaceAPI.view as jest.Mock).mock.calls.filter(([key]) => key === 'A')).toHaveLength(1);
  server = { view: { ...server.view, radar_loop_id: 'new-loop' }, revision: 3 };
  await act(async () => { second.resolve({ data: { success: true, ...server } }); await b; });
  await waitFor(() => expect(app.state.savedMapStateLoaded).toBe(true));
  await act(async () => { await app.savePersonalView({ radar_compare: false }); });
  expect(workspaceAPI.saveView).toHaveBeenLastCalledWith('A', { ...server.view, radar_compare: false }, 3);
});

test('a save started during a restoration GET is settled and reread instead of discarding its newer target', async () => {
  const initial = { radar_field: 'reflectivity', zoom: 3 };
  let server = { view: initial as any, revision: 1 }, readsA = 0;
  const snapshot = deferred();
  (workspaceAPI.view as jest.Mock).mockImplementation(async (key) => key === 'A' && ++readsA === 2 ? snapshot.promise : { data: { success: true, ...(key === 'A' ? server : { view: {}, revision: 0 }) } });
  (workspaceAPI.saveView as jest.Mock).mockImplementation(async (_key, view, revision) => { server = { view, revision: revision + 1 }; return { data: { success: true, ...server } }; });
  await personalWorkspace('A');
  act(() => app.dispatch({ type: 'SET_PROJECT', payload: project('B') }));
  await waitFor(() => expect(app.state.savedMapStateLoaded).toBe(true));
  act(() => app.dispatch({ type: 'SET_PROJECT', payload: project('A') }));
  await waitFor(() => expect(readsA).toBe(2));
  await act(async () => { await app.savePersonalView({ radar_field: 'velocity' }); });
  await act(async () => { snapshot.resolve({ data: { success: true, view: initial, revision: 1 } }); });
  await waitFor(() => expect(app.state.savedMapStateLoaded).toBe(true));
  expect(readsA).toBe(3); expect(app.state.personalView?.radar_field).toBe('velocity');
  await act(async () => { await app.savePersonalView({ zoom: 4 }); });
  expect(workspaceAPI.saveView).toHaveBeenLastCalledWith('A', { radar_field: 'velocity', zoom: 4 }, 2);
});

test('finalizing a followed collection preserves the existing map frame and viewport', async () => {
  render(<AppProvider><Probe /></AppProvider>);
  act(() => app.dispatch({ type: 'SET_PROJECT', payload: project('P') }));
  await waitFor(() => expect(app.state.savedMapStateLoaded).toBe(true));
  const map: any = { id: 'same-map', project_key: 'P', center: [35.6,-97.4], zoom: 12, basemap: 'streets', tweet_count: 1, domain_feature_count: 1, geojson: { type: 'FeatureCollection', features: [
    { type: 'Feature', properties: { layer_type: 'domain' }, geometry: { type: 'Point', coordinates: [-97.4,35.6] } },
    { type: 'Feature', properties: { layer_type: 'tweet', tweet_id: 'old' }, geometry: { type: 'Point', coordinates: [-97.4,35.6] } },
  ] } };
  act(() => app.dispatch({ type: 'SET_MAP', payload: map }));
  act(() => { app.dispatch({ type: 'SET_ACTIVE_COLLECTION', payload: 'new-saved' }); app.dispatch({ type: 'SET_TWEETS', payload: [{ id: 'new', text: 'saved' }] }); });
  expect(app.state.mapData?.id).toBe('same-map'); expect(app.state.mapData?.center).toEqual([35.6,-97.4]); expect(app.state.mapData?.zoom).toBe(12);
  expect(app.state.mapData?.geojson.features).toHaveLength(1); expect(app.state.tweets[0].id).toBe('new');
});
