import { setStorageScope } from './browserStorage';
import { forgetPersonalViewWrites, knownInterruptedViewWrite, PERSONAL_VIEW_WRITE_LIMIT, personalViewContainsPatch, personalViewWriteKey, recordPersonalViewWrite, samePersonalView } from './personalViewWrites';

beforeEach(() => { sessionStorage.clear(); setStorageScope(''); });
afterEach(() => { jest.restoreAllMocks(); setStorageScope(''); });

test('recovery requires the entire structural wire payload and exactly its next revision', () => {
  const key = personalViewWriteKey('P');
  const view: any = { radar_compare: true, center: [35, -97], unknown: { nested: [0, false, null], label: 'retained' } };
  const record = recordPersonalViewWrite(key, 'old-document', 3, view);
  const reordered: any = { unknown: { label: 'retained', nested: [0, false, null] }, center: [35, -97], radar_compare: true };
  expect(knownInterruptedViewWrite(key, 'new-document', reordered, 4)?.id).toBe(record.id);
  expect(knownInterruptedViewWrite(key, 'new-document', reordered, 5)).toBeUndefined();
  expect(knownInterruptedViewWrite(key, 'old-document', reordered, 4)).toBeUndefined();
  expect(knownInterruptedViewWrite(key, 'new-document', { ...view, unknown: { ...view.unknown, label: 'foreign edit' } }, 4)).toBeUndefined();
  expect(knownInterruptedViewWrite(key, 'new-document', { ...view, extra: true } as any, 4)).toBeUndefined();
});

test('second reload attempts retain the prior wire identity and acknowledgement clears only matching records', () => {
  const key = personalViewWriteKey('P');
  const old = recordPersonalViewWrite(key, 'first-document', 1, { radar_compare: true });
  const newer = recordPersonalViewWrite(key, 'second-document', 1, { radar_compare: false });
  expect(knownInterruptedViewWrite(key, 'third-document', { radar_compare: true }, 2)?.id).toBe(old.id);
  forgetPersonalViewWrites(key, [old.id]);
  expect(knownInterruptedViewWrite(key, 'third-document', { radar_compare: false }, 2)?.id).toBe(newer.id);
  expect(knownInterruptedViewWrite(key, 'third-document', { radar_compare: true }, 2)).toBeUndefined();
});

test('records are bounded, expire, and never cross analyst/project namespaces', () => {
  const clock = jest.spyOn(Date, 'now').mockReturnValue(1_000_000);
  setStorageScope('one'); const key = personalViewWriteKey('P');
  for (let index = 0; index < PERSONAL_VIEW_WRITE_LIMIT + 3; index++) recordPersonalViewWrite(key, `document-${index}`, index, { zoom: index });
  expect(JSON.parse(sessionStorage.getItem(key)!)).toHaveLength(PERSONAL_VIEW_WRITE_LIMIT);
  expect(knownInterruptedViewWrite(key, 'new', { zoom: 0 }, 1)).toBeUndefined();
  expect(knownInterruptedViewWrite(personalViewWriteKey('other'), 'new', { zoom: 10 }, 11)).toBeUndefined();
  setStorageScope('two'); expect(knownInterruptedViewWrite(personalViewWriteKey('P'), 'new', { zoom: 10 }, 11)).toBeUndefined();
  clock.mockReturnValue(1_300_001); expect(knownInterruptedViewWrite(key, 'new', { zoom: 10 }, 11)).toBeUndefined();
});

test('unavailable session storage fails closed without interrupting a normal write', () => {
  jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('Storage unavailable'); });
  const key = personalViewWriteKey('P');
  expect(() => recordPersonalViewWrite(key, 'old', 1, { radar_compare: true })).not.toThrow();
  expect(knownInterruptedViewWrite(key, 'new', { radar_compare: true }, 2)).toBeUndefined();
});

test('replay equality checks every base field while an already satisfied patch preserves unrelated fields', () => {
  expect(samePersonalView({ radar_compare: true, zoom: 3 }, { zoom: 3, radar_compare: true })).toBe(true);
  expect(samePersonalView({ radar_compare: true, zoom: 3 }, { zoom: 4, radar_compare: true })).toBe(false);
  expect(samePersonalView({}, undefined)).toBe(false);
  expect(personalViewContainsPatch({ zoom: 4, radar_compare: false }, { radar_compare: false })).toBe(true);
  expect(personalViewContainsPatch({ zoom: 4, radar_compare: true }, { radar_compare: false })).toBe(false);
});
