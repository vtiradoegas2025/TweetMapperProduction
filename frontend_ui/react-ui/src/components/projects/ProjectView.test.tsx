import { workspaceAPI } from '../../services/workspace';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom';
import { AppProvider, useApp } from '../../context/AppContext';
import { projectsAPI, domainsAPI, mapsAPI, tweetsAPI } from '../../services/api';
import { ProjectView } from './ProjectView';

jest.mock('react-router-dom', () => {
  (globalThis as any).TextEncoder = require('util').TextEncoder;
  // CRA's Jest resolver predates package subpath exports (react-router/dom).
  // The public route components are re-exported unchanged from react-router.
  return jest.requireActual('react-router');
});
jest.mock('../domains/DomainEditor', () => ({ DomainEditor: () => null }));
jest.mock('../tweets/TweetControls', () => ({ TweetControls: () => null }));
jest.mock('../maps/DeploymentMap', () => ({ DeploymentMap: () => null }));
jest.mock('./ProjectManifest', () => ({ ProjectManifest: () => <p>Project workspace</p> }));
jest.mock('../../services/api', () => ({
  projectsAPI: { get: jest.fn() },
  domainsAPI: { get: jest.fn().mockResolvedValue({ data: { success: true, domain: null } }) },
  mapsAPI: { getState: jest.fn().mockResolvedValue({ data: { success: true, state: null } }) },
  tweetsAPI: { getAllTweets: jest.fn().mockResolvedValue({ data: { success: true, tweets: [] } }) },
}));

const project = (key: string) => ({ id: key, key, name: `Project ${key}`, date: '', status: 'Local' });
let currentKey: string | undefined;
function Harness() {
  const navigate = useNavigate();
  currentKey = useApp().state.currentProject?.key;
  return <>
    <button onClick={() => navigate('/project/B/manifest')}>Open B</button>
    <Routes><Route path="/project/:id/*" element={<ProjectView />} /></Routes>
  </>;
}
function mount(path: string) {
  return render(<AppProvider><MemoryRouter initialEntries={[path]}><Harness /></MemoryRouter></AppProvider>);
}

beforeEach(() => {
  localStorage.clear();
  jest.clearAllMocks();
  (workspaceAPI.view as jest.Mock).mockResolvedValue({ data: { success: true, view: {}, revision: 0 } });
  (workspaceAPI.state as jest.Mock).mockResolvedValue({ data: { success: true, owner_id: null, revision: 1, lease: null, published_view: {}, presence: [] } });
  (workspaceAPI.saveView as jest.Mock).mockImplementation(async (_key, view) => ({ data: { success: true, view, revision: 1 } }));
  (domainsAPI.get as jest.Mock).mockResolvedValue({ data: { success: true, domain: null } });
  (mapsAPI.getState as jest.Mock).mockResolvedValue({ data: { success: true, state: null } });
  (tweetsAPI.getAllTweets as jest.Mock).mockResolvedValue({ data: { success: true, tweets: [] } });
});

test('a bookmarked project loads from its URL rather than the cached project key', async () => {
  localStorage.setItem('currentProjectKey', 'A');
  (projectsAPI.get as jest.Mock).mockResolvedValue({ data: { success: true, project: project('B') } });
  mount('/project/B/manifest');
  await screen.findByRole('heading', { name: 'Project B' });
  expect(projectsAPI.get).toHaveBeenCalledWith('B');
  expect(projectsAPI.get).not.toHaveBeenCalledWith('A');
  expect(currentKey).toBe('B');
});

test('late route load cannot replace a newer route selection', async () => {
  let resolveA!: (value: any) => void;
  const pendingA = new Promise((resolve) => { resolveA = resolve; });
  (projectsAPI.get as jest.Mock).mockImplementation((key) => key === 'A' ? pendingA : Promise.resolve({ data: { success: true, project: project('B') } }));
  mount('/project/A/manifest');
  await waitFor(() => expect(projectsAPI.get).toHaveBeenCalledWith('A'));
  expect(screen.queryByText('Project workspace')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Open B' }));
  await screen.findByRole('heading', { name: 'Project B' });
  await act(async () => { resolveA({ data: { success: true, project: project('A') } }); });
  expect(currentKey).toBe('B');
  expect(screen.queryByRole('heading', { name: 'Project A' })).not.toBeInTheDocument();
});

test('a missing project does not expose a different project workspace', async () => {
  (projectsAPI.get as jest.Mock).mockRejectedValue({ response: { status: 404 } });
  mount('/project/missing/manifest');
  await screen.findByText('Project not found.');
  expect(screen.queryByText('Project workspace')).not.toBeInTheDocument();
});

jest.mock('../../services/workspace', () => ({ workspaceAPI: { view: jest.fn(), state: jest.fn(), saveView: jest.fn(), presence: jest.fn() } }));
