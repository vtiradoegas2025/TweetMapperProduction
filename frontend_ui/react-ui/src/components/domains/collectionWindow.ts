import { CollectionConfig } from '../../types';

/** Validate before saving/executing a domain or starting a collection. */
export function collectionWindowError(config: CollectionConfig, now = Date.now()): string | null {
  const start = Date.parse(config.start_time || '');
  if (!Number.isFinite(start)) return 'A valid start time is required.';
  if (start > now) return 'Start time cannot be in the future.';
  if (config.end_time) {
    const end = Date.parse(config.end_time);
    if (!Number.isFinite(end)) return 'End time must be a valid date and time.';
    if (end <= start) return 'End time must be after start time.';
    if (config.mode === 'archive' && end > now) return 'Archive end time cannot be in the future.';
    if (config.mode !== 'archive' && end <= now) return 'The realtime end time has passed. Choose a future end time or leave it empty.';
  }
  if (config.archive_window_days !== undefined && (
    !Number.isInteger(config.archive_window_days) || config.archive_window_days < 1
  )) return 'Archive window must be a positive whole number of days.';
  return null;
}
