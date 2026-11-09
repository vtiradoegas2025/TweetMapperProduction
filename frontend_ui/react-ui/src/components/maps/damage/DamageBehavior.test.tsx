import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';

import { damageAPI, jobsAPI } from '../../../services/api';
import { DamageAlert } from './DamageAlert';
import { passesDamageFilters } from './damageFilters';
import { useDamageData } from './useDamageData';

jest.mock('../../../services/api', () => ({
  damageAPI: {
    get: jest.fn(),
    status: jest.fn(),
    listSnapshots: jest.fn(),
    sync: jest.fn(),
    applySnapshot: jest.fn(),
    diff: jest.fn(),
  },
  jobsAPI: { getStatus: jest.fn() },
}));

const mockedDamage = damageAPI as jest.Mocked<typeof damageAPI>;
const mockedJobs = jobsAPI as jest.Mocked<typeof jobsAPI>;

const oldSnapshot: any = {
  snapshot_id: 'dat_20260630T120000_aaaaaa',
  metadata: { snapshot_id: 'dat_20260630T120000_aaaaaa' },
  layers: {
    points: { type: 'FeatureCollection', features: [{
      type: 'Feature',
      geometry: { type: 'Point', coordinates: [-97.5, 35.5] },
      properties: { objectid: 7 },
    }] },
    lines: { type: 'FeatureCollection', features: [] },
    polygons: { type: 'FeatureCollection', features: [] },
  },
  attachments: {},
};

const newSnapshot = { ...oldSnapshot, snapshot_id: 'dat_20260630T120100_bbbbbb' };

function Harness() {
  const damage = useDamageData('test-project-123');
  return (
    <>
      <div data-testid="snapshot">{damage.snapshot?.snapshot_id || 'none'}</div>
      <div data-testid="changed">{Array.from(damage.changedOids).join(',')}</div>
      <div data-testid="selected">{Array.from(damage.selectedOids).join(',')}</div>
      <div data-testid="time">{damage.timeMax ?? 'all'}</div>
      <button onClick={() => damage.sync()}>sync</button>
      <button onClick={() => damage.setSelectedOids(new Set([7]))}>select</button>
      <button onClick={() => damage.setTimeMax(123)}>time</button>
    </>
  );
}

describe('DAT apply behavior', () => {
  beforeEach(() => {
    jest.useFakeTimers();
    localStorage.clear();
    jest.clearAllMocks();
    mockedDamage.get.mockImplementation(async (_project, id) => ({ data: { success: true, snapshot: id === newSnapshot.snapshot_id ? newSnapshot : oldSnapshot } }) as any);
    mockedDamage.status.mockResolvedValue({ data: { success: true, status: { has_snapshot: true, has_new: false } } } as any);
    mockedDamage.listSnapshots.mockResolvedValue({ data: { success: true, snapshots: [], active_snapshot_id: oldSnapshot.snapshot_id, count: 0 } } as any);
  });

  afterEach(() => jest.useRealTimers());

  test('completed sync advances only the personal pin and never promotes project state', async () => {
    mockedDamage.sync.mockResolvedValue({ data: { success: true, job_id: 'job_123' } } as any);
    mockedJobs.getStatus.mockResolvedValue({
      data: { success: true, job: { status: 'completed', result: { snapshot_id: newSnapshot.snapshot_id } } },
    } as any);
    mockedDamage.diff.mockResolvedValue({
      data: {
        success: true,
        snapshot: newSnapshot,
        diff: {
          layers: { points: { added: [42], updated: [], removed: [] } },
        },
      },
    } as any);

    render(<Harness />);
    await waitFor(() => expect(screen.getByTestId('snapshot')).toHaveTextContent(oldSnapshot.snapshot_id));
    fireEvent.click(screen.getByText('select'));
    fireEvent.click(screen.getByText('time'));
    fireEvent.click(screen.getByText('sync'));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    await act(async () => {
      jest.advanceTimersByTime(2000);
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });

    await waitFor(() => expect(mockedDamage.get).toHaveBeenCalledWith('test-project-123', newSnapshot.snapshot_id));
    expect(mockedDamage.diff).toHaveBeenCalledWith('test-project-123', oldSnapshot.snapshot_id, newSnapshot.snapshot_id);
    expect(mockedDamage.applySnapshot).not.toHaveBeenCalled();
    expect(localStorage.getItem('dat:pin:test-project-123')).toBe(JSON.stringify(newSnapshot.snapshot_id));
    expect(screen.getByTestId('changed')).toHaveTextContent('42');
    expect(screen.getByTestId('selected')).toHaveTextContent('7');
    expect(screen.getByTestId('time')).toHaveTextContent('123');
  });

  test('failed sync keeps the existing snapshot pin and never applies', async () => {
    localStorage.setItem('dat:pin:test-project-123', JSON.stringify(oldSnapshot.snapshot_id));
    mockedDamage.sync.mockResolvedValue({ data: { success: true, job_id: 'job_failed' } } as any);
    mockedJobs.getStatus.mockResolvedValue({
      data: { success: true, job: { status: 'failed', error: 'NOAA unavailable' } },
    } as any);

    render(<Harness />);
    await waitFor(() => expect(screen.getByTestId('snapshot')).toHaveTextContent(oldSnapshot.snapshot_id));
    fireEvent.click(screen.getByText('sync'));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    await act(async () => {
      jest.advanceTimersByTime(2000);
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(mockedDamage.applySnapshot).not.toHaveBeenCalled();
    expect(localStorage.getItem('dat:pin:test-project-123')).toBe(JSON.stringify(oldSnapshot.snapshot_id));
    expect(screen.getByTestId('snapshot')).toHaveTextContent(oldSnapshot.snapshot_id);
  });
});

describe('DAT alert and filters', () => {
  test('alert waits for an explicit Update map click', () => {
    const onUpdate = jest.fn();
    render(<DamageAlert
      status={{ has_snapshot: true, has_new: true, total_new: 2, total_removed: 1 }}
      autoRefresh={false}
      syncing={false}
      onUpdate={onUpdate}
    />);
    expect(onUpdate).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('Update map'));
    expect(onUpdate).toHaveBeenCalledTimes(1);
  });

  test('WFO, damage, QC and photo filters compose', () => {
    const props = { objectid: 7, dat_layer: 'points', wfo: 'OUN', damage_txt: 'Roof removed', qc: 'yes' };
    const attachments: any = { '7': [{ id: 1, url: 'https://services.dat.noaa.gov/photo' }] };
    expect(passesDamageFilters(props, {
      wfo: 'OUN', damageType: 'roof', qcOnly: true, hasPhoto: true,
    }, attachments)).toBe(true);
    expect(passesDamageFilters(props, {
      wfo: 'TSA', damageType: 'roof', qcOnly: true, hasPhoto: true,
    }, attachments)).toBe(false);
  });
});

test('a failed live freshness check does not hide successfully loaded frozen damage data', async () => {
  localStorage.clear();
  mockedDamage.get.mockResolvedValue({ data: { success: true, snapshot: oldSnapshot } } as any);
  mockedDamage.listSnapshots.mockResolvedValue({ data: { success: true, snapshots: [{ snapshot_id: oldSnapshot.snapshot_id }] } } as any);
  mockedDamage.status.mockRejectedValue(new Error('Provider check unavailable'));
  render(<Harness />);
  await screen.findByText(oldSnapshot.snapshot_id);
});
