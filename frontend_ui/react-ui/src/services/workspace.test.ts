import { api } from './api';
import { workspaceAPI, AnnotationLayer } from './workspace';
import { forgetProjectAccess, projectAccess, rememberProjectAccess } from './projectAccess';
const features: GeoJSON.FeatureCollection = { type: 'FeatureCollection', features: [] };
const own: AnnotationLayer = { id: 'mine:a', name: 'A', owner_id: 'a', shared: false, revision: 2, features };
const adapter = jest.fn();
let original: any;
beforeEach(() => { original = api.defaults.adapter; api.defaults.adapter = adapter; adapter.mockReset(); forgetProjectAccess('p'); adapter.mockImplementation(async (config) => ({ status: 200, statusText: 'OK', headers: {}, config, data: { success: true, layer: { ...own, revision: 3 }, view: {} } })); });
afterEach(() => { api.defaults.adapter = original; forgetProjectAccess('p'); });
test('own annotation writes carry only their layer revision and credentials', async () => {
  rememberProjectAccess('p', { revision: 99, lease: { token: 'shared-token' } });
  await workspaceAPI.saveLayer('p', own, features);
  const request = adapter.mock.calls[0][0];
  expect(request.headers.get('If-Match')).toBe('"2"');
  expect(request.headers.get('X-Project-Lease')).toBeUndefined();
  expect(request.withCredentials).toBe(true);
});
test('shared layer writes use layer revision and update shared project metadata from response headers', async () => {
  rememberProjectAccess('p', { revision: 10, lease: { token: 'held-token' } });
  adapter.mockImplementation(async (config) => ({ status: 200, statusText: 'OK', headers: { 'x-project-revision': '11' }, config, data: { success: true, layer: { ...own, shared: true, revision: 3 } } }));
  await workspaceAPI.saveLayer('p', { ...own, shared: true }, features);
  expect(adapter.mock.calls[0][0].headers.get('If-Match')).toBe('"2"');
  expect(adapter.mock.calls[0][0].headers.get('X-Project-Lease')).toBe('held-token');
  expect(projectAccess('p')?.revision).toBe(11);
});
test('personal view revision is independent of the shared project revision', async () => {
  rememberProjectAccess('p', { revision: 50, lease: { token: 'not-needed' } });
  await workspaceAPI.saveView('p', { collection_id: 'collection-b' }, 4);
  expect(adapter.mock.calls[0][0].headers.get('If-Match')).toBe('"4"');
  expect(adapter.mock.calls[0][0].headers.get('X-Project-Lease')).toBeUndefined();
  expect(projectAccess('p')?.revision).toBe(50);
});
