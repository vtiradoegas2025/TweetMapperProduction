import React, { useCallback, useEffect, useMemo, useRef } from 'react';
import L from 'leaflet';
import { Marker, Popup, useMap } from 'react-leaflet';
import { RadarSite } from '../../../types';
import './radarStations.css';

const icons = new Map<string, L.DivIcon>();
function stationIcon(icao: string) {
  const text = icao.replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character]!));
  if (!icons.has(icao)) icons.set(icao, L.divIcon({
    className: 'radar-station-icon',
    html: `<span class="radar-station-code">${text}</span>`,
    iconSize: [48, 24], iconAnchor: [24, 12], popupAnchor: [0, -14],
  }));
  return icons.get(icao)!;
}

const StationLabel = React.memo(function StationLabel({ site, selected, displayed, selecting, onSelect }: {
  site: RadarSite; selected: boolean; displayed: boolean; selecting?: boolean; onSelect: (site: string) => void;
}) {
  const marker = useRef<L.Marker | null>(null);
  const position = useMemo<[number, number]>(() => [site.lat, site.lon], [site.lat, site.lon]);
  const icon = useMemo(() => stationIcon(site.icao), [site.icao]);
  const unavailable = site.has_data === false;
  const availability = unavailable ? 'No archived scans in this window' : site.has_data === true ? `${site.available_volumes ?? 'Available'} archived scans` : 'Archive availability unknown';
  const appearance = useCallback((layer = marker.current) => {
    const element = layer?.getElement();
    if (!element) return;
    element.classList.toggle('selected', selected);
    element.classList.toggle('displayed', displayed);
    element.classList.toggle('unavailable', unavailable);
    element.setAttribute('aria-label', site.icao);
    element.setAttribute('aria-disabled', String(unavailable || Boolean(selecting)));
    element.title = site.icao;
  }, [selected, displayed, unavailable, selecting, site.icao]);
  useEffect(() => appearance(), [appearance]);
  const eventHandlers = useMemo<L.LeafletEventHandlerFnMap>(() => ({
    add: (event) => appearance(event.target),
    click: () => { if (!unavailable && !selecting) onSelect(site.icao); },
    keydown: (event) => {
      const keyboard = (event as L.LeafletKeyboardEvent).originalEvent;
      if (keyboard.key === 'Enter' || keyboard.key === ' ' || keyboard.key === 'Spacebar') {
        keyboard.preventDefault();
        event.target.fire('click');
      }
    },
  }), [appearance, unavailable, selecting, onSelect, site.icao]);
  // Selection and availability change classes, not the Leaflet icon. Replacing
  // an icon calls Marker.update and can reproject it midway through a zoom.
  return <Marker ref={marker} position={position} icon={icon} title={site.icao} alt={site.icao} keyboard eventHandlers={eventHandlers}>
    <Popup><div className="radar-station-popup"><strong>Radar station {site.icao}</strong><p>{availability}</p>
      <p>{selected ? 'Selected station' : displayed ? 'Currently displayed' : 'Available radar station'}</p>
      <button type="button" disabled={unavailable || selecting} onClick={() => onSelect(site.icao)}>{selecting && selected ? 'Opening station…' : `Select ${site.icao}`}</button>
    </div></Popup>
  </Marker>;
});

export const RadarStations = React.memo(function RadarStations({ sites, visible, selectedSite, displayedSite, selecting, onSelect }: {
  sites: RadarSite[]; visible: boolean; selectedSite: string; displayedSite?: string; selecting?: boolean;
  onSelect: (site: string) => void;
}) {
  const map = useMap();
  const valid = useMemo(() => sites.filter((site) => Number.isFinite(site.lat) && Number.isFinite(site.lon) && Math.abs(site.lat) <= 90 && Math.abs(site.lon) <= 180), [sites]);
  const shown = useRef(false);
  const selected = valid.find((site) => site.icao === selectedSite);
  const selectedLat = selected?.lat;
  const selectedLon = selected?.lon;
  useEffect(() => {
    if (!visible) { shown.current = false; return; }
    if (shown.current || !valid.length) return;
    map.fitBounds(valid.map((site) => [site.lat,site.lon] as [number,number]),{padding:[40,40],maxZoom:8,animate:false});
    shown.current = true;
  }, [map, valid, visible]);
  useEffect(() => {
    if (!visible || !selectedSite) return;
    if (selectedLat != null && selectedLon != null) map.panInside([selectedLat,selectedLon],{padding:[40,40],animate:false});
  }, [map, visible, selectedSite, selectedLat, selectedLon]);
  if (!visible) return null;
  return <>{valid.map((site) => <StationLabel key={site.icao} site={site} selected={selectedSite === site.icao}
    displayed={displayedSite === site.icao} selecting={selecting} onSelect={onSelect} />)}</>;
});
