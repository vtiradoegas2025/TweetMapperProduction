import { filterDamageFeatures } from './damage/damageFilters';
import { AnnotationProvider } from '../../context/AnnotationContext';
import { AnnotationPanel } from './AnnotationPanel';
import { SidebarSection } from './SidebarSection';
import { domainContextKey, SharedDomainNotice } from './SharedDomainNotice';
import { MapLocateTarget, openLocatedPopup } from './mapLocate';
/**
 * Deployment Map Component
 * Displays map with domain layers, tweet markers, controls sidebar, and map tools
 */
import React, { useCallback, useEffect, useRef, useState, useMemo } from 'react';
import { restoreDisplayFilters, serializeDisplayFilters } from './mapViewState';
import { MapContainer, GeoJSON, useMap } from 'react-leaflet';
import L from 'leaflet';
import { useProjectTeam } from '../../context/TeamContext';
import { workspaceAPI } from '../../services/workspace';
import { observeMapResize, protectMapTeardown } from '../../utils/mapLifecycle';
import { mapsAPI, domainsAPI } from '../../services/api';
import { useApp } from '../../context/AppContext';
import { Toast } from '../common/Toast';
import { TweetMapMarker } from './TweetMapMarker';
import { MapToolbar, SimpleBasemap } from './MapToolbar';
import { useDamageData } from './damage/useDamageData';
import { DamageLayers } from './damage/DamageLayers';
import { DamageControls } from './damage/DamageControls';
import { DamageAlert } from './damage/DamageAlert';
import { DamageBoxSelect } from './damage/DamageBoxSelect';
import { DrawAnnotations } from './DrawAnnotations';
import { WeatherOverlay } from './WeatherOverlay';
import { useRadarLoop } from './radar/useRadarLoop';
import { RadarLayers } from './radar/RadarLayers';
import { RadarControls } from './radar/RadarControls';
import { RadarExtentNotice, radarDomainExtent } from './radar/RadarExtentNotice';
import { RadarStations } from './radar/RadarStations';
import { usePersistentState } from '../../hooks/usePersistentState';
import { Tweet, TweetFilters, TweetStats, SortOption } from '../../types';
import { readyDomainFeatureCount } from './defaults';
import { getTweetLonLat, isTweetWithinDomain } from './tweetDomain';
import 'leaflet/dist/leaflet.css';
import './TweetPopup.css';
import './MapToolbar.css';
import './DeploymentMap.css';

// Fit map to domain bounds on initial map render
const MapFitDomain: React.FC<{ geojson: GeoJSON.FeatureCollection | null }> = ({ geojson }) => {
  const map = useMap();
  const fittedRef = useRef(false);

  useEffect(() => {
    if (fittedRef.current || !geojson?.features?.length) return;
    try {
      const geoLayer = L.geoJSON(geojson);
      const bounds = geoLayer.getBounds();
      if (bounds.isValid()) {
        map.fitBounds(bounds, { padding: [50, 50], animate: false });
        fittedRef.current = true;
      }
    } catch (e) {
      // Silently fail - map will use default center
    }
  }, [map, geojson]);

  return null;
};

const MapSizeObserver: React.FC = () => {
  const map = useMap();
  useEffect(() => observeMapResize(map), [map]);
  return null;
};

// Fly-to helper: lives inside MapContainer so it has access to the map instance.
const MapFlyTo: React.FC<{ target: MapLocateTarget | null; onDone: () => void }> = ({ target, onDone }) => {
  const map = useMap();
  useEffect(() => {
    if (!target) return;
    map.flyTo(target.center, Math.max(map.getZoom(), 12), { duration: 0.8 });
    // Coordinates alone cannot distinguish city-level geolocation matches,
    // DAT points and personal annotations that occupy the same location.
    const timer = setTimeout(() => {
      openLocatedPopup(map, target);
      onDone();
    }, 900);
    return () => clearTimeout(timer);
  }, [target, map, onDone]);
  return null;
};

const normalizeBasemap = (value?: string | null): SimpleBasemap => {
  if (value === 'streets' || value === 'OpenStreetMap') return 'streets';
  if (value === 'satellite') return 'satellite';
  if (value === 'hybrid') return 'hybrid';
  if (value === 'usgsTopo') return 'usgsTopo';
  if (value === 'usgsImageryTopo') return 'usgsImageryTopo';
  return 'hybrid';
};

// Restore saved map view position (runs once after saved state loads)
const MapRestoreView: React.FC<{ center: [number, number]; zoom: number }> = ({ center, zoom }) => {
  const map = useMap();
  const restoredRef = useRef(false);
  useEffect(() => {
    if (restoredRef.current) return;
    restoredRef.current = true;
    map.setView(center, zoom, { animate: false });
  }, [map, center, zoom]);
  return null;
};

// Live cursor lat/lon readout. Updates the control's DOM imperatively so
// mousemove never triggers a React re-render of the (large) map component.
const CoordinateReadout: React.FC = () => {
  const map = useMap();
  useEffect(() => {
    const control = new L.Control({ position: 'bottomleft' });
    const div = L.DomUtil.create('div', 'leaflet-control map-ctrl-readout');
    div.style.display = 'none';
    control.onAdd = () => div;
    control.addTo(map);
    const onMove = (e: L.LeafletMouseEvent) => {
      div.style.display = '';
      div.textContent = `${e.latlng.lat.toFixed(4)}, ${e.latlng.lng.toFixed(4)}`;
    };
    const onOut = () => { div.style.display = 'none'; };
    map.on('mousemove', onMove);
    map.on('mouseout', onOut);
    return () => {
      map.off('mousemove', onMove);
      map.off('mouseout', onOut);
      control.remove();
    };
  }, [map]);
  return null;
};

