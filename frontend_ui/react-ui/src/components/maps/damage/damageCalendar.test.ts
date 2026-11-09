import { datCalendarWindow } from './damageCalendar';

test('same-day DAT selection includes the whole UTC day without crossing into the next date', () => {
  const window = datCalendarWindow('2026-11-07','2026-11-07');
  expect(window).toEqual({ start: '2026-11-07T00:00:00.000Z', end: '2026-11-07T23:59:59.999Z' });
  expect(Date.parse('2026-11-07T23:59:59.999Z')).toBeLessThanOrEqual(Date.parse(window.end!));
  expect(Date.parse('2026-11-08T00:00:00.000Z')).toBeGreaterThan(Date.parse(window.end!));
});
test('UTC day bounds remain stable across daylight saving and leap dates', () => {
  expect(datCalendarWindow('2026-03-08','2026-03-08').end).toBe('2026-03-08T23:59:59.999Z');
  expect(datCalendarWindow('2028-02-29','2028-02-29').end).toBe('2028-02-29T23:59:59.999Z');
});
test('blank bounds leave the executed domain window authoritative', () => {
  expect(datCalendarWindow('','')).toEqual({ start: undefined, end: undefined });
  expect(datCalendarWindow('','2026-11-07').start).toBeUndefined();
  expect(datCalendarWindow('2026-11-07','').end).toBeUndefined();
});
test('invalid and reversed calendar ranges fail before requesting new data', () => {
  expect(() => datCalendarWindow('2026-02-30','')).toThrow('valid UTC');
  expect(() => datCalendarWindow('bad','')).toThrow('valid UTC');
  expect(() => datCalendarWindow('2026-11-08','2026-11-07')).toThrow('on or before');
});
