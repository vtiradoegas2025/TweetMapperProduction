import { act, render, screen, waitFor } from '@testing-library/react';
import { AnnotationProvider, useAnnotationWorkspace } from './AnnotationContext';
import { workspaceAPI, AnnotationLayer } from '../services/workspace';
import { annotationTabId, storeAnnotationDraft } from '../utils/annotationDrafts';
import { useIdentity, useProjectTeam } from './TeamContext';
import { useApp } from './AppContext';

jest.mock('../services/workspace', () => ({ workspaceAPI: { layers: jest.fn(), saveLayer: jest.fn(), createLayer: jest.fn(), history: jest.fn(), restoreLayer: jest.fn() } }));
jest.mock('./TeamContext', () => ({ useIdentity: jest.fn(), useProjectTeam: jest.fn() }));
jest.mock('./AppContext', () => ({ useApp: jest.fn() }));
const empty = (): GeoJSON.FeatureCollection => ({ type: 'FeatureCollection', features: [] });
const fc = (id: string): GeoJSON.FeatureCollection => ({ type: 'FeatureCollection', features: [{ type: 'Feature', id, properties: { text: id }, geometry: { type: 'Point', coordinates: [-97, 35] } }] });
let rows: AnnotationLayer[];
let current: NonNullable<ReturnType<typeof useAnnotationWorkspace>>;
const saveView = jest.fn();
const editingLayer = jest.fn();
function Probe() {
  current = useAnnotationWorkspace()!;
  return <><span data-testid="active">{current.activeId}</span><span data-testid="status">{current.status}</span><span data-testid="permission">{String(current.canEdit)}</span><span data-testid="recovery">{current.recovery ? 'draft found' : 'none'}</span><p>{current.error}</p></>;
}
const mount = () => render(<AnnotationProvider projectKey="p"><Probe /></AnnotationProvider>);
beforeEach(() => {
  jest.useFakeTimers(); localStorage.clear(); sessionStorage.clear(); jest.clearAllMocks();
  rows = [
    { id: 'shared:p', name: 'Shared', owner_id: '', shared: true, revision: 1, features: empty() },
    { id: 'mine:a', name: 'A', owner_id: 'a', shared: false, revision: 1, features: empty() },
    { id: 'mine:b', name: 'B', owner_id: 'b', shared: false, revision: 1, features: fc('b-original') },
  ];
  (useIdentity as jest.Mock).mockReturnValue({ actor: { id: 'a', name: 'A', is_admin: false } });
  (useProjectTeam as jest.Mock).mockReturnValue({ isOwner: false, hasLease: false, setEditingLayer: editingLayer });
  saveView.mockResolvedValue({}); (useApp as jest.Mock).mockReturnValue({ state: { personalView: {} }, savePersonalView: saveView });
  (workspaceAPI.layers as jest.Mock).mockImplementation(async () => ({ data: { success: true, layers: rows.map((row) => ({ ...row })) } }));
  (workspaceAPI.saveLayer as jest.Mock).mockImplementation(async (_key, base, features) => {
    const layer = { ...base, revision: base.revision + 1, features: JSON.parse(JSON.stringify(features)) };
    rows = rows.map((row) => row.id === layer.id ? layer : row);
    return { data: { success: true, layer } };
  });
  (workspaceAPI.createLayer as jest.Mock).mockImplementation(async (_key, name) => {
    const layer = { id: 'copy:a', name, owner_id: 'a', shared: false, revision: 1, features: empty() };
    rows.push(layer); return { data: { success: true, layer } };
  });
});
afterEach(async () => { await act(async () => {}); jest.useRealTimers(); });

test('autosaves only the actor-owned layer and keeps stable feature IDs', async () => {
  mount(); await screen.findByText('mine:a');
  act(() => { current.startEditing(); current.change(fc('stable-id')); });
  await act(async () => { jest.advanceTimersByTime(801); });
  await waitFor(() => expect(screen.getByTestId('status')).toHaveTextContent('saved'));
  expect(workspaceAPI.saveLayer).toHaveBeenCalledWith('p', expect.objectContaining({ id: 'mine:a', revision: 1 }), fc('stable-id'));
  expect(rows.find((row) => row.id === 'mine:b')!.features).toEqual(fc('b-original'));
  expect(rows.find((row) => row.id === 'shared:p')!.features).toEqual(empty());
  expect(current.draft).toBeNull();
});

