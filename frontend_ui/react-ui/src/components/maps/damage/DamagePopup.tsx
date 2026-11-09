/**
 * Damage (DAT) feature popup.
 *
 * Renders a normalized DAT damage feature (point/line/polygon). The service
 * normalizes cross-layer field names (wfo = office|wfo, fatalities = deaths|
 * fatalities, wind = windspeed|maxwind) and adds *_iso date copies, so this
 * reads common keys regardless of layer. Damage surveys come from the snapshot
 * attachments (points only). No emojis (project style).
 */
import React, { useState } from 'react';
import { DamageAttachmentInfo, DamageLayerName } from '../../../types';
import { DamageReview } from './DamageReview';
import { efColor, normalizeEf } from './efScale';
import './DamagePopup.css';

interface DamagePopupProps {
  properties: Record<string, any>;
  projectKey?: string;
  snapshotId?: string;
  layer: DamageLayerName;
  attachments?: DamageAttachmentInfo[];
  selected?: boolean;
  onToggleSelect?: () => void;
}

const LAYER_LABEL: Record<DamageLayerName, string> = {
  points: 'Damage point',
  lines: 'Damage path',
  polygons: 'Damage area',
};

function fmtDate(props: Record<string, any>, field: string): string | null {
  const iso = props[`${field}_iso`] || props[field];
  if (!iso) return null;
  const d = new Date(iso);
  if (isNaN(d.getTime())) return typeof iso === 'string' ? iso : null;
  return d.toLocaleDateString('en-US', { year: 'numeric', month: 'short', day: 'numeric' });
}

export const DamagePopup: React.FC<DamagePopupProps> = ({ properties, layer, attachments, selected, onToggleSelect, projectKey, snapshotId }) => {
  const [expanded, setExpanded] = useState<string | null>(null);
  const p = properties || {};

  const ef = typeof p.efscale === 'string' && p.efscale.trim() ? p.efscale.trim() : normalizeEf(p.efscale);
  const title = (layer === 'points' && p.damage_txt) ? String(p.damage_txt) : LAYER_LABEL[layer];

  const facts: Array<[string, string]> = [];
  const add = (label: string, value: any) => {
    if (value !== null && value !== undefined && value !== '' && !(typeof value === 'number' && isNaN(value))) {
      facts.push([label, String(value)]);
    }
  };
  add('Wind', p.wind != null ? `${p.wind} mph` : null);
  add('WFO', p.wfo);
  add('Storm date', fmtDate(p, 'stormdate'));
  if (layer === 'points') add('Surveyed', fmtDate(p, 'surveydate'));
  add('Event', p.event_id);
  add('Injuries', p.injuries);
  add('Fatalities', p.fatalities);
  add('QC', p.qc === 'Y' ? 'Quality-controlled' : (p.qc === 'N' ? 'Preliminary' : null));

  const photos = (attachments || []).filter((a) => (a.content_type || '').startsWith('image/'));

  return (
    <div className="dat-popup">
      <div className="dat-popup-header">
        <span className="dat-ef-badge" style={{ backgroundColor: efColor(p.efscale) }}>{ef}</span>
        <span className="dat-popup-title">{title}</span>
      </div>

      {p.dod_txt && <div className="dat-popup-subtitle">{String(p.dod_txt)}</div>}

      {facts.length > 0 && (
        <dl className="dat-popup-facts">
          {facts.map(([label, value]) => (
            <div className="dat-fact" key={label}>
              <dt>{label}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
      )}

      {p.comments && <div className="dat-popup-comments">{String(p.comments)}</div>}

      {photos.length > 0 && (
        <div className="dat-popup-photos">
          {photos.slice(0, 4).map((a) => (
            <a
              key={String(a.id)}
              href={a.url}
              target="_blank"
              rel="noopener noreferrer"
              className="dat-photo"
              onClick={(e) => { e.preventDefault(); setExpanded(a.url); }}
              title="Open survey photo"
            >
              <img src={a.url} alt={a.name || 'Damage survey'} loading="lazy" />
            </a>
          ))}
          {photos.length > 4 && <span className="dat-photo-more">+{photos.length - 4}</span>}
        </div>
      )}

      {layer === 'points' && onToggleSelect && (
        <button
          type="button"
          className={`dat-popup-select${selected ? ' is-selected' : ''}`}
          onClick={onToggleSelect}
          title={selected ? 'Remove from export selection' : 'Add to export selection'}
        >
          {selected ? 'Selected for export' : 'Select for export'}
        </button>
      )}

      {projectKey && snapshotId && p.objectid != null && <DamageReview projectKey={projectKey} snapshotId={snapshotId} layer={layer} objectId={String(p.objectid)} />}
      <div className="dat-popup-source">NOAA Damage Assessment Toolkit</div>

      {expanded && (
        <div className="dat-image-modal" onClick={() => setExpanded(null)}>
          <img src={expanded} alt="Damage survey" />
          <button className="dat-modal-close" onClick={() => setExpanded(null)}>x</button>
        </div>
      )}
    </div>
  );
};
