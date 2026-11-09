/**
 * Map Toolbar Component
 * Provides map controls: basemap switcher, measure tool, fullscreen, layer control
 */
import React, { useState, useEffect, useRef } from 'react';
import { useMap } from 'react-leaflet';
import L from 'leaflet';
import './MapToolbar.css';

export type SimpleBasemap = 'streets' | 'satellite' | 'hybrid' | 'usgsTopo' | 'usgsImageryTopo';

interface MapToolbarProps {
  basemap?: SimpleBasemap;
  onBasemapChange?: (basemap: SimpleBasemap) => void;
  showDomainLayers?: boolean;
  showTweetLayers?: boolean;
  onToggleDomainLayers?: (show: boolean) => void;
  onToggleTweetLayers?: (show: boolean) => void;
  domainOpacity?: number;
  tweetOpacity?: number;
  onDomainOpacityChange?: (opacity: number) => void;
  onTweetOpacityChange?: (opacity: number) => void;
}

// Basemap configurations - Streets, Satellite, and Hybrid
const BASEMAPS: Record<SimpleBasemap, { name: string; url: string; attribution: string; overlay?: string }> = {
  streets: {
    name: 'Streets',
    url: 'https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',
    attribution: '© OpenStreetMap contributors',
  },
  satellite: {
    name: 'Satellite',
    url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
    attribution: '© Esri',
  },
  hybrid: {
    name: 'Hybrid',
    url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
    attribution: '© Esri',
    // Labels overlay - state lines, cities, roads
    overlay: 'https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}',
  },
  usgsTopo: {
    name: 'USGS Topo',
    url: 'https://basemap.nationalmap.gov/arcgis/rest/services/USGSTopo/MapServer/tile/{z}/{y}/{x}',
    attribution: 'USGS The National Map',
  },
  usgsImageryTopo: {
    name: 'USGS Imagery+Topo',
    url: 'https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryTopo/MapServer/tile/{z}/{y}/{x}',
    attribution: 'USGS The National Map',
  },
};

// Geodesic polygon area (Leaflet.draw formula) for the points as a closed ring.
// Module-level + pure so it isn't a reactive dependency of the measure effect.
function calculateArea(points: L.LatLng[]): string {
  if (points.length < 3) return '0 m²';
  const d2r = Math.PI / 180;
  const R = 6378137.0;
  let area = 0;
  for (let i = 0; i < points.length; i++) {
    const p1 = points[i];
    const p2 = points[(i + 1) % points.length];
    area += ((p2.lng - p1.lng) * d2r) * (2 + Math.sin(p1.lat * d2r) + Math.sin(p2.lat * d2r));
  }
  area = Math.abs((area * R * R) / 2.0);
  if (area < 1000000) return `${Math.round(area).toLocaleString()} m²`;
  return `${(area / 1000000).toFixed(2)} km²`;
}

