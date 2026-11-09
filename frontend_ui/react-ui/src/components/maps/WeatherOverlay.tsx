/**
 * WeatherOverlay — toggleable NWS warnings context layer on the map.
 *
 * "Warnings" opens a per-type menu (Tornado Warning, Severe Thunderstorm
 * Warning, etc.); each type toggles independently. Archived NWS warning
 * polygons for the project event window are grouped by their `event` type and
 * colored by the warning's own color.
 *
 * Driven imperatively as a Leaflet control so toggles don't re-render the (large)
 * map component. Historical radar is handled by the post-event radar renderer;
 * this component intentionally does not mount live/current radar tiles.
 */
import React, { useEffect, useRef } from 'react';
import { useMap } from 'react-leaflet';
import L from 'leaflet';
import { warningsAPI } from '../../services/api';
import { apiErrorMessage } from '../../utils/apiError';

const esc = (s: any): string =>
  String(s ?? '').replace(/[&<>"]/g, (c) => (({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' } as Record<string, string>)[c]));

const warningColor = (p: any): string => {
  const color = String(p?.color || p?.inlineStyleColor || '').trim();
  return /^#[0-9a-f]{6}$/i.test(color) ? color : '#cc0000';
};

const warningType = (p: any): string =>
  (String(p?.event || p?.name || '').trim() || 'Warning');

const popupHtml = (p: any): string => {
  const title = p.event || p.name || 'NWS Warning';
  const headline = p.headline && p.headline !== title ? `<br/>${esc(p.headline)}` : '';
  const issued = p.issued ? `<br/><span>Issued: ${esc(p.issued)}</span>` : '';
  const expires = p.expires ? `<br/><span>Expires: ${esc(p.expires)}</span>` : '';
  const status = p.status ? `<br/><span>Status: ${esc(p.status)}</span>` : '';
  return `<div style="font-size:13px;line-height:1.35"><strong>${esc(title)}</strong>${headline}${issued}${expires}${status}</div>`;
};

interface WeatherOverlayProps {
  projectKey?: string;
  eventWindow?: { start?: string | null; end?: string | null };
  domainVersion?: string;
  canFetch?: boolean;
}

export const WeatherOverlay: React.FC<WeatherOverlayProps> = ({ projectKey, eventWindow, domainVersion, canFetch = true }) => {
  const map = useMap();
  const fetchAllowed = useRef(canFetch);
  fetchAllowed.current = canFetch;
  const eventStart = eventWindow?.start || null;
  const eventEnd = eventWindow?.end || null;

  useEffect(() => {
    const styleFor = (f: any) => {
      const color = warningColor(f?.properties || {});
      return { color, weight: 2, fillColor: color, fillOpacity: 0.12 };
    };

    // One Leaflet layer per warning type, toggled independently.
    const layersByType = new Map<string, L.GeoJSON>();
    const colorByType = new Map<string, string>();
    const disabledTypes = new Set<string>(); // types the user has turned off
    let open = false;
    let fetched = false;
    let disposed = false;
    let statusMsg = 'Show archived NWS warnings for the project event window';

    const control = new L.Control({ position: 'topright' });
    const wrap = L.DomUtil.create('div', 'leaflet-control warn-ctrl');
    const btn = L.DomUtil.create('button', 'map-ctrl-btn warn-toggle', wrap) as HTMLButtonElement;
    btn.type = 'button';
    btn.textContent = 'Warnings';
    const menu = L.DomUtil.create('div', 'warn-menu', wrap);
    menu.style.display = 'none';
    L.DomEvent.disableClickPropagation(wrap);
    L.DomEvent.disableScrollPropagation(wrap);

    const typeVisible = (type: string) => !disabledTypes.has(type);

    const applyVisibility = () => {
      layersByType.forEach((lyr, type) => {
        if (open && typeVisible(type)) lyr.addTo(map);
        else lyr.remove();
      });
    };

    const renderMenu = () => {
      menu.innerHTML = '';
      const types = Array.from(layersByType.keys()).sort();
      const summary = L.DomUtil.create('div', 'warn-empty', menu);
      summary.setAttribute('role', 'status');
      summary.textContent = statusMsg;
      if (!types.length) return;
      types.forEach((type) => {
        const row = L.DomUtil.create('label', 'warn-row', menu);
        const cb = L.DomUtil.create('input', '', row) as HTMLInputElement;
        cb.type = 'checkbox';
        cb.checked = typeVisible(type);
        cb.onchange = () => {
          if (cb.checked) disabledTypes.delete(type);
          else disabledTypes.add(type);
          applyVisibility();
        };
        const sw = L.DomUtil.create('span', 'warn-swatch', row);
        sw.style.background = colorByType.get(type) || '#cc0000';
        const label = L.DomUtil.create('span', 'warn-label', row);
        const count = layersByType.get(type)!.getLayers().length;
        label.textContent = `${type} (${count})`;
      });
    };

    const fetchAlerts = async () => {
      if (!projectKey) return;
      if (!fetchAllowed.current) {
        statusMsg = 'Verify or reload the shared project context before downloading warning polygons.';
        btn.title = statusMsg;
        renderMenu();
        return;
      }
      try {
        btn.disabled = true;
        statusMsg = 'Loading archived NWS warnings...';
        renderMenu();
        const res = await warningsAPI.get(projectKey, { start: eventStart, end: eventEnd });
        if (disposed) return;
        if (!fetchAllowed.current) {
          statusMsg = 'Shared project context changed. Reload it before downloading warning polygons.';
          btn.title = statusMsg;
          renderMenu();
          return;
        }
        const features = (res.data.warnings?.features || []).filter((ft: any) => ft && ft.geometry);
        layersByType.forEach((lyr) => lyr.remove());
        layersByType.clear();
        colorByType.clear();
        const byType = new Map<string, any[]>();
        for (const ft of features) {
          const type = warningType(ft.properties || {});
          if (!byType.has(type)) byType.set(type, []);
          byType.get(type)!.push(ft);
          if (!colorByType.has(type)) colorByType.set(type, warningColor(ft.properties || {}));
        }
        byType.forEach((feats, type) => {
          const lyr = L.geoJSON({ type: 'FeatureCollection', features: feats } as any, {
            style: styleFor,
            onEachFeature: (f, layer) => layer.bindPopup(popupHtml(f.properties || {})),
          });
          layersByType.set(type, lyr);
        });
        fetched = true;
        statusMsg = features.length
          ? `${features.length} archived NWS warning polygon${features.length === 1 ? '' : 's'}`
          : (res.data.message || 'No archived NWS warning polygons intersect this project window');
        const window = res.data.window;
        if (window?.start && window?.end) {
          statusMsg += ` · ${window.start} – ${window.end} (UTC event window)`;
        }
        if (window?.truncated) statusMsg += ' · Coverage is limited to the first part of the requested window; narrow the project window for complete coverage.';
        if (window?.unknown_validity_count) statusMsg += ` · ${window.unknown_validity_count} polygon(s) lack individual validity metadata.`;
        statusMsg += ' · Whole-window context; not synchronized to the radar frame.';
        btn.title = statusMsg;
        applyVisibility();
        renderMenu();
      } catch (e) {
        if (!disposed) {
          statusMsg = 'Warning archive unavailable. ' + await apiErrorMessage(e, 'Please retry the archive request.');
          if (disposed) return;
          btn.title = statusMsg;
          renderMenu();
          console.warn('[weather] archived warning fetch failed', e);
        }
      } finally {
        if (!disposed) btn.disabled = false;
      }
    };

    if (!projectKey) {
      btn.disabled = true;
      btn.title = 'Open a project before showing warnings';
      btn.style.opacity = '0.65';
    } else {
      btn.title = statusMsg;
    }

    btn.onclick = () => {
      if (!projectKey) return;
      open = !open;
      btn.classList.toggle('active', open);
      menu.style.display = open ? '' : 'none';
      if (open && !fetched) fetchAlerts();
      else applyVisibility();
      if (open) renderMenu();
    };

    control.onAdd = () => wrap;
    control.addTo(map);

    return () => {
      disposed = true;
      layersByType.forEach((lyr) => lyr.remove());
      control.remove();
    };
  }, [map, projectKey, eventStart, eventEnd, domainVersion]);

  return null;
};
