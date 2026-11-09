import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { useState } from 'react';
import { IdentityProvider, ProjectCollaborationProvider, SharedEditingStatus } from './TeamContext';
import { workspaceAPI } from '../services/workspace';
import { setStorageScope } from '../utils/browserStorage';

jest.mock('../services/workspace', () => ({ workspaceAPI: { me: jest.fn(), state: jest.fn(), presence: jest.fn(), release: jest.fn() } }));

const api = workspaceAPI as jest.Mocked<typeof workspaceAPI>;
const actor = { id: 'analyst:one', name: 'One', is_admin: false, source: 'browser' as const };
const shared = { success: true, owner_id: actor.id, revision: 1, can_edit_shared: true, published_view: null, presence: [], lease: { token: 'test-token', actor_id: actor.id, expires_at: Date.now() / 1000 + 3600, fence: 1 } };
function mount() {
  function Workspace() {
    const [target, setTarget] = useState<HTMLDivElement | null>(null);
    return <><header><div ref={setTarget} /></header><SharedEditingStatus restoreTarget={target} /></>;
  }
  return render(<MemoryRouter><IdentityProvider><ProjectCollaborationProvider projectKey="sample"><Workspace /></ProjectCollaborationProvider></IdentityProvider></MemoryRouter>);
}

beforeEach(() => {
  jest.clearAllMocks();
  localStorage.clear();
  setStorageScope('');
  api.me.mockResolvedValue({ data: { success: true, actor } } as any);
  api.state.mockResolvedValue({ data: shared } as any);
  api.presence.mockResolvedValue({ data: { success: true } } as any);
  api.release.mockResolvedValue({ data: { success: true } } as any);
});

it('hides the full strip, restores it from the header, and keeps its shared editing action usable after reopening', async () => {
  mount();
  await screen.findByRole('button', { name: 'Finish shared edits' });
  fireEvent.click(screen.getByRole('button', { name: 'Hide workspace status' }));
  expect(screen.getByText('Your personal workspace')).not.toBeVisible();
  expect(document.querySelector('.team-strip')).not.toBeVisible();
  expect(screen.queryByRole('button', { name: 'Finish shared edits' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Show workspace status' })).toHaveAttribute('aria-expanded', 'false');
  expect(screen.getByRole('button', { name: 'Show workspace status' }).closest('header')).not.toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Show workspace status' }));
  expect(screen.getByText('You are editing shared project settings.')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Finish shared edits' }));
  await waitFor(() => expect(api.release).toHaveBeenCalledWith('sample'));
  expect(screen.getByText('Your personal workspace')).toBeVisible();
});

it('remembers collapse across remounts for the same analyst without hiding another analyst’s bar', async () => {
  const first = mount();
  fireEvent.click(await screen.findByRole('button', { name: 'Hide workspace status' }));
  first.unmount();
  const second = mount();
  await screen.findByRole('button', { name: 'Show workspace status' });
  second.unmount();
  api.me.mockResolvedValue({ data: { success: true, actor: { ...actor, id: 'analyst:two' } } } as any);
  mount();
  await screen.findByRole('button', { name: 'Hide workspace status' });
  expect(screen.getByText('Your personal workspace')).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Finish shared edits' })).not.toBeInTheDocument();
});

it('keeps collaboration errors visible when the descriptive bar is collapsed', async () => {
  api.state.mockRejectedValue(new Error('Unavailable'));
  mount();
  const alert = await screen.findByRole('alert');
  fireEvent.click(screen.getByRole('button', { name: 'Hide workspace status' }));
  expect(alert).toBeVisible();
  expect(screen.getByRole('button', { name: 'Show workspace status' })).toBeVisible();
});
