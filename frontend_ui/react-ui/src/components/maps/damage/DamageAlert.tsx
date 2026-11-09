/**
 * DamageAlert — non-blocking "new DAT data available" banner over the map.
 *
 * Shown when the freshness poll reports new/removed records (and auto-refresh is
 * off). Clicking Update triggers a sync, which swaps the keyed DAT layers
 * without disturbing map view-state. Dismissal is keyed to the change signature
 * so the banner re-appears when something else changes. No emojis (project style).
 */
import React, { useState } from 'react';
import { DamageStatus } from '../../../types';
import './DamageAlert.css';

interface DamageAlertProps {
  status: DamageStatus | null;
  autoRefresh: boolean;
  syncing: boolean;
  onUpdate: () => void;
  canUpdate?: boolean;
}

export const DamageAlert: React.FC<DamageAlertProps> = ({ status, autoRefresh, syncing, onUpdate, canUpdate = true }) => {
  const [dismissed, setDismissed] = useState<string | null>(null);

  if (!status || !status.has_new || autoRefresh || syncing) return null;

  const added = status.total_new || 0;
  const removed = status.total_removed || 0;
  const updated = status.total_updated || 0;
  const photos = status.total_attachment_changed || 0;
  const sig = JSON.stringify({ snapshot: status.comparison_snapshot_id || status.active_snapshot_id || '', added, updated, removed, photos, attachmentCounts: status.attachment_changed_counts, checkedAt: status.checked_content_at });
  if (dismissed === sig) return null;

  const parts: string[] = [];
  if (added) parts.push(`${added} new record${added === 1 ? '' : 's'}`);
  if (updated) parts.push(`${updated} changed record${updated === 1 ? '' : 's'}`);
  if (removed) parts.push(`${removed} removed record${removed === 1 ? '' : 's'}`);
  if (photos) parts.push(`${photos} photo update${photos === 1 ? '' : 's'}`);
  const summary = parts.join(' · ') || 'New damage updates';

  return (
    <div className="dat-alert" role="status">
      <span className="dat-alert-text">{summary} available.</span>
      <div className="dat-alert-actions">
        <button className="dat-alert-update" onClick={onUpdate} disabled={!canUpdate} title={!canUpdate ? 'Use the owner’s editing session and current shared domain before updating.' : undefined}>Update map</button>
        <button className="dat-alert-dismiss" onClick={() => setDismissed(sig)} aria-label="Dismiss">x</button>
      </div>
    </div>
  );
};
