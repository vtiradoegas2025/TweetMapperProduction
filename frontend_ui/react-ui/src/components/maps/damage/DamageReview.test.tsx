import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { DamageReview } from './DamageReview';
import { workspaceAPI } from '../../../services/workspace';
jest.mock('../../../context/TeamContext', () => ({ useIdentity: () => ({ actor: { id: 'a', name: 'A' } }), useProjectTeam: () => ({ isOwner: false, hasLease: false, state: { presence: [] } }) }));
jest.mock('../../../services/workspace', () => ({ workspaceAPI: { notes: jest.fn(), assignments: jest.fn(), assign: jest.fn(), saveNote: jest.fn() } }));
beforeEach(() => {
  localStorage.clear();
  (workspaceAPI.notes as jest.Mock).mockResolvedValue({ data: { notes: [{ actor_id: 'a', revision: 1, note: { text: 'Saved note' } }] } });
  (workspaceAPI.assignments as jest.Mock).mockResolvedValue({ data: { assignments: [] } });
  (workspaceAPI.assign as jest.Mock).mockResolvedValue({ data: { success: true } });
});
test('claiming an assignment preserves an independent unsaved review note and its base revision', async () => {
  render(<DamageReview projectKey="p" snapshotId="s" layer="points" objectId="1" />);
  fireEvent.click(screen.getByText('Team review and assignment'));
  await waitFor(() => expect(screen.getByLabelText('Your damage review note')).toHaveValue('Saved note'));
  fireEvent.change(screen.getByLabelText('Your damage review note'), { target: { value: 'Keep my unsaved draft' } });
  (workspaceAPI.notes as jest.Mock).mockResolvedValue({ data: { notes: [{ actor_id: 'a', revision: 2, note: { text: 'Newer other-tab note' } }] } });
  fireEvent.click(screen.getByRole('button', { name: 'Assign to me' }));
  await screen.findByText('Review assignment updated.');
  expect(screen.getByLabelText('Your damage review note')).toHaveValue('Keep my unsaved draft');
  (workspaceAPI.saveNote as jest.Mock).mockRejectedValue({ response: { status: 412, data: { error: 'Your note changed in another tab.' } } });
  fireEvent.click(screen.getByRole('button', { name: 'Save my note' }));
  await screen.findByText('Your note changed in another tab.');
  expect(workspaceAPI.saveNote).toHaveBeenCalledWith('p', 's', 'points', '1', { text: 'Keep my unsaved draft' }, 1);
  expect(screen.getByLabelText('Your damage review note')).toHaveValue('Keep my unsaved draft');
});