export const MapToolbar: React.FC<MapToolbarProps> = ({
  basemap = 'hybrid',
  onBasemapChange,
  showDomainLayers = true,
  showTweetLayers = true,
  onToggleDomainLayers,
  onToggleTweetLayers,
  domainOpacity = 0.3,
  tweetOpacity = 0.8,
  onDomainOpacityChange,
  onTweetOpacityChange,
}) => {
  const map = useMap();
  const [currentBasemap, setCurrentBasemap] = useState<SimpleBasemap>(basemap);
  const [showBasemapMenu, setShowBasemapMenu] = useState(false);
  const [showLayerMenu, setShowLayerMenu] = useState(false);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [isMeasuring, setIsMeasuring] = useState(false);
  const [basemapOpacity, setBasemapOpacity] = useState(1);
  const [measurePoints, setMeasurePoints] = useState<L.LatLng[]>([]);
  const [measureLine, setMeasureLine] = useState<L.Polyline | null>(null);
  const [measureMarkers, setMeasureMarkers] = useState<L.Marker[]>([]);
  const basemapLayersRef = useRef<L.TileLayer[]>([]);
  const locationRequest = useRef({ active: true, id: 0 });
  useEffect(() => {
    locationRequest.current.active = true;
    const stop = () => { locationRequest.current.active = false; locationRequest.current.id += 1; };
    map.on('unload', stop);
    return () => { stop(); map.off('unload', stop); };
  }, [map]);

  useEffect(() => {
    setCurrentBasemap(basemap);
  }, [basemap]);

  useEffect(() => {
    basemapLayersRef.current.forEach((layer) => layer.remove());
    basemapLayersRef.current = [];

    const config = BASEMAPS[currentBasemap];
    const layers = [
      L.tileLayer(config.url, { attribution: config.attribution, zIndex: 100, opacity: basemapOpacity }),
    ];
    if (config.overlay) {
      layers.push(L.tileLayer(config.overlay, { attribution: '', zIndex: 110, opacity: basemapOpacity }));
    }
    layers.forEach((layer) => layer.addTo(map));
    basemapLayersRef.current = layers;

    return () => {
      layers.forEach((layer) => layer.remove());
      basemapLayersRef.current = basemapLayersRef.current.filter((layer) => !layers.includes(layer));
    };
  }, [map, currentBasemap, basemapOpacity]);

  // Handle basemap change
  const handleBasemapChange = (basemap: SimpleBasemap) => {
    setCurrentBasemap(basemap);
    setShowBasemapMenu(false);
    onBasemapChange?.(basemap);
  };

  // Handle fullscreen toggle
  const handleFullscreen = () => {
    // Keep existing evidence controls and context/update notices in the same
    // fullscreen subtree as the pixels they describe.
    const container = map.getContainer().closest<HTMLElement>('.deployment-map') || map.getContainer();
    
    if (!isFullscreen) {
      if (container.requestFullscreen) {
        container.requestFullscreen();
      } else if ((container as any).webkitRequestFullscreen) {
        (container as any).webkitRequestFullscreen();
      }
    } else {
      if (document.exitFullscreen) {
        document.exitFullscreen();
      } else if ((document as any).webkitExitFullscreen) {
        (document as any).webkitExitFullscreen();
      }
    }
  };

  // Listen for fullscreen changes
  useEffect(() => {
    const handleFullscreenChange = () => {
      setIsFullscreen(!!document.fullscreenElement);
    };
    
    document.addEventListener('fullscreenchange', handleFullscreenChange);
    document.addEventListener('webkitfullscreenchange', handleFullscreenChange);
    
    return () => {
      document.removeEventListener('fullscreenchange', handleFullscreenChange);
      document.removeEventListener('webkitfullscreenchange', handleFullscreenChange);
    };
  }, []);

  // Handle measure tool
  const handleMeasure = () => {
    if (isMeasuring) {
      // Stop measuring - clear everything
      clearMeasure();
      setIsMeasuring(false);
    } else {
      // Start measuring
      setIsMeasuring(true);
      map.getContainer().style.cursor = 'crosshair';
    }
  };

  const clearMeasure = () => {
    if (measureLine) {
      map.removeLayer(measureLine);
      setMeasureLine(null);
    }
    measureMarkers.forEach(marker => map.removeLayer(marker));
    setMeasureMarkers([]);
    setMeasurePoints([]);
    map.getContainer().style.cursor = '';
  };

  // Calculate distance between points
  const calculateDistance = (points: L.LatLng[]): string => {
    if (points.length < 2) return '0 m';
    
    let total = 0;
    for (let i = 1; i < points.length; i++) {
      total += points[i - 1].distanceTo(points[i]);
    }
    
    if (total < 1000) {
      return `${Math.round(total)} m`;
    }
    return `${(total / 1000).toFixed(2)} km`;
  };

  // Handle map click for measuring
  useEffect(() => {
    if (!isMeasuring) return;

    const handleClick = (e: L.LeafletMouseEvent) => {
      const newPoints = [...measurePoints, e.latlng];
      setMeasurePoints(newPoints);
      
      // Add marker
      const marker = L.marker(e.latlng, {
        icon: L.divIcon({
          className: 'measure-marker',
          html: `<div class="measure-marker-inner">${newPoints.length}</div>`,
          iconSize: [24, 24],
          iconAnchor: [12, 12],
        }),
      }).addTo(map);
      setMeasureMarkers(prev => [...prev, marker]);
      
      // Update line
      if (measureLine) {
        map.removeLayer(measureLine);
      }
      const line = L.polyline(newPoints, {
        color: '#475569',
        weight: 3,
        dashArray: '5, 10',
      }).addTo(map);
      
      // Show path length, plus enclosed (swath) area once it forms a polygon.
      if (newPoints.length >= 2) {
        const label =
          newPoints.length >= 3
            ? `Length: ${calculateDistance(newPoints)} · Area: ${calculateArea(newPoints)}`
            : `Length: ${calculateDistance(newPoints)}`;
        line.bindTooltip(label, {
          permanent: true,
          direction: 'center',
          className: 'measure-tooltip',
        });
      }
      
      setMeasureLine(line);
    };

    map.on('click', handleClick);
    
    return () => {
      map.off('click', handleClick);
    };
  }, [isMeasuring, measurePoints, measureLine, map]);

  // Handle zoom
  const handleZoomIn = () => map.zoomIn();
  const handleZoomOut = () => map.zoomOut();

  // Center the map on the user's current location (field use).
  const handleLocate = () => {
    if (typeof navigator === 'undefined' || !navigator.geolocation) return;
    const request = ++locationRequest.current.id;
    navigator.geolocation.getCurrentPosition(
      (pos) => { if (locationRequest.current.active && locationRequest.current.id === request) map.setView([pos.coords.latitude, pos.coords.longitude], Math.max(map.getZoom(), 13)); },
      () => { /* permission denied or unavailable */ },
      { enableHighAccuracy: true, timeout: 10000 }
    );
  };

  return (
    <div className="map-toolbar map-toolbar-left">
      {/* Basemap Switcher */}
      <div className="toolbar-group">
        <div className="toolbar-dropdown dropdown-right">
          <button
            className={`toolbar-btn ${showBasemapMenu ? 'active' : ''}`}
            onClick={() => {
              setShowBasemapMenu(!showBasemapMenu);
              setShowLayerMenu(false);
            }}
            title="Change Basemap"
          >
            <span className="toolbar-icon">🗺️</span>
          </button>
          {showBasemapMenu && (
            <div className="dropdown-menu dropdown-menu-right">
              <div className="dropdown-title">Basemap</div>
              {Object.entries(BASEMAPS).map(([key, config]) => (
                <button
                  key={key}
                  className={`dropdown-item ${currentBasemap === key ? 'active' : ''}`}
                  onClick={() => handleBasemapChange(key as SimpleBasemap)}
                >
                  {config.name}
                  {currentBasemap === key && <span className="check">✓</span>}
                </button>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* Layer Control */}
      <div className="toolbar-group">
        <div className="toolbar-dropdown dropdown-right">
          <button
            className={`toolbar-btn ${showLayerMenu ? 'active' : ''}`}
            onClick={() => {
              setShowLayerMenu(!showLayerMenu);
              setShowBasemapMenu(false);
            }}
            title="Layer Control"
          >
            <span className="toolbar-icon">📑</span>
          </button>
          {showLayerMenu && (
            <div className="dropdown-menu dropdown-menu-right">
              <div className="dropdown-title">Layers</div>
              <label className="dropdown-checkbox">
                <input
                  type="checkbox"
                  checked={showDomainLayers}
                  onChange={(e) => onToggleDomainLayers?.(e.target.checked)}
                />
                Domain Polygons
              </label>
              <label className="dropdown-checkbox">
                <input
                  type="checkbox"
                  checked={showTweetLayers}
                  onChange={(e) => onToggleTweetLayers?.(e.target.checked)}
                />
                Tweet Markers
              </label>
              <label className="toolbar-opacity-row">
                <span>Domain opacity</span>
                <input type="range" min="0" max="1" step="0.05" value={domainOpacity}
                  onChange={(e) => onDomainOpacityChange?.(Number(e.target.value))} />
              </label>
              <label className="toolbar-opacity-row">
                <span>Tweet opacity</span>
                <input type="range" min="0" max="1" step="0.05" value={tweetOpacity}
                  onChange={(e) => onTweetOpacityChange?.(Number(e.target.value))} />
              </label>
              <label className="toolbar-opacity-row">
                <span>Basemap opacity</span>
                <input type="range" min="0.15" max="1" step="0.05" value={basemapOpacity}
                  onChange={(e) => setBasemapOpacity(Number(e.target.value))} />
              </label>
            </div>
          )}
        </div>
      </div>

      {/* Zoom Controls */}
      <div className="toolbar-group">
        <button 
          className="toolbar-btn" 
          onClick={handleZoomIn}
          title="Zoom In"
        >
          <span className="toolbar-icon">+</span>
        </button>
        <button 
          className="toolbar-btn" 
          onClick={handleZoomOut}
          title="Zoom Out"
        >
          <span className="toolbar-icon">−</span>
        </button>
      </div>

      {/* Measure Tool */}
      <div className="toolbar-group">
        <button 
          className={`toolbar-btn ${isMeasuring ? 'active' : ''}`}
          onClick={handleMeasure}
          title={isMeasuring ? 'Stop Measuring' : 'Measure (path length + area)'}
        >
          <span className="toolbar-icon">📏</span>
        </button>
        {isMeasuring && (
          <button 
            className="toolbar-btn" 
            onClick={clearMeasure}
            title="Clear Measurement"
          >
            <span className="toolbar-icon">🗑️</span>
          </button>
        )}
      </div>

      {/* Locate me */}
      <div className="toolbar-group">
        <button
          className="toolbar-btn"
          onClick={handleLocate}
          title="Center on my location"
        >
          <span className="toolbar-icon">◎</span>
        </button>
      </div>

      {/* Fullscreen */}
      <div className="toolbar-group">
        <button 
          className={`toolbar-btn ${isFullscreen ? 'active' : ''}`}
          onClick={handleFullscreen}
          title={isFullscreen ? 'Exit Fullscreen' : 'Fullscreen'}
        >
          <span className="toolbar-icon">{isFullscreen ? '⊙' : '⛶'}</span>
        </button>
      </div>
    </div>
  );
};
