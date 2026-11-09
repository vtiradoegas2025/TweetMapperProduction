import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { OperationsPage } from './OperationsPage';
import { operationsAPI, automationAPI } from '../../services/workspace';
import { jobsAPI } from '../../services/api';
import { useIdentity } from '../../context/TeamContext';

jest.mock('react-router-dom', () => {
  (globalThis as any).TextEncoder = require('util').TextEncoder;
  return jest.requireActual('react-router');
});
jest.mock('../../context/TeamContext', () => ({ useIdentity: jest.fn() }));
jest.mock('./WorkspaceNav', () => ({ WorkspaceNav: () => null, time: (value: unknown) => String(value || 'Not reported'), bytes: (value: number) => `${value} bytes` }));
jest.mock('../../services/workspace', () => ({
  operationsAPI: { status: jest.fn() }, automationAPI: { cancel: jest.fn(), retry: jest.fn() },
}));
jest.mock('../../services/api', () => ({ jobsAPI: { cancel: jest.fn() } }));

const actor = { id: 'analyst:owner', name: 'Owner', is_admin: false };
function response(status: any) { return { data: { success: true, status } }; }
function status(jobs: any[] = []) {
  return { identity: actor, capacity: { max_concurrent_jobs: 8, queue_limit: 128 },
    queue: { queued: 0, running: jobs.length }, jobs,
    disk: { free_bytes: 1000, used_bytes: 2000 }, budgets: { account_requests: 2 },
    providers: { spc: { state: 'not_checked', reason: 'No policy check yet' } },
    execution_hold: { paused: false }, dispatch_enabled: true, last_backup: null };
}
function mount() { return render(<MemoryRouter><OperationsPage /></MemoryRouter>); }

beforeEach(() => {
  jest.resetAllMocks();
  (useIdentity as jest.Mock).mockReturnValue({ actor });
  (operationsAPI.status as jest.Mock).mockResolvedValue(response(status()));
});

test('a restore hold is visible and reading status never resumes or starts work', async () => {
  (operationsAPI.status as jest.Mock).mockResolvedValue(response({ ...status(),
    execution_hold: { paused: true, reason: 'Restored queue and provider outcomes require reconciliation', requires_review: true },
  }));
  mount();
  expect(await screen.findByText(/Dispatch is paused/)).toHaveTextContent('Restored queue and provider outcomes require reconciliation');
  expect(screen.getByText(/Dispatch is paused/)).toHaveTextContent('Review pending work before resuming.');
  expect(operationsAPI.status).toHaveBeenCalledTimes(1);
  expect(jobsAPI.cancel).not.toHaveBeenCalled();
  expect(automationAPI.cancel).not.toHaveBeenCalled();
  expect(automationAPI.retry).not.toHaveBeenCalled();
});

test('only an owned running job exposes Cancel and cancellation uses its project and job ID', async () => {
  let jobs = [
    { job_id: 'mine', project_key: 'project-one', name: 'My DAT sync', status: 'running', actor_id: actor.id, actor_name: actor.name, can_cancel: true },
    { job_id: 'theirs', project_key: 'project-two', name: 'Other radar render', status: 'running', actor_id: 'analyst:other', actor_name: 'Other', can_cancel: false },
  ];
  (operationsAPI.status as jest.Mock).mockImplementation(async () => response(status(jobs)));
  (jobsAPI.cancel as jest.Mock).mockImplementation(async () => { jobs = jobs.map((job) => job.job_id === 'mine' ? { ...job, status: 'cancelled' } : job); return { data: { success: true } }; });
  mount();
  const mine = (await screen.findByText('My DAT sync')).closest('tr')!;
  const theirs = screen.getByText('Other radar render').closest('tr')!;
  expect(within(theirs).queryByRole('button', { name: 'Cancel' })).not.toBeInTheDocument();
  fireEvent.click(within(mine).getByRole('button', { name: 'Cancel' }));
  await waitFor(() => expect(jobsAPI.cancel).toHaveBeenCalledWith('project-one', 'mine'));
  await screen.findByText('cancelled');
  expect(automationAPI.cancel).not.toHaveBeenCalled();
});

test('a rejected cancellation retains the job and displays the backend reason', async () => {
  (operationsAPI.status as jest.Mock).mockResolvedValue(response(status([
    { job_id: 'mine', project_key: 'project-one', name: 'My collection', status: 'running', actor_id: actor.id },
  ])));
  (jobsAPI.cancel as jest.Mock).mockRejectedValue({ response: { status: 409, data: { error: 'The job is already finalizing; reload its latest state' } } });
  mount();
  fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('The job is already finalizing; reload its latest state');
  expect(screen.getByText('My collection')).toBeInTheDocument();
  expect(screen.getByText('running')).toBeInTheDocument();
});
