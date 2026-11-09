import { collectionWindowError } from './collectionWindow';

const now = Date.parse('2026-06-01T12:00:00Z');
const archive = { mode: 'archive' as const, start_time: '2026-06-01T10:00:00Z', end_time: '2026-06-01T11:00:00Z' };
test.each([
  [{ ...archive, start_time: '' }, /valid start time/],
  [{ ...archive, start_time: 'garbage' }, /valid start time/],
  [{ ...archive, start_time: '2026-06-01T13:00:00Z' }, /future/],
  [{ ...archive, end_time: '2026-06-01T10:00:00Z' }, /after start/],
  [{ ...archive, end_time: '2026-06-01T13:00:00Z' }, /future/],
  [{ ...archive, archive_window_days: 0 }, /positive whole/],
  [{ ...archive, archive_window_days: 1.5 }, /positive whole/],
])('rejects invalid collection window %p', (config, message) => {
  expect(collectionWindowError(config, now)).toMatch(message);
});
test('accepts historical archive windows and optional realtime deadlines', () => {
  expect(collectionWindowError(archive, now)).toBeNull();
  expect(collectionWindowError({ ...archive, mode: 'realtime', end_time: '2026-06-01T13:00:00Z' }, now)).toBeNull();
  expect(collectionWindowError({ ...archive, mode: 'realtime', end_time: undefined }, now)).toBeNull();
  expect(collectionWindowError({ ...archive, mode: 'realtime' }, now)).toMatch(/has passed/);
});
