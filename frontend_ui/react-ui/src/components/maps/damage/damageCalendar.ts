/** Calendar controls narrow the executed window using complete UTC days. */
export function datCalendarWindow(start: string, through: string): { start?: string; end?: string } {
  const day = (value: string): Date | undefined => {
    if (!value) return undefined;
    const parsed = new Date(`${value}T00:00:00.000Z`);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || !Number.isFinite(parsed.getTime()) || parsed.getUTCFullYear() < 1 || parsed.toISOString().slice(0,10) !== value) throw new Error('Choose valid UTC calendar dates.');
    return parsed;
  };
  const from = day(start), to = day(through);
  if (from && to && from > to) throw new Error('The from date must be on or before the through date.');
  return { start: from?.toISOString(), end: to ? new Date(to.getTime() + 86400000 - 1).toISOString() : undefined };
}
