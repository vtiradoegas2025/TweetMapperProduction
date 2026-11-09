import { RadarProcessing } from '../../../types';

export function formatRadarTime(value?: string | null): string | null {
  if (!value) return null;
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return null;
  return `${date.toISOString().slice(0, 19).replace('T', ' ')} UTC`;
}

export function sweepTimeLabel(processing?: RadarProcessing): string {
  const start = formatRadarTime(processing?.sweep_start_time);
  if (!start) return 'Sweep acquisition time not recorded';
  const end = formatRadarTime(processing?.sweep_end_time);
  return `Sweep acquisition: ${start}${end && end !== start ? ` – ${end}` : ''}`;
}