export const DeploymentMap: React.FC = () => {
  const { state } = useApp();
  return state.currentProject?.key ? <AnnotationProvider key={state.currentProject.key} projectKey={state.currentProject.key}><DeploymentMapView /></AnnotationProvider> : <DeploymentMapView />;
};
const DeploymentMapView: React.FC = () => {
  const { state, dispatch, savePersonalView } = useApp();
  const team = useProjectTeam();
  const [sharedContextCurrent, setSharedContextCurrent] = useState(!team);
  const setContextStale = useCallback((stale: boolean) => setSharedContextCurrent(!stale), []);
  // mapData lives in AppContext so it survives tab switches.
  // Local alias for convenience; all writes go through dispatch.
  const mapData = state.mapData;
  const setMapData = useCallback((data: any) => dispatch({ type: 'SET_MAP', payload: data }), [dispatch]);
  const [generating, setGenerating] = useState(false);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<{ type: 'success' | 'error'; text: string } | null>(null);

  // Filters and visibility live in AppContext so they survive tab switches.
  // Initialize from context (prior visit), savedMapState (from API), or defaults.
  const contextSettings = state.mapViewSettings;
  const savedMapState = state.savedMapState;
  const [filters, setFilters] = useState<TweetFilters>(() => {
    if (contextSettings) return contextSettings.filters;
    return restoreDisplayFilters(savedMapState?.display_filters);
  });
  const [showDomainLayers, setShowDomainLayers] = useState(() =>
    contextSettings?.showDomainLayers ?? savedMapState?.domain_visible ?? true
  );
  const [showTweetLayers, setShowTweetLayers] = useState(() =>
    contextSettings?.showTweetLayers ?? savedMapState?.tweets_visible ?? true
  );
  const [basemap, setBasemap] = useState<SimpleBasemap>(() =>
    normalizeBasemap(contextSettings?.basemap || savedMapState?.basemap || mapData?.basemap)
  );
  const [sidebarCollapsed, setSidebarCollapsed] = usePersistentState('tm.ui.sidebarCollapsed', false);
  const [domainOpacity, setDomainOpacity] = usePersistentState('tm.ui.domainOpacity', 0.3);
  const [tweetOpacity, setTweetOpacity] = usePersistentState('tm.ui.tweetOpacity', 0.8);
  const [hasUnsavedChanges, setHasUnsavedChanges] = useState(false);
  const [mapCenter, setMapCenter] = useState<[number, number]>(() =>
    savedMapState?.center || mapData?.center || [39.8283, -98.5795]
  );
  const [mapZoom, setMapZoom] = useState(() =>
    savedMapState?.zoom ?? mapData?.zoom ?? 8
  );
  const leafletMapRef = useRef<L.Map | null>(null);
  const trackLeafletMap = useCallback((map: L.Map | null) => {
    leafletMapRef.current = map;
    protectMapTeardown(map);
  }, []);
  const [flyTarget, setFlyTarget] = useState<MapLocateTarget | null>(null);
  const [tweetListExpanded, setTweetListExpanded] = usePersistentState('tm.ui.tweetListExpanded', false);
  const clearFlyTarget = useCallback(() => setFlyTarget(null), []);

  const TWEET_LIST_PAGE_SIZE = 50;

  // Get tweets from state
  const allTweets: Tweet[] = useMemo(() => state.tweets ?? [], [state.tweets]);

  // Calculate tweet statistics
  const tweetStats: TweetStats = useMemo(() => {
    const stats: TweetStats = {
      total: allTweets.length,
      exact: 0,
      approximate: 0,
      unknown: 0,
      mappable: 0,
      withMedia: 0,
      withPhotos: 0,
      withVideos: 0,
    };

    allTweets.forEach((tweet) => {
      const locClass = tweet.location_class || 'unknown';
      if (locClass === 'exact') stats.exact++;
      else if (locClass === 'approximate') stats.approximate++;
      else stats.unknown++;

      // Count tweets that have valid coordinates for map display
      const coords = tweet.geo?.coordinates?.coordinates;
      if (Array.isArray(coords) && coords.length === 2) {
        const lon = Number(coords[0]);
        const lat = Number(coords[1]);
        if (Number.isFinite(lat) && Number.isFinite(lon) &&
            lat >= -90 && lat <= 90 && lon >= -180 && lon <= 180) {
          stats.mappable++;
        }
      }

      if (tweet.media && tweet.media.length > 0) {
        stats.withMedia++;
        if (tweet.media.some(m => m.type === 'photo')) stats.withPhotos++;
        if (tweet.media.some(m => m.type === 'video' || m.type === 'animated_gif')) stats.withVideos++;
      }
    });

    return stats;
  }, [allTweets]);

  // Filter and sort tweets based on current filters
  const filteredTweets = useMemo(() => {
    // First filter
    const filtered = allTweets.filter((tweet) => {
      // Location class filter
      const locClass = tweet.location_class || 'unknown';
      if (!filters.locationClasses[locClass as keyof typeof filters.locationClasses]) {
        return false;
      }

      // Media filters
      if (filters.mediaOnly && (!tweet.media || tweet.media.length === 0)) {
        return false;
      }
      if (filters.photosOnly && (!tweet.media || !tweet.media.some(m => m.type === 'photo'))) {
        return false;
      }
      if (filters.videosOnly && (!tweet.media || !tweet.media.some(m => m.type === 'video' || m.type === 'animated_gif'))) {
        return false;
      }

      // Min likes filter
      const likes = tweet.public_metrics?.like_count || 0;
      if (likes < filters.minLikes) {
        return false;
      }

      // Verified only filter
      if (filters.verifiedOnly && !tweet.author?.verified) {
        return false;
      }

      // Keyword filter
      if (filters.keyword.trim()) {
        const keyword = filters.keyword.toLowerCase().trim();
        const text = (tweet.text || '').toLowerCase();
        const username = (tweet.author?.username || '').toLowerCase();
        if (!text.includes(keyword) && !username.includes(keyword)) {
          return false;
        }
      }

      return true;
    });

    // Then sort
    if (filters.sortBy !== 'none') {
      filtered.sort((a, b) => {
        switch (filters.sortBy) {
          case 'likes_desc':
            return (b.public_metrics?.like_count || 0) - (a.public_metrics?.like_count || 0);
          case 'likes_asc':
            return (a.public_metrics?.like_count || 0) - (b.public_metrics?.like_count || 0);
          case 'date_desc':
            return new Date(b.created_at || 0).getTime() - new Date(a.created_at || 0).getTime();
          case 'date_asc':
            return new Date(a.created_at || 0).getTime() - new Date(b.created_at || 0).getTime();
          default:
            return 0;
        }
      });
    }

    return filtered;
  }, [allTweets, filters]);

  // Domain bounds for map rendering.
  // Priority: 1) activeDomain from backend  2) domainState layers from frontend  3) mapData fallback
  const domainGeoJSON = useMemo<GeoJSON.FeatureCollection | null>(() => {
    // 1. Server-authoritative domain (domain_selection.json)
    const activeDomainGeo = state.activeDomain?.geojson;
    if (activeDomainGeo?.features && activeDomainGeo.features.length > 0) {
      return activeDomainGeo;
    }
    // 2. Frontend domain state (visible layers from upload / localStorage)
    const ds = state.domainState;
    if (ds?.layers && ds.visibleLayers?.size > 0) {
      const features = ds.layers
        .filter(l => ds.visibleLayers.has(l.key))
        .flatMap(l => l.geojson?.features || []);
      if (features.length > 0) {
        return { type: 'FeatureCollection' as const, features } as GeoJSON.FeatureCollection;
      }
    }
    // 3. Fallback: extract domain features baked into mapData during generation
    const mapFeatures = mapData?.geojson?.features?.filter(
      (f: any) => f.properties?.layer_type === 'domain'
    ) || [];
    if (mapFeatures.length > 0) {
      return { type: 'FeatureCollection' as const, features: mapFeatures } as GeoJSON.FeatureCollection;
    }
    return null;
  }, [state.activeDomain?.geojson, state.domainState, mapData?.geojson]);

  // Stable key to force GeoJSON re-render when domain data changes
  const domainGeoKey = useMemo(() => {
    if (!domainGeoJSON) return 'no-domain';
    const ts = state.activeDomain?.executed_at || state.domainState?.executedAt || '';
    return `domain-${ts}-${domainContextKey({ geojson: domainGeoJSON, selected_layer_keys: [] })}`;
  }, [domainGeoJSON, state.activeDomain?.executed_at, state.domainState?.executedAt]);

  // The API re-clips filtered collection reads against the current executed
  // domain. Repeat the check here so stale state cannot leave old markers or
  // list entries visible while a changed domain is loading.
  const domainFilteredTweets = useMemo(
    () => filteredTweets.filter((tweet) => isTweetWithinDomain(tweet, domainGeoJSON)),
    [filteredTweets, domainGeoJSON],
  );
  const domainExcludedCount = filteredTweets.length - domainFilteredTweets.length;

  // When savedMapState arrives from AppContext (loaded eagerly on project change),
  // apply it to local state if this is the first mount for this project.
  const hadContextSettingsOnMount = useRef(!!contextSettings);
  const appliedSavedRef = useRef(!!contextSettings || state.savedMapStateLoaded);
  const [viewRestored, setViewRestored] = useState(appliedSavedRef.current);
  useEffect(() => {
    if (appliedSavedRef.current || !state.savedMapStateLoaded) return;
    appliedSavedRef.current = true;
    if (!hadContextSettingsOnMount.current && savedMapState) {
      if (savedMapState.center) setMapCenter(savedMapState.center);
      if (savedMapState.zoom != null) setMapZoom(savedMapState.zoom);
      if (savedMapState.basemap) setBasemap(normalizeBasemap(savedMapState.basemap));
      if (savedMapState.domain_visible !== undefined) setShowDomainLayers(savedMapState.domain_visible);
      if (savedMapState.tweets_visible !== undefined) setShowTweetLayers(savedMapState.tweets_visible);
      setFilters(restoreDisplayFilters(savedMapState.display_filters));
    }
    setViewRestored(true);
  }, [savedMapState, state.savedMapStateLoaded]);

  // Publish only after restoration; defaults must not outrun a pending read.
  useEffect(() => {
    if (!viewRestored) return;
    dispatch({
      type: 'SET_MAP_VIEW_SETTINGS',
      payload: { filters, showDomainLayers, showTweetLayers, basemap },
    });
  }, [filters, showDomainLayers, showTweetLayers, basemap, dispatch, viewRestored]);

  // Ensure domain bounds are always available for map display
  const projectKey = state.currentProject?.key;
  const radarEventWindow = {
    start: state.domainState?.collectionConfig?.start_time || state.activeDomain?.collection_config?.start_time,
    end: state.domainState?.collectionConfig?.end_time || state.activeDomain?.collection_config?.end_time,
  };

  // DAT (damage) data + per-user view prefs for this project. Called
  // unconditionally (before any early return) per the Rules of Hooks.
  const rememberView = useCallback((patch: Record<string, any>, replay?: { baseView?: Record<string, any> }) => {
    if (!state.savedMapStateLoaded || !savePersonalView) return;
    return (replay ? savePersonalView(patch, replay) : savePersonalView(patch)).then(()=>true).catch((error: any) => {
      const conflict = error?.response?.status === 412 || error?.code === 'personal_view_conflict';
      dispatch({ type: 'SET_ERROR', payload: {
        message: conflict ? 'Your personal view changed in another tab. Reload to use the latest saved view before making further changes.' : 'Your view is available here but could not be remembered. Save it again before leaving.', source: 'Personal view',
      } });
      return conflict ? 'conflict' as const : false;
    });
  }, [state.savedMapStateLoaded, savePersonalView, dispatch]);
  const damage = useDamageData(projectKey, { initialSnapshotId: state.personalView?.dat_snapshot_id, viewRestored: state.savedMapStateLoaded, preferences: state.personalView?.damage_preferences, canSync: sharedContextCurrent && (!team || (team.isOwner && team.hasLease)), onViewChange: rememberView });
  const radar = useRadarLoop(projectKey, radarEventWindow, { initialLoopId: state.personalView?.radar_loop_id, viewRestored: state.savedMapStateLoaded, preferences: state.personalView || undefined, canRender: sharedContextCurrent && (!team || (team.isOwner && team.hasLease)), contextReady: state.domainStateLoaded && sharedContextCurrent, domainVersion: domainContextKey(state.activeDomain), onViewChange: rememberView });
  const selectRadarSite = radar.selectSite;
  const defaultRadarSite = radar.candidates?.default_site;
  const [selectedRadarSite, setSelectedRadarSite] = useState('');
  const [radarStationSelectionRequest, setRadarStationSelectionRequest] = useState(0);
  const [showRadarStations, setShowRadarStations] = usePersistentState('tm.ui.radarStationsVisible', false);
  const radarBounds = useMemo(() => radarDomainExtent(domainGeoJSON), [domainGeoJSON]);
  const effectiveRadarSite = selectedRadarSite || radar.candidates?.default_site || radar.loop?.site;
  const radarStationNeedsRender = !radar.loop || (!!effectiveRadarSite && radar.loop.site !== effectiveRadarSite)
    || (!!radarBounds && (radar.loop.bbox?.length !== 4 || !radar.loop.bbox.every(Number.isFinite) || radarBounds.some((value, index) => Math.abs(value - radar.loop!.bbox[index]) > 1e-6)))
    || (!!radarEventWindow.start && Date.parse(radar.loop.window?.requested_start || radar.loop.window?.start || '') !== Date.parse(radarEventWindow.start))
    || (!!radarEventWindow.end && Date.parse(radar.loop.window?.requested_end || radar.loop.window?.end || '') !== Date.parse(radarEventWindow.end));
  useEffect(() => { if (radar.loop?.site) setSelectedRadarSite(radar.loop.site); }, [radar.loop?.loop_id, radar.loop?.site]);
  useEffect(() => { if(radar.renderSite)setSelectedRadarSite(radar.renderSite); },[radar.renderSite]);
  const chooseRadarSite = useCallback((site: string) => {
    setSidebarCollapsed(false);
    setRadarStationSelectionRequest((value) => value + 1);
    setSelectedRadarSite(site); setShowRadarStations(true);
    const effective = site || defaultRadarSite;
    if (effective) void selectRadarSite(effective, radarBounds);
  }, [selectRadarSite, defaultRadarSite, radarBounds, setShowRadarStations, setSidebarCollapsed]);

  const displayedDamagePoints = useMemo(() => damage.visibility?.points ? filterDamageFeatures(
    damage.snapshot?.layers?.points?.features || [], damage.efEnabled, damage.timeMax, damage.filters, damage.snapshot?.attachments || {},
  ) : [], [damage.snapshot, damage.visibility?.points, damage.efEnabled, damage.timeMax, damage.filters]);

  useEffect(() => {
    if (!projectKey || state.activeDomain?.geojson) return;
    const loadDomain = async () => {
      try {
        const response = await domainsAPI.get(projectKey);
        if (response.data.success && response.data.domain) {
          dispatch({ type: 'SET_DOMAIN', payload: response.data.domain });
        }
      } catch (error: any) {
        if (error?.response?.status !== 404) {
          console.warn('Failed to load domain bounds for map:', error);
        }
      }
    };
    loadDomain();
  }, [projectKey, state.activeDomain?.geojson, dispatch]);

  // Track unsaved changes when filters change
  useEffect(() => {
    if (!savedMapState) {
      setHasUnsavedChanges(!!mapData);
      return;
    }

    const filtersChanged =
      JSON.stringify(serializeDisplayFilters(filters)) !==
      JSON.stringify(serializeDisplayFilters(restoreDisplayFilters(savedMapState.display_filters))) ||
      showDomainLayers !== (savedMapState.domain_visible !== false) ||
      showTweetLayers !== (savedMapState.tweets_visible !== false) ||
      basemap !== normalizeBasemap(savedMapState.basemap) ||
      JSON.stringify(mapCenter) !== JSON.stringify(savedMapState.center) ||
      mapZoom !== savedMapState.zoom;

    setHasUnsavedChanges(filtersChanged);
  }, [filters, showDomainLayers, showTweetLayers, basemap, savedMapState, mapData, mapCenter, mapZoom]);

  // Save map state
  const handleSaveMap = async () => {
    if (!viewRestored || saving || state.livePreview) return;
    if (!state.currentProject?.key) {
      setMessage({ type: 'error', text: 'Please select a project first' });
      return;
    }
    
    setSaving(true);
    setMessage(null);
    
    try {
      const displayFilters = serializeDisplayFilters(filters);
      // Initial generation and animated navigation may not have emitted
      // moveend yet. Save the visible Leaflet viewport, not stale React state.
      const liveCenter = leafletMapRef.current?.getCenter();
      const center: [number, number] = liveCenter ? [liveCenter.lat, liveCenter.lng] : mapCenter;
      const zoom = leafletMapRef.current?.getZoom() ?? mapZoom;
      setMapCenter(center);
      setMapZoom(zoom);

      const payload = {
        project_key: state.currentProject.key,
        center, zoom, basemap, display_filters: displayFilters,
        domain_visible: showDomainLayers, tweets_visible: showTweetLayers,
        collection_id: state.activeCollectionId || undefined,
        dat_snapshot_id: damage.pinnedSnapshotId,
        radar_loop_id: radar.loop?.loop_id || null,
        saved_at: new Date().toISOString(),
      };
      const saved = savePersonalView
        ? await savePersonalView(payload)
        : (await mapsAPI.saveState(payload)).data.state;
      dispatch({ type: 'SET_SAVED_MAP_STATE', payload: saved });
      setHasUnsavedChanges(false);
      if (mapData) setMapData({ ...mapData, center, zoom, basemap });
      setMessage({ type: 'success', text: 'Your map view was saved. Other analysts’ views are unchanged.' });
    } catch (error: any) {
      setMessage({ type: 'error', text: `Failed to save map: ${error.response?.data?.error || error.message}` });
    } finally {
      setSaving(false);
    }
  };

  const handleGenerate = async () => {
    if (!state.currentProject) {
      setMessage({ type: 'error', text: 'Please select a project first' });
      return;
    }

    setGenerating(true);
    setMessage(null);
    try {
      const response = await mapsAPI.generate({
        project_key: state.currentProject.key,
        collection_id: state.activeCollectionId || undefined,
        tweets: state.livePreview ? allTweets : undefined,
        domain_geojson: domainGeoJSON || undefined,
        // Omit tweets — backend loads them from the active collection on disk.
        // Sending thousands of tweets in the request body hits nginx size limits
        // and wastes bandwidth for data the backend already has.
        layer_config: {
          min_likes: filters.minLikes,
        },
        display_filters: serializeDisplayFilters(filters),
        basemap,
        center: savedMapState?.center || undefined,
        zoom: savedMapState?.zoom ?? 8,
      });

      if (response.data.success) {
        setMapData(response.data.map);
        setMessage({ type: 'success', text: 'Map ready' });
      }
    } catch (error: any) {
      setMessage({ type: 'error', text: `Failed to generate map: ${error.response?.data?.error || error.message}` });
    } finally {
      setGenerating(false);
    }
  };

  const handleFilterChange = <K extends keyof TweetFilters>(
    key: K,
    value: TweetFilters[K]
  ) => {
    setFilters((prev) => {
      const next = { ...prev, [key]: value };
      // Make photosOnly and videosOnly mutually exclusive
      if (key === 'photosOnly' && value) next.videosOnly = false;
      if (key === 'videosOnly' && value) next.photosOnly = false;
      return next;
    });
  };

  const handleLocationClassToggle = (locClass: 'exact' | 'approximate' | 'unknown') => {
    setFilters((prev) => ({
      ...prev,
      locationClasses: {
        ...prev.locationClasses,
        [locClass]: !prev.locationClasses[locClass],
      },
    }));
  };

  // Get marker color based on location class
  const getMarkerColor = (locationClass?: string) => {
    switch (locationClass) {
      case 'exact':
        return '#10b981'; // green
      case 'approximate':
        return '#f59e0b'; // amber
      default:
        return '#ef4444'; // red
    }
  };

  const getValidLatLon = (tweet: Tweet): [number, number] | null => {
    const lonLat = getTweetLonLat(tweet);
    return lonLat ? [lonLat[1], lonLat[0]] : null;
  };

  // Component to track map view changes
  const MapViewTracker: React.FC = () => {
    const map = useMap();
    
    useEffect(() => {
      const onMoveEnd = () => {
        const center = map.getCenter();
        setMapCenter([center.lat, center.lng]);
        setMapZoom(map.getZoom());
      };
      
      map.on('moveend', onMoveEnd);
      map.on('zoomend', onMoveEnd);
      
      return () => {
        map.off('moveend', onMoveEnd);
        map.off('zoomend', onMoveEnd);
      };
    }, [map]);
    
    return null;
  };

  // Get domain info for stats
  const domainState = state.domainState;
  const domainLayers = domainState?.layers || [];
  const visibleLayers = domainState?.visibleLayers || new Set();
  const selectedLayerCount = readyDomainFeatureCount(domainGeoJSON, visibleLayers.size);
  const executedAt = domainState?.executedAt || state.activeDomain?.executed_at;

  // Auto-generate the map on first visit when data is available.
  // Subsequent tab switches reuse mapData persisted in AppContext.
  const autoGenTriggered = useRef(false);
  useEffect(() => {
    if (mapData || generating || autoGenTriggered.current || !viewRestored) return;
    const hasTweets = allTweets.length > 0;
    const hasDomain = selectedLayerCount > 0;
    if (hasTweets || hasDomain) {
      autoGenTriggered.current = true;
      handleGenerate();
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mapData, generating, allTweets.length, selectedLayerCount, viewRestored]);

  // Render the map placeholder if no data
  if (!mapData) {
    const hasTweets = allTweets.length > 0;
    const hasDomain = selectedLayerCount > 0;
    const isReady = hasTweets || hasDomain;

    return (
      <div className="deployment-map">
        <div className="map-placeholder-container">
          <div className="map-placeholder">
            <div className="placeholder-icon">🗺️</div>
            <h3>Generate Deployment Map</h3>
            
            {/* Pre-generation stats - sanity check */}
            <div className="pre-gen-stats">
              <h4>📊 Data Summary</h4>
              
              {/* Domain Stats */}
              <div className="stat-group">
                <div className="stat-label">Domain Layers:</div>
                <div className={`stat-value ${hasDomain ? 'stat-ready' : 'stat-missing'}`}>
                  {hasDomain ? (
                    <>
                      ✓ {selectedLayerCount} layer{selectedLayerCount !== 1 ? 's' : ''} selected
                      {domainLayers.length > selectedLayerCount && (
                        <span className="stat-detail"> (of {domainLayers.length} total)</span>
                      )}
                    </>
                  ) : (
                    '✗ No domain loaded'
                  )}
                </div>
              </div>

              {/* Tweet Stats */}
              <div className="stat-group">
                <div className="stat-label">Tweets Collected:</div>
                <div className={`stat-value ${hasTweets ? 'stat-ready' : 'stat-missing'}`}>
                  {hasTweets ? (
                    <>
                      ✓ {allTweets.length} tweet{allTweets.length !== 1 ? 's' : ''}
                      <span className="stat-detail">
                        {' '}({tweetStats.exact} exact, {tweetStats.approximate} approx)
                      </span>
                    </>
                  ) : (
                    '✗ No tweets collected'
                  )}
                </div>
              </div>

              {/* Execution Time */}
              {executedAt && (
                <div className="stat-group">
                  <div className="stat-label">Domain Executed:</div>
                  <div className="stat-value stat-ready">
                    ✓ {new Date(executedAt).toLocaleString()}
                  </div>
                </div>
              )}

              {/* Media Stats if tweets exist */}
              {hasTweets && tweetStats.withMedia > 0 && (
                <div className="stat-group">
                  <div className="stat-label">Media Content:</div>
                  <div className="stat-value stat-ready">
                    📸 {tweetStats.withPhotos} photos, 🎥 {tweetStats.withVideos} videos
                  </div>
                </div>
              )}
            </div>

            {!isReady && (
              <p className="placeholder-warning">
                ⚠️ Load a domain and collect tweets before generating the map.
              </p>
            )}

            <button 
              className="btn-primary btn-generate" 
              onClick={handleGenerate} 
              disabled={generating || !isReady || !viewRestored}
            >
              {generating ? 'Generating...' : 'Generate Map'}
            </button>
          </div>
        </div>
        <Toast message={message} onClose={() => setMessage(null)} />
      </div>
    );
  }

  return (
    <div className="deployment-map">
      {/* Sidebar with controls */}
      <div className={`map-sidebar ${sidebarCollapsed ? 'collapsed' : ''}`}>
        <button 
          className="sidebar-toggle"
          onClick={() => { setRadarStationSelectionRequest(0); setSidebarCollapsed(!sidebarCollapsed); }}
          title={sidebarCollapsed ? 'Expand sidebar' : 'Collapse sidebar'}
        >
          {sidebarCollapsed ? '▶' : '◀'}
        </button>

        {!sidebarCollapsed && (
          <>
            {/* Statistics */}
            <div className="sidebar-section">
              <h3 className="sidebar-title">Tweet Statistics</h3>
              {state.tweetsLoaded === false && <p className="personal-view-note" role="status">{state.error?.source === 'TweetControls' ? 'The selected collection is not loaded. Choose it again or reload to retry.' : 'Loading the selected collection…'}</p>}
              <div className="stats-grid">
                <div className="stat-box">
                  <span className="stat-number">{tweetStats.total}</span>
                  <span className="stat-label">Total</span>
                </div>
                <div className="stat-box stat-exact">
                  <span className="stat-number">{tweetStats.exact}</span>
                  <span className="stat-label">Exact</span>
                </div>
                <div className="stat-box stat-approx">
                  <span className="stat-number">{tweetStats.approximate}</span>
                  <span className="stat-label">Approx</span>
                </div>
                <div className="stat-box stat-unknown">
                  <span className="stat-number">{tweetStats.unknown}</span>
                  <span className="stat-label">Unknown</span>
                </div>
              </div>
              <div className="showing-count">
                Showing <strong>{domainFilteredTweets.length}</strong> of {tweetStats.total} tweets
                {domainExcludedCount > 0 && (
                  <span className="mappable-note">
                    {' '}({domainExcludedCount} outside current domain hidden)
                  </span>
                )}
                {tweetStats.mappable < domainFilteredTweets.length && (
                  <span className="mappable-note">
                    {' '}({tweetStats.mappable} with coordinates on map)
                  </span>
                )}
              </div>
            </div>

            {/* Location Filters */}
            <div className="sidebar-section">
              <h3 className="sidebar-title">Show on Map</h3>
              <div className="filter-group">
                <label className="filter-checkbox">
                  <input
                    type="checkbox"
                    checked={filters.locationClasses.exact}
                    onChange={() => handleLocationClassToggle('exact')}
                  />
                  <span className="checkbox-marker exact"></span>
                  Exact Location
                </label>
                <label className="filter-checkbox">
                  <input
                    type="checkbox"
                    checked={filters.locationClasses.approximate}
                    onChange={() => handleLocationClassToggle('approximate')}
                  />
                  <span className="checkbox-marker approximate"></span>
                  Approximate
                </label>
                <label className="filter-checkbox">
                  <input
                    type="checkbox"
                    checked={filters.locationClasses.unknown}
                    onChange={() => handleLocationClassToggle('unknown')}
                  />
                  <span className="checkbox-marker unknown"></span>
                  Unknown Location
                </label>
              </div>
            </div>

            <AnnotationPanel />

            {/* Media Filters */}
            <div className="sidebar-section">
              <h3 className="sidebar-title">Media Filters</h3>
              <div className="filter-group">
                <label className="filter-checkbox">
                  <input
                    type="checkbox"
                    checked={filters.photosOnly}
                    onChange={(e) => handleFilterChange('photosOnly', e.target.checked)}
                  />
                  Photos Only ({tweetStats.withPhotos})
                </label>
                <label className="filter-checkbox">
                  <input
                    type="checkbox"
                    checked={filters.videosOnly}
                    onChange={(e) => handleFilterChange('videosOnly', e.target.checked)}
                  />
                  Videos Only ({tweetStats.withVideos})
                </label>
              </div>
            </div>

            {/* Search & Sort */}
            <div className="sidebar-section">
              <h3 className="sidebar-title">Search & Sort</h3>
              <div className="filter-group">
                <div className="search-input-wrapper">
                  <input
                    type="text"
                    placeholder="Search tweets..."
                    value={filters.keyword}
                    onChange={(e) => handleFilterChange('keyword', e.target.value)}
                    className="filter-input filter-search"
                  />
                  {filters.keyword && (
                    <button 
                      className="search-clear"
                      onClick={() => handleFilterChange('keyword', '')}
                      title="Clear search"
                    >
                      ×
                    </button>
                  )}
                </div>
                <div className="filter-row">
                  <label>Sort by:</label>
                  <select
                    value={filters.sortBy}
                    onChange={(e) => handleFilterChange('sortBy', e.target.value as SortOption)}
                    className="filter-select"
                  >
                    <option value="likes_desc">Most Liked</option>
                    <option value="likes_asc">Least Liked</option>
                    <option value="date_desc">Newest First</option>
                    <option value="date_asc">Oldest First</option>
                    <option value="none">No Sorting</option>
                  </select>
                </div>
              </div>
            </div>

            {/* Tweet List */}
            <div className="sidebar-section tweet-list-section">
              <h3
                className="sidebar-title sidebar-title-toggle"
                onClick={() => setTweetListExpanded(!tweetListExpanded)}
              >
                Tweets ({domainFilteredTweets.length})
                <span className="toggle-arrow">{tweetListExpanded ? '▾' : '▸'}</span>
              </h3>
              {tweetListExpanded && (
                <div className="tweet-list-panel">
                  {domainFilteredTweets.length === 0 && (
                    <div className="tweet-list-empty">No tweets match current filters</div>
                  )}
                  {domainFilteredTweets.slice(0, TWEET_LIST_PAGE_SIZE).map((tweet) => {
                    const latLon = getValidLatLon(tweet);
                    const likes = tweet.public_metrics?.like_count || 0;
                    const locClass = tweet.location_class || 'unknown';
                    return (
                      <button
                        key={tweet.id}
                        className={`tweet-list-item ${!latLon ? 'tweet-list-item-nocoord' : ''}`}
                        onClick={() => {
                          if (latLon) setFlyTarget({ center: latLon, source: 'tweet', id: tweet.id });
                        }}
                        title={latLon ? 'Click to fly to tweet on map' : 'No coordinates — cannot locate on map'}
                      >
                        <div className="tweet-list-header">
                          <span className="tweet-list-author">@{tweet.author?.username || '?'}</span>
                          <span className={`tweet-list-loc loc-${locClass}`}>{locClass === 'exact' ? '📍' : locClass === 'approximate' ? '📌' : '❓'}</span>
                        </div>
                        <div className="tweet-list-text">{(tweet.text || '').slice(0, 90)}{(tweet.text || '').length > 90 ? '…' : ''}</div>
                        <div className="tweet-list-meta">
                          <span>❤️ {likes.toLocaleString()}</span>
                          {tweet.media && tweet.media.length > 0 && (
                            <span>{tweet.media.some(m => m.type === 'video') ? '🎥' : '📸'} {tweet.media.length}</span>
                          )}
                        </div>
                      </button>
                    );
                  })}
                  {domainFilteredTweets.length > TWEET_LIST_PAGE_SIZE && (
                    <div className="tweet-list-overflow">
                      Showing first {TWEET_LIST_PAGE_SIZE} of {domainFilteredTweets.length}. Use search to narrow results.
                    </div>
                  )}
                </div>
              )}
            </div>

            {/* Additional Filters */}
            <SidebarSection title="Engagement Filters" storageKey="tm.ui.engagementFiltersCollapsed">
              <div className="filter-group">
                <div className="filter-row">
                  <label htmlFor="map-min-likes">Min Likes:</label>
                  <input
                    id="map-min-likes"
                    type="number"
                    min="0"
                    value={filters.minLikes}
                    onChange={(e) => handleFilterChange('minLikes', parseInt(e.target.value) || 0)}
                    className="filter-input"
                  />
                </div>
                <label className="filter-checkbox">
                  <input
                    type="checkbox"
                    checked={filters.verifiedOnly}
                    onChange={(e) => handleFilterChange('verifiedOnly', e.target.checked)}
                  />
                  Verified Users Only
                </label>
              </div>
            </SidebarSection>

            {/* Map Actions */}
            <SidebarSection title="My view" storageKey="tm.ui.mapViewActionsCollapsed" badge={hasUnsavedChanges ? 'Unsaved changes' : null}>
              {hasUnsavedChanges && (
                <div className="unsaved-indicator">
                  <span className="unsaved-dot"></span>
                  Unsaved changes
                </div>
              )}
              <button
                className={`btn-save btn-full ${hasUnsavedChanges ? 'btn-save-pending' : ''}`}
                onClick={handleSaveMap}
                disabled={saving || !viewRestored || !!state.livePreview}
              >
                {saving ? 'Saving...' : 'Save my view'}
              </button>
              <p className="personal-view-note">{state.livePreview ? 'Following a temporary live preview. Finalized evidence can be saved as a personal view.' : 'Viewport, filters and selected evidence are personal to your analyst profile.'}</p>
              {team?.isOwner && <button className="btn-secondary btn-full" disabled={!team.hasLease || !!state.livePreview || saving} onClick={async () => {
                if (!team.state || !state.personalView) return;
                try { await workspaceAPI.publish(projectKey!, state.personalView, team.state.revision); await team.refresh(); setMessage({ type: 'success', text: 'The project default was published. Existing personal views stay pinned.' }); }
                catch (error: any) { setMessage({ type: 'error', text: error.response?.data?.error || 'Could not publish the project default.' }); }
              }}>Publish project default</button>}
              {savedMapState?.saved_at && (
                <div className="last-saved">
                  Last saved: {new Date(savedMapState.saved_at).toLocaleString()}
                </div>
              )}
            </SidebarSection>

            {/* Damage Assessment Toolkit (DAT) */}
            <DamageControls
              contextCurrent={sharedContextCurrent}
              displayedPoints={displayedDamagePoints}
              damage={damage}
              projectKey={projectKey}
              onFlyTo={(lat, lon, objectId) => setFlyTarget({ center: [lat, lon], source: 'damage', id: objectId != null ? `${damage.snapshot?.snapshot_id}:${objectId}` : undefined })}
            />

            {/* Post-event radar viewer (NEXRAD Level II loops) */}
            <RadarExtentNotice domain={domainGeoJSON} bbox={radar.loop?.bbox} loopId={radar.loop?.loop_id}
              defaultLoopId={team?.state?.published_view?.radar_loop_id} loading={radar.loading}
              onOpenDefault={radar.activateLoop} />
            <RadarControls radar={radar} projectKey={projectKey} contextCurrent={sharedContextCurrent}
              selectedSite={selectedRadarSite} onSiteChange={chooseRadarSite} showStations={showRadarStations}
              onToggleStations={() => setShowRadarStations((value) => !value)} selectingSite={radar.loading}
              stationNeedsRender={radarStationNeedsRender} domainExecuted={!!state.activeDomain?.executed_at}
              stationSelectionRequest={radarStationSelectionRequest} />
          </>
        )}
      </div>

      {/* Map Container */}
      <div className="map-container">
        {projectKey && <SharedDomainNotice projectKey={projectKey} domain={state.activeDomain} loaded={state.domainStateLoaded} revision={team?.state?.revision} onStaleChange={setContextStale} />}
        <DamageAlert
          status={damage.status}
          autoRefresh={damage.autoRefresh}
          syncing={damage.syncing}
          onUpdate={() => damage.sync()}
          canUpdate={sharedContextCurrent && (!team || (team.isOwner && team.hasLease))}
        />
      <MapContainer
          ref={trackLeafletMap}
          pmIgnore={false}
          center={savedMapState?.center || mapData.center || [39.8283, -98.5795]}
          zoom={savedMapState?.zoom ?? mapData.zoom ?? 8}
          style={{ height: '100%', width: '100%' }}
          zoomControl={false}
      >
          {/* Fly to selected tweet */}
          <MapFlyTo target={flyTarget} onDone={clearFlyTarget} />

          {/* Track map view changes */}
          <MapViewTracker />
          <MapSizeObserver />

          {/* Live cursor coordinates */}
          <CoordinateReadout />

          {/* Draw / annotate (vector) */}
          {projectKey && <DrawAnnotations projectKey={projectKey} />}

          {/* NWS warnings context overlay. Historical radar is rendered via RadarLayers. */}
          <WeatherOverlay projectKey={projectKey} eventWindow={radarEventWindow} domainVersion={domainGeoKey} canFetch={sharedContextCurrent} />

          {/* Post-event radar loop overlay (imperative; preserves map state) */}
          <RadarLayers radar={radar} />
          <RadarStations sites={radar.candidates?.candidates || []} visible={showRadarStations}
            selectedSite={selectedRadarSite || radar.candidates?.default_site || ''} displayedSite={radar.loop?.site}
            selecting={radar.loading} onSelect={chooseRadarSite} />

          {/* Restore saved view position, or fit to domain bounds on first generation */}
          {savedMapState?.center ? (
            <MapRestoreView center={savedMapState.center} zoom={savedMapState.zoom ?? mapZoom} />
          ) : (
            <MapFitDomain geojson={domainGeoJSON} />
          )}

          {/* Map Toolbar */}
          <MapToolbar
            basemap={basemap}
            onBasemapChange={setBasemap}
            showDomainLayers={showDomainLayers}
            showTweetLayers={showTweetLayers}
            onToggleDomainLayers={setShowDomainLayers}
            onToggleTweetLayers={setShowTweetLayers}
            domainOpacity={domainOpacity}
            tweetOpacity={tweetOpacity}
            onDomainOpacityChange={setDomainOpacity}
            onTweetOpacityChange={setTweetOpacity}
        />
        
        {/* Domain bounds - always rendered from project domain (authoritative source) */}
          {showDomainLayers && domainGeoJSON && (
          <GeoJSON
            key={domainGeoKey}
            data={domainGeoJSON}
            style={(feature) => {
              const color = feature?.properties?.color || '#888888';
              return {
                color,
                weight: 2,
                opacity: Math.min(1, domainOpacity + 0.5),
                fillColor: color,
                  fillOpacity: domainOpacity,
              };
            }}
          />
        )}

        {/* Tweet markers */}
          {showTweetLayers &&
            domainFilteredTweets.map((tweet, idx) => <TweetMapMarker key={tweet.id || idx} tweet={tweet}
              color={getMarkerColor(tweet.location_class)} opacity={tweetOpacity} />)}

          {/* Damage Assessment Toolkit layers (keyed by snapshot -> isolated re-render) */}
          <DamageBoxSelect
            points={displayedDamagePoints}
            onSelect={damage.setSelectedOids}
          />
          <DamageLayers projectKey={projectKey} snapshot={damage.snapshot} visibility={damage.visibility} efEnabled={damage.efEnabled} opacity={damage.opacity} timeMax={damage.timeMax} selectedOids={damage.selectedOids} changedOids={damage.changedOids} filters={damage.filters} onToggleSelect={damage.toggleSelected} />
      </MapContainer>
      </div>

      <Toast message={message} onClose={() => setMessage(null)} />
    </div>
  );
};