test('other analyst layers remain read-only and the shared layer requires its owner lease', async () => {
  const view = mount(); await screen.findByText('mine:a');
  act(() => current.select('mine:b')); expect(current.canEdit).toBe(false);
  act(() => current.select('shared:p')); expect(current.canEdit).toBe(false);
  (useProjectTeam as jest.Mock).mockReturnValue({ isOwner: true, hasLease: true, setEditingLayer: editingLayer });
  view.rerender(<AnnotationProvider projectKey="p"><Probe /></AnnotationProvider>);
  expect(current.canEdit).toBe(true);
});

test('a stale draft stays recoverable and can be saved as a personal copy without replacing the original', async () => {
  const tab = annotationTabId();
  await storeAnnotationDraft({ key: `a:p:mine:a:${tab}`, actorId: 'a', projectKey: 'p', layerId: 'mine:a', tabId: tab, baseRevision: 0, features: fc('retained-work'), updatedAt: 1 });
  mount(); await screen.findByText('draft found'); expect(current.canEdit).toBe(false);
  act(() => current.restoreDraft());
  expect(current.status).toBe('conflict'); expect(current.draft).toEqual(fc('retained-work'));
  await act(async () => current.saveCopy());
  expect(current.activeId).toBe('copy:a');
  expect(rows.find((row) => row.id === 'copy:a')!.features).toEqual(fc('retained-work'));
  expect(rows.find((row) => row.id === 'mine:a')!.features).toEqual(empty());
});

test('save failure retains the draft and retry succeeds without losing it', async () => {
  (workspaceAPI.saveLayer as jest.Mock).mockRejectedValueOnce(new Error('Offline'));
  mount(); await screen.findByText('mine:a');
  act(() => current.change(fc('offline-work')));
  await act(async () => { jest.advanceTimersByTime(801); });
  await screen.findByText(/Offline.*retained/);
  expect(current.status).toBe('failed'); expect(current.draft).toEqual(fc('offline-work'));
  await act(async () => current.retry());
  expect(current.status).toBe('saved'); expect(rows.find((row) => row.id === 'mine:a')!.features).toEqual(fc('offline-work'));
});

test('an explicitly hidden-all personal layer view stays hidden across refresh', async () => {
  (useApp as jest.Mock).mockReturnValue({ state: { personalView: { annotation_layer_ids: [] } }, savePersonalView: saveView });
  mount(); await screen.findByText('mine:a'); expect(current.visible.size).toBe(0);
  await act(async () => { jest.advanceTimersByTime(15001); });
  expect(current.visible.size).toBe(0);
  act(() => current.toggleVisible('mine:a'));
  expect(saveView).toHaveBeenCalledWith({ annotation_layer_ids: ['mine:a'] });
});

test.each(['create', 'copy'])('%s persists the new personal layer visibility while keeping teammates hidden after reload', async (action) => {
  const appState = { personalView: { annotation_layer_ids: ['mine:a'] } };
  (useApp as jest.Mock).mockReturnValue({ state: appState, savePersonalView: saveView });
  saveView.mockImplementation(async (patch) => { appState.personalView = { ...appState.personalView, ...patch }; return appState.personalView; });
  const page = mount(); await screen.findByText('mine:a');
  if (action === 'copy') { act(() => current.change(fc('copy-content'))); await act(async () => current.saveCopy()); }
  else await act(async () => current.create('New personal layer'));
  expect(saveView).toHaveBeenCalledWith({ annotation_layer_ids: ['mine:a','copy:a'] });
  expect(current.visible.has('mine:b')).toBe(false);
  page.unmount(); mount(); await screen.findByText('mine:a');
  expect(current.visible.has('copy:a')).toBe(true);
  expect(current.visible.has('mine:b')).toBe(false);
  expect(current.visible.has('shared:p')).toBe(false);
});

test('an earlier visibility save acknowledgement cannot replace newer local hidden-layer choices', async () => {
  let personalView = { annotation_layer_ids: ['shared:p','mine:a','mine:b'] };
  (useApp as jest.Mock).mockImplementation(() => ({ state: { personalView }, savePersonalView: saveView }));
  const page = mount(); await screen.findByText('mine:a');
  act(() => current.toggleVisible('mine:b'));
  act(() => current.toggleVisible('shared:p'));
  personalView = { annotation_layer_ids: ['shared:p','mine:a'] };
  page.rerender(<AnnotationProvider projectKey="p"><Probe /></AnnotationProvider>);
  expect(Array.from(current.visible)).toEqual(['mine:a']);
});
