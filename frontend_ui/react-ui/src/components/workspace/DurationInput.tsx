import { useState } from 'react';

export function durationLabel(seconds: number): string {
  if (seconds % 3600 === 0) return `${seconds / 3600} hour${seconds === 3600 ? '' : 's'}`;
  if (seconds % 60 === 0) return `${seconds / 60} minute${seconds === 60 ? '' : 's'}`;
  return `${seconds} seconds`;
}

export function DurationInput({ label, seconds, min, max, onChange }: { label: string; seconds: number; min: number; max: number; onChange: (seconds: number) => void }) {
  const [unit, setUnit] = useState<'minutes' | 'hours'>(() => seconds >= 3600 ? 'hours' : 'minutes');
  const scale = unit === 'hours' ? 3600 : 60;
  return <label>{label}<span className="workspace-duration-input">
    <input aria-label={label} type="number" min={min / scale} max={max / scale} step="any" value={Number.isFinite(seconds) ? Number((seconds / scale).toFixed(6)) : ''} onChange={(event) => onChange(event.target.value === '' ? 0 : Math.round(Number(event.target.value) * scale))} />
    <select aria-label={`${label} unit`} value={unit} onChange={(event) => setUnit(event.target.value as 'minutes' | 'hours')}><option value="minutes">Minutes</option><option value="hours">Hours</option></select>
  </span></label>;
}
