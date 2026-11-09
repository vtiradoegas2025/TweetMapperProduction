/**
 * DamageFeatureTable — a collapsible, searchable, sortable table of DAT damage
 * points in the sidebar. Clicking a row flies the map to that point (and the
 * map's fly-to opens its popup). No emojis (project style).
 */
import React, { useMemo, useState } from 'react';
import { efColor, normalizeEf } from './efScale';
import './DamageFeatureTable.css';

interface DamageFeatureTableProps {
  points: GeoJSON.Feature[];
  onFlyTo?: (lat: number, lon: number, objectId?: number) => void;
}

type SortKey = 'ef' | 'date' | 'damage';

const ROW_CAP = 300;

function pointLatLon(feature: GeoJSON.Feature): [number, number] | null {
  const g = feature.geometry;
  if (g && g.type === 'Point') {
    const c = (g as GeoJSON.Point).coordinates;
    if (Array.isArray(c) && c.length >= 2) return [c[1] as number, c[0] as number];
  }
  return null;
}

export const DamageFeatureTable: React.FC<DamageFeatureTableProps> = ({ points, onFlyTo }) => {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [sortKey, setSortKey] = useState<SortKey>('ef');

  const rows = useMemo(() => {
    const q = query.trim().toLowerCase();
    let list = points.map((f) => {
      const p: any = f.properties || {};
      return {
        feature: f,
        oid: p.objectid,
        ef: typeof p.efscale === 'string' && p.efscale.trim() ? p.efscale.trim() : normalizeEf(p.efscale),
        efBucket: normalizeEf(p.efscale),
        damage: String(p.damage_txt || p.dod_txt || ''),
        wfo: String(p.wfo || ''),
        stormMs: typeof p.stormdate === 'number' ? p.stormdate : 0,
        stormIso: String(p.stormdate_iso || ''),
      };
    });
    if (q) {
      list = list.filter((r) => `${r.ef} ${r.damage} ${r.wfo} ${r.oid}`.toLowerCase().includes(q));
    }
    list.sort((a, b) => {
      if (sortKey === 'date') return b.stormMs - a.stormMs;
      if (sortKey === 'damage') return a.damage.localeCompare(b.damage);
      return b.ef.localeCompare(a.ef); // EF: strongest first
    });
    return list;
  }, [points, query, sortKey]);

  if (!points.length) return null;

  return (
    <div className="dat-table">
      <button className="sidebar-title sidebar-title-toggle dat-table-toggle" onClick={() => setOpen(!open)}>
        Damage points table ({points.length}) <span className="dat-table-caret">{open ? '-' : '+'}</span>
      </button>
      {open && (
        <div className="dat-table-body">
          <div className="dat-table-controls">
            <input
              className="dat-table-search"
              type="text"
              placeholder="Search EF, damage, WFO..."
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            <select value={sortKey} onChange={(e) => setSortKey(e.target.value as SortKey)}>
              <option value="ef">Sort: EF</option>
              <option value="date">Sort: date</option>
              <option value="damage">Sort: damage</option>
            </select>
          </div>
          <div className="dat-table-scroll">
            <table>
              <tbody>
                {rows.slice(0, ROW_CAP).map((r, i) => {
                  const ll = pointLatLon(r.feature);
                  const clickable = Boolean(onFlyTo && ll);
                  return (
                    <tr
                      key={`${r.oid ?? 'row'}-${i}`}
                      className={clickable ? 'clickable' : ''}
                      onClick={() => { if (onFlyTo && ll) onFlyTo(ll[0], ll[1], r.oid != null ? Number(r.oid) : undefined); }}
                      title={clickable ? 'Zoom to this point' : undefined}
                    >
                      <td><span className="dat-table-ef" style={{ backgroundColor: efColor(r.efBucket) }}>{r.ef}</span></td>
                      <td className="dat-table-damage">{r.damage}</td>
                      <td className="dat-table-date">{r.stormIso ? r.stormIso.slice(0, 10) : ''}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {rows.length > ROW_CAP && <div className="dat-table-more">Showing first {ROW_CAP} of {rows.length}.</div>}
          </div>
        </div>
      )}
    </div>
  );
};
