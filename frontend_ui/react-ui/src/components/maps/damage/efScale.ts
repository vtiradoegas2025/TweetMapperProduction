/**
 * EF-scale color ramp + helpers for DAT damage features.
 *
 * DAT `efscale` is free-ish text: EF0..EF5, EFU, "EF3+", and non-tornado labels
 * like "TSTM/Wind", "Wind", "Tropical". We normalize to a canonical bucket for
 * coloring/filtering and keep unknown labels under an "Other" bucket.
 */

const EF_ORDER = ['EFU', 'EF0', 'EF1', 'EF2', 'EF3', 'EF4', 'EF5'] as const;
const OTHER_BUCKET = 'Other';

// Light -> dark red ramp by intensity; EFU/Other are neutral/blue.
const EF_COLORS: Record<string, string> = {
  EFU: '#9e9e9e',
  EF0: '#74c476',
  EF1: '#fed976',
  EF2: '#feb24c',
  EF3: '#fd8d3c',
  EF4: '#f03b20',
  EF5: '#bd0026',
};
const OTHER_COLOR = '#3388ff'; // TSTM/Wind/Tropical/Unknown

/** Canonical bucket for an efscale value: EF0..EF5 / EFU / "Other". */
export function normalizeEf(value: unknown): string {
  if (typeof value !== 'string') return OTHER_BUCKET;
  const v = value.trim().toUpperCase();
  if (!v) return OTHER_BUCKET;
  const m = v.match(/^EF(U|\d)/); // EF0..EF9 or EFU (also matches "EF3+")
  if (m) {
    const tag = `EF${m[1]}`;
    if (tag in EF_COLORS) return tag;
  }
  return OTHER_BUCKET;
}

/** Marker/feature color for an efscale value. */
export function efColor(value: unknown): string {
  return EF_COLORS[normalizeEf(value)] || OTHER_COLOR;
}

/** Legend buckets in display order (EF ramp + Other). */
export const EF_LEGEND: Array<{ bucket: string; color: string }> = [
  ...EF_ORDER.map((b) => ({ bucket: b, color: EF_COLORS[b] })),
  { bucket: OTHER_BUCKET, color: OTHER_COLOR },
];
