/**
 * Domain Editor Component
 * Allows uploading KMZ/KML files and managing layers
 */
import React, { useEffect, useState } from 'react';
import { browserStorage } from '../../utils/browserStorage';
import { useProjectTeam } from '../../context/TeamContext';
import { protectMapTeardown } from '../../utils/mapLifecycle';
import { MapContainer, TileLayer, GeoJSON } from 'react-leaflet';
import { domainsAPI } from '../../services/api';
import { useApp, Layer, DomainState } from '../../context/AppContext';
import { LayerTree } from './LayerTree';
import { collectionWindowError } from './collectionWindow';
import { CollectionConfig } from '../../types';
import 'leaflet/dist/leaflet.css';
import './DomainEditor.css';

/**
 * Match layers by comparing actual feature content.
 * Used when saved layer keys don't match (e.g., key format changed).
 * Compares folder_path and name properties to identify matching features.
 */
const matchLayersByFeatures = (
  allLayers: Layer[],
  executedGeojson: GeoJSON.FeatureCollection | undefined
): Set<string> => {
  if (!executedGeojson?.features?.length) {
    return new Set<string>();
  }

  // Create a lookup of executed features by their identifying properties
  const executedFeatureIds = new Set<string>();
  for (const feature of executedGeojson.features) {
    const props = feature.properties || {};
    // Create a unique ID from folder_path + name (same logic used for keys)
    const sourceFile = props.source_file || '';
    const folderPath = props.folder_path || 'Layers';
    const featureName = props.name || '';
    const geomType = feature.geometry?.type || 'unknown';
    const featureId = `${sourceFile}_${folderPath}_${featureName}_${geomType}`;
    executedFeatureIds.add(featureId);
  }

  // Find layers whose features match the executed features
  const matchedKeys = new Set<string>();
  for (const layer of allLayers) {
    const layerFeatures = layer.geojson.features || [];
    for (const feature of layerFeatures) {
      const props = feature.properties || {};
      const sourceFile = props.source_file || '';
      const folderPath = props.folder_path || 'Layers';
      const featureName = props.name || '';
      const geomType = feature.geometry?.type || 'unknown';
      const featureId = `${sourceFile}_${folderPath}_${featureName}_${geomType}`;
      
      if (executedFeatureIds.has(featureId)) {
        matchedKeys.add(layer.key);
        break; // This layer matches, move to next layer
      }
    }
  }

  return matchedKeys;
};

export const DomainEditor: React.FC = () => {
  const { state, dispatch } = useApp();
  const team = useProjectTeam();
  const sharedEditAllowed = !team || (team.isOwner && team.hasLease);
  const [loading, setLoading] = useState(false);
  const [message, setMessage] = useState<{ type: 'success' | 'error'; text: string } | null>(null);
  const [mode, setMode] = useState<'realtime' | 'archive'>('realtime');
  const [startTime, setStartTime] = useState<string>('');
  const [endTime, setEndTime] = useState<string>('');
  const [archiveWindowDays, setArchiveWindowDays] = useState<number>(30);
  const [showExecuteConfirm, setShowExecuteConfirm] = useState(false);

  const domainState = state.domainState || {
    layers: [],
    selectedLayers: new Set<string>(),
    visibleLayers: new Set<string>(),
    collectionConfig: null,
    loadedFilename: null,
    executedAt: null,
  };

  const { layers, selectedLayers, visibleLayers } = domainState;
  
  // Check if domain has been executed (locked)
  const isAlreadyExecuted = state.domainStateLoaded
    ? !!state.activeDomain?.executed_at
    : !!domainState.executedAt;
  
  // Check if a domain file has been uploaded
  const hasDomainFile = layers.length > 0;

  // Load domain state when component mounts or project changes
  useEffect(() => {
    if (state.currentProject?.key) {
      // First try to load from localStorage (fast, for refresh)
      const savedState = browserStorage.getItem(`domainState_${state.currentProject.key}`);
      if (savedState) {
        try {
          const parsed = JSON.parse(savedState);
          if (parsed.layers && parsed.layers.length > 0) {
            // Restore from localStorage immediately
            const restoredState: DomainState = {
              layers: parsed.layers || [],
              selectedLayers: new Set(parsed.selectedLayers || []),
              visibleLayers: new Set(parsed.visibleLayers || []),
              collectionConfig: parsed.collectionConfig || null,
              loadedFilename: parsed.loadedFilename || null,
              executedAt: parsed.executedAt || null,
            };
            dispatch({ type: 'SET_DOMAIN_STATE', payload: restoredState });
          }
        } catch (e) {
          console.error('Failed to restore from localStorage', e);
        }
      }
      // Then load from backend (may have more recent data)
      loadDomainFromBackend();
    } else {
      // Clear domain state when no project is selected
      dispatch({ type: 'SET_DOMAIN_STATE', payload: {
        layers: [],
        selectedLayers: new Set(),
        visibleLayers: new Set(),
        collectionConfig: null,
        loadedFilename: null,
        executedAt: null,
      }});
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [state.currentProject?.key]);

  // Load collection config from domain state
  useEffect(() => {
    if (domainState.collectionConfig) {
      setMode(domainState.collectionConfig.mode || 'realtime');
      setStartTime(domainState.collectionConfig.start_time || '');
      setEndTime(domainState.collectionConfig.end_time || '');
      setArchiveWindowDays(domainState.collectionConfig.archive_window_days || 30);
    }
  }, [domainState.collectionConfig]);

  /**
   * Get display name for a layer showing probability % or risk level
   * Now returns specific probability/risk instead of just hazard type
   * (The LayerTree component handles grouping by hazard type)
   */
  const getSimplifiedLayerName = (folderPath: string, props: any): string => {
    // Priority 1: Hazard probability (2%, 5%, 10%, 15%, 30%, etc.)
    if (props.hazard_probability) {
      return props.hazard_probability;
    }
    
    // Priority 2: Categorical risk level (General Thunder, Marginal, Slight, etc.)
    if (props.categorical_risk) {
      return props.categorical_risk;
    }
    
    // Priority 3: Significant hazard indicator
    if (props.is_significant) {
      return 'Significant Severe';
    }
    
    // Priority 4: Try to extract percentage from name or description
    const nameOrDesc = props.name || props.description || '';
    const percentMatch = nameOrDesc.match(/(\d+)\s*%/);
    if (percentMatch) {
      return `${percentMatch[1]}%`;
    }
    
    // Priority 5: Check folder name for risk/probability hints
    const folderName = folderPath.split('/').pop() || folderPath;
    const folderLower = folderName.toLowerCase();
    
    // Check for categorical risk terms
    if (folderLower.includes('general thunder')) return 'General Thunder';
    if (folderLower.includes('marginal')) return 'Marginal';
    if (folderLower.includes('slight')) return 'Slight';
    if (folderLower.includes('enhanced')) return 'Enhanced';
    if (folderLower.includes('moderate')) return 'Moderate';
    if (folderLower.includes('high')) return 'High';
    
    // Priority 6: Fallback to layer name or folder name
    return props.layer_name || props.name || folderName;
  };

  const loadDomainFromBackend = async () => {
    if (!state.currentProject?.key) return;
    
    try {
      const response = await domainsAPI.get(state.currentProject.key);
      if (response.data.success && response.data.domain) {
        const domain = response.data.domain;
        dispatch({ type: 'SET_DOMAIN', payload: domain });
        // Only update if we have domain data and it's different from what we have
        // This prevents clearing state on refresh if backend doesn't have data yet
        if (domain.geojson?.features && domain.geojson.features.length > 0) {

          // Always load ALL layers from the full GeoJSON (not just selected)
          // Use full_geojson if available, otherwise fall back to geojson
          const fullGeojson = domain.full_geojson || domain.geojson;
          
          // Create ONE layer per feature (placemark) so each can be toggled individually
          // Use a Map to track unique keys and avoid duplicates
          const keyCounter = new Map<string, number>();
          
          const newLayers: Layer[] = (fullGeojson.features || []).map((feature: GeoJSON.Feature) => {
            const props = feature.properties || {};
            const folderPath = props.folder_path || 'Layers';
            
            // Get the display name for this feature
            const layerName = getSimplifiedLayerName(folderPath, props);
            
            // Create stable unique key NOT dependent on array index
            // Use folder_path + name + geometry hash for stability across reloads
            const sourceFile = String(
              props.source_file || domain.loaded_filename || domainState.loadedFilename || 'source'
            );
            const featureName = props.name || '';
            const geomType = feature.geometry?.type || 'unknown';
            const baseKey = `layer_${sourceFile.replace(/[/\s]+/g, '_')}_${folderPath.replace(/[/\s]+/g, '_')}_${featureName.replace(/\s+/g, '_')}_${geomType}`;
            
            // Handle duplicate keys by adding a counter
            const count = keyCounter.get(baseKey) || 0;
            keyCounter.set(baseKey, count + 1);
            const deterministicKey = count > 0 ? `${baseKey}_${count}` : baseKey;
            
            return {
              key: deterministicKey,
              name: layerName,
              geojson: {
                type: 'FeatureCollection' as const,
                features: [feature], // Single feature per layer
              },
              visible: true,
              filename: domain.loaded_filename || domainState.loadedFilename || undefined,
            };
          });
          
          // All layers are always in the layers array
          const allKeys = new Set(newLayers.map(l => l.key));
          const isExecuted = !!domain.executed_at;
          
          // Determine which layers should be visible (checked)
          let finalVisibleLayers: Set<string>;
          
          if (domain.selected_layer_keys && domain.selected_layer_keys.length > 0) {
            // We have saved layer keys - try to match them
            const savedKeys = new Set<string>(domain.selected_layer_keys);
            const matchingKeys = new Set<string>(
              newLayers.filter(l => savedKeys.has(l.key)).map(l => l.key)
            );
            
            if (matchingKeys.size > 0) {
              // Some saved keys match - use them
              finalVisibleLayers = matchingKeys;
            } else {
              // No saved keys match (key format changed)
              // Fall back to matching by FEATURE CONTENT from domain.geojson (the executed subset)
              finalVisibleLayers = matchLayersByFeatures(newLayers, domain.geojson);
            }
          } else if (isExecuted && domain.geojson?.features?.length > 0) {
            // No saved keys but domain was executed - match by features in executed geojson
            finalVisibleLayers = matchLayersByFeatures(newLayers, domain.geojson);
          } else {
            // Not executed, no saved selection - default to all visible
            finalVisibleLayers = allKeys;
          }
          
          // Single consolidated dispatch to set all domain state at once
          dispatch({
            type: 'SET_DOMAIN_STATE',
            payload: {
              layers: newLayers,
              selectedLayers: allKeys,
              visibleLayers: finalVisibleLayers,
              collectionConfig: domain.collection_config || null,
              loadedFilename: domain.loaded_filename || null,
              executedAt: domain.executed_at || null,
            },
          });
        }
      } else if (!response.data.success) {
        console.warn('[DomainEditor] loadDomainFromBackend: backend returned success=false', response.data);
      }
    } catch (error: any) {
      console.warn('[DomainEditor] Failed to load domain from backend:', error);
      // Don't clear state on error - keep what we have from localStorage
    }
  };

  const handleFileUpload = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;

    setLoading(true);
    setMessage(null);
    try {
      const projectKey = state.currentProject?.key;
      const response = await domainsAPI.upload(file, projectKey);
      
      if (response.data.success) {
        const geojson = response.data.geojson;
        const features = geojson.features || [];
        
        // Create ONE layer per feature (placemark) so each can be toggled individually
        // This matches Google Earth behavior where each risk level/probability is separate
        // Use a Map to track unique keys and avoid duplicates
        const keyCounter = new Map<string, number>();
        
        const newLayers: Layer[] = features.map((feature: GeoJSON.Feature) => {
          const props = feature.properties || {};
          const folderPath = props.folder_path || 'Layers';
          
          // Get the display name for this feature
          const layerName = getSimplifiedLayerName(folderPath, props);
          
          // Create stable unique key NOT dependent on array index
          // Use folder_path + name + geometry type for stability across reloads
          const sourceFile = String(props.source_file || file.name || 'source');
          const featureName = props.name || '';
          const geomType = feature.geometry?.type || 'unknown';
          const baseKey = `layer_${sourceFile.replace(/[/\s]+/g, '_')}_${folderPath.replace(/[/\s]+/g, '_')}_${featureName.replace(/\s+/g, '_')}_${geomType}`;
          
          // Handle duplicate keys by adding a counter
          const count = keyCounter.get(baseKey) || 0;
          keyCounter.set(baseKey, count + 1);
          const deterministicKey = count > 0 ? `${baseKey}_${count}` : baseKey;
          
          return {
            key: deterministicKey,
            name: layerName,
            geojson: {
              type: 'FeatureCollection' as const,
              features: [feature], // Single feature per layer
            },
            visible: true, // Start checked - user can see what they uploaded
            filename: file.name,
          };
        });
        
        const newLayerKeys = newLayers.map(l => l.key);
        const updatedLayers = [...layers, ...newLayers];
        const updatedSelected = new Set([...Array.from(selectedLayers), ...newLayerKeys]);
        // Add new layers to visible set - so user can see what they uploaded
        const updatedVisible = new Set([...Array.from(visibleLayers), ...newLayerKeys]);
        
        dispatch({ type: 'UPDATE_DOMAIN_LAYERS', payload: updatedLayers });
        dispatch({ type: 'UPDATE_SELECTED_LAYERS', payload: updatedSelected });
        dispatch({ type: 'UPDATE_VISIBLE_LAYERS', payload: updatedVisible });
        
        // Update loaded filename
        dispatch({
          type: 'SET_DOMAIN_STATE',
          payload: {
            ...domainState,
            layers: updatedLayers,
            selectedLayers: updatedSelected,
            visibleLayers: updatedVisible,
            loadedFilename: file.name,
            collectionConfig: domainState.collectionConfig || null,
            executedAt: domainState.executedAt || null,
          },
        });
        
        setMessage({ type: 'success', text: `File "${file.name}" uploaded successfully - ${newLayers.length} layers created` });
      }
    } catch (error: any) {
      setMessage({ type: 'error', text: `Failed to upload file: ${error.response?.data?.error || error.message}` });
    } finally {
      setLoading(false);
      if (event.target) {
        event.target.value = '';
      }
    }
  };

  const configuredWindow = (): CollectionConfig => ({
    mode,
    start_time: startTime || undefined,
    end_time: endTime || undefined,
    archive_window_days: archiveWindowDays,
  });

  const validateWindow = () => {
    const error = collectionWindowError(configuredWindow());
    if (error) setMessage({ type: 'error', text: error });
    return !error;
  };

  const saveDraft = async (collectionConfig: CollectionConfig) => {
    const projectKey = state.currentProject?.key;
    if (!projectKey) throw new Error('Select a project first.');
    const selected = layers.filter((layer) => visibleLayers.has(layer.key));
    if (!selected.length) throw new Error('Please select at least one layer before saving.');
    const response = await domainsAPI.set(projectKey, {
      geojson: { type: 'FeatureCollection', features: selected.flatMap((layer) => layer.geojson.features) },
      full_geojson: { type: 'FeatureCollection', features: layers.flatMap((layer) => layer.geojson.features) },
      selected_layer_keys: selected.map((layer) => layer.key),
      collection_config: collectionConfig,
      loaded_filename: domainState.loadedFilename || undefined,
    });
    if (!response.data.success || !response.data.domain) throw new Error('Domain could not be saved.');
    dispatch({ type: 'SET_DOMAIN', payload: response.data.domain });
    dispatch({ type: 'UPDATE_COLLECTION_CONFIG', payload: collectionConfig });
    dispatch({ type: 'SET_EXECUTED_AT', payload: response.data.domain.executed_at || null });
    dispatch({ type: 'SET_MAP', payload: null });
    return response.data.domain;
  };

  const handleSaveLayers = async () => {
    if (!sharedEditAllowed) { setMessage({ type: 'error', text: 'The project owner must acquire shared editing before changing its domain or window.' }); return; }
    if (loading || !validateWindow()) return;
    setMessage(null);
    setLoading(true);
    try {
      const domain = await saveDraft(configuredWindow());
      setMessage({ type: 'success', text: `Saved ${domain.geojson.features.length} features` });
    } catch (error: any) {
      setMessage({ type: 'error', text: `Failed to save layers: ${error.response?.data?.error || error.message}` });
    } finally {
      setLoading(false);
    }
  };

  // Show confirmation dialog before execute
  const handleExecuteClick = () => {
    if (!sharedEditAllowed) { setMessage({ type: 'error', text: 'The project owner must acquire shared editing before changing its domain or window.' }); return; }
    if (loading || !validateWindow()) return;

    // Use visibleLayers (checked layers) instead of selectedLayers
    const selected = layers.filter((layer) => visibleLayers.has(layer.key));
    
    // Validate at least one layer is selected
    if (selected.length === 0) {
      setMessage({ type: 'error', text: 'Please select at least one layer before executing.' });
      return;
    }
    
    // Show confirmation dialog
    setShowExecuteConfirm(true);
  };

  const handleExecuteDomain = async () => {
    setShowExecuteConfirm(false);
    
    if (!sharedEditAllowed) { setMessage({ type: 'error', text: 'The project owner must acquire shared editing before changing its domain or window.' }); return; }
    if (loading || !validateWindow()) return;
    setMessage(null);
    setLoading(true);
    try {
      const projectKey = state.currentProject?.key;
      const collectionConfig = configuredWindow();
      // Persist the complete draft first; only the explicit execute endpoint
      // may establish the authoritative execution timestamp.
      const draft = await saveDraft(collectionConfig);
      const response = await domainsAPI.export({
        geojson: draft.geojson,
        collection_config: collectionConfig,
        project_key: projectKey,
      });
      if (!response.data.success || !response.data.domain?.executed_at) {
        throw new Error('Domain was saved but could not be executed. Please try again.');
      }
      dispatch({ type: 'SET_DOMAIN', payload: response.data.domain });
      dispatch({ type: 'UPDATE_COLLECTION_CONFIG', payload: response.data.domain.collection_config || collectionConfig });
      dispatch({ type: 'SET_EXECUTED_AT', payload: response.data.domain.executed_at });
      dispatch({ type: 'SET_MAP', payload: null });
      setMessage({ type: 'success', text: response.data.message || 'Domain executed successfully. Domain is now locked.' });
    } catch (error: any) {
      setMessage({ type: 'error', text: `Failed to execute: ${error.response?.data?.error || error.message}` });
    } finally {
      setLoading(false);
    }
  };

  const handleToggleVisibility = (layerKey: string) => {
    const newSet = new Set(Array.from(visibleLayers));
    if (newSet.has(layerKey)) {
      newSet.delete(layerKey);
    } else {
      newSet.add(layerKey);
    }
    dispatch({ type: 'UPDATE_VISIBLE_LAYERS', payload: newSet });
  };

  const handleDelete = (layerKey: string) => {
    // This is called internally without confirm - parent functions should handle confirmation
    const updatedLayers = layers.filter((layer) => layer.key !== layerKey);
    dispatch({ type: 'UPDATE_DOMAIN_LAYERS', payload: updatedLayers });
    
    const newSelected = new Set(selectedLayers);
    newSelected.delete(layerKey);
    dispatch({ type: 'UPDATE_SELECTED_LAYERS', payload: newSelected });
    
    const newVisible = new Set(visibleLayers);
    newVisible.delete(layerKey);
    dispatch({ type: 'UPDATE_VISIBLE_LAYERS', payload: newVisible });
  };

  // Delete all layers from a specific file at once
  const handleDeleteFile = (filename: string) => {
    if (window.confirm(`Are you sure you want to delete all layers from "${filename}"?`)) {
      const layersToKeep = layers.filter((layer) => layer.filename !== filename);
      const layersToDelete = layers.filter((layer) => layer.filename === filename);
      const keysToDelete = new Set(layersToDelete.map(l => l.key));
      
      dispatch({ type: 'UPDATE_DOMAIN_LAYERS', payload: layersToKeep });
      
      const newSelected = new Set(Array.from(selectedLayers).filter(key => !keysToDelete.has(key)));
      dispatch({ type: 'UPDATE_SELECTED_LAYERS', payload: newSelected });
      
      const newVisible = new Set(Array.from(visibleLayers).filter(key => !keysToDelete.has(key)));
      dispatch({ type: 'UPDATE_VISIBLE_LAYERS', payload: newVisible });
      
      setMessage({ type: 'success', text: `Deleted ${layersToDelete.length} layers from "${filename}"` });
    }
  };

  const handleSaveCollectionConfig = async () => {
    if (!sharedEditAllowed) { setMessage({ type: 'error', text: 'The project owner must acquire shared editing before changing its domain or window.' }); return; }
    if (loading || !validateWindow()) return;
    const collectionConfig = configuredWindow();
    setLoading(true);
    setMessage(null);
    try {
      // Window changes must survive a reload and another browser. Keep the
      // authoritative geometry and execution state when only config changes.
      if (state.activeDomain && state.currentProject?.key) {
        const response = await domainsAPI.set(state.currentProject.key, {
          ...state.activeDomain,
          collection_config: collectionConfig,
        });
        if (!response.data.success || !response.data.domain) throw new Error('Configuration could not be saved.');
        dispatch({ type: 'SET_DOMAIN', payload: response.data.domain });
      }
      dispatch({ type: 'UPDATE_COLLECTION_CONFIG', payload: collectionConfig });
      setMessage({ type: 'success', text: state.activeDomain
        ? 'Collection configuration saved'
        : 'Configuration ready. Save or execute your domain to keep it with the project.' });
    } catch (error: any) {
      setMessage({ type: 'error', text: `Failed to save configuration: ${error.response?.data?.error || error.message}` });
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="domain-editor">
      <div className="editor-sidebar">
        <h2>Domain Editor</h2>
        
        {/* Scrollable content area */}
        <div className="sidebar-scroll-area">
          {/* Collection Configuration */}
          <fieldset className="collection-config-section" disabled={!sharedEditAllowed || loading} style={{ border: 0, margin: 0, padding: 0 }}>
            <h3>Collection Configuration</h3>
            
            {!startTime && (
              <div className="config-warning" style={{ 
                padding: '0.5rem', 
                marginBottom: '0.75rem', 
                backgroundColor: '#fef3c7', 
                border: '1px solid #f59e0b', 
                borderRadius: '4px',
                color: '#92400e',
                fontSize: '0.75rem'
              }}>
                ⚠️ Start time required
              </div>
            )}
            
            <div className="config-field">
              <label>Mode:</label>
              <select value={mode} onChange={(e) => setMode(e.target.value as 'realtime' | 'archive')}>
                <option value="realtime">Real-time</option>
                <option value="archive">Archive</option>
              </select>
            </div>
            
            <div className="config-field">
              <label>Start Time:</label>
              <input
                type="datetime-local"
                value={startTime ? (() => {
                  try {
                    const date = new Date(startTime);
                    if (isNaN(date.getTime())) return '';
                    const year = date.getFullYear();
                    const month = String(date.getMonth() + 1).padStart(2, '0');
                    const day = String(date.getDate()).padStart(2, '0');
                    const hours = String(date.getHours()).padStart(2, '0');
                    const minutes = String(date.getMinutes()).padStart(2, '0');
                    return `${year}-${month}-${day}T${hours}:${minutes}`;
                  } catch {
                    return '';
                  }
                })() : ''}
                onChange={(e) => {
                  const value = e.target.value;
                  if (value) {
                    const localDate = new Date(value);
                    setStartTime(localDate.toISOString());
                  } else {
                    setStartTime('');
                  }
                }}
              />
            </div>
            
            <div className="config-field">
              <label>End Time (optional):</label>
              <input
                type="datetime-local"
                value={endTime ? (() => {
                  try {
                    const date = new Date(endTime);
                    if (isNaN(date.getTime())) return '';
                    const year = date.getFullYear();
                    const month = String(date.getMonth() + 1).padStart(2, '0');
                    const day = String(date.getDate()).padStart(2, '0');
                    const hours = String(date.getHours()).padStart(2, '0');
                    const minutes = String(date.getMinutes()).padStart(2, '0');
                    return `${year}-${month}-${day}T${hours}:${minutes}`;
                  } catch {
                    return '';
                  }
                })() : ''}
                onChange={(e) => {
                  const value = e.target.value;
                  if (value) {
                    const localDate = new Date(value);
                    setEndTime(localDate.toISOString());
                  } else {
                    setEndTime('');
                  }
                }}
              />
            </div>
            
            {mode === 'archive' && (
              <div className="config-field">
                <label>Archive Window (days):</label>
                <input
                  type="number"
                  min="1"
                  max="30"
                  value={archiveWindowDays}
                  onChange={(e) => setArchiveWindowDays(parseInt(e.target.value) || 30)}
                />
              </div>
            )}
            
            <button className="btn-secondary" onClick={handleSaveCollectionConfig} disabled={loading || !sharedEditAllowed}>
              Save Config
            </button>
          </fieldset>
          
          <div className="upload-section">
            {hasDomainFile ? (
              <div className="domain-file-notice">
                <div className="notice-icon">📁</div>
                <div className="notice-content">
                  <strong>Domain file loaded:</strong> {domainState.loadedFilename || 'Domain file'}
                  <p className="notice-hint">To use a different domain, create a new project.</p>
                </div>
              </div>
            ) : (
              <label className="file-upload-label">
                <input
                  type="file"
                  accept=".kmz,.kml,.geojson,.json,.zip"
                  onChange={handleFileUpload}
                  disabled={loading || !sharedEditAllowed}
                />
                {loading ? (
                  <>
                    <span className="loading-spinner" style={{ display: 'inline-block', width: '16px', height: '16px', border: '2px solid #e5e7eb', borderTopColor: '#3b82f6', borderRadius: '50%', animation: 'spin 0.8s linear infinite', marginRight: '0.5rem' }}></span>
                    Uploading...
                  </>
                ) : (
                  'Upload Domain File'
                )}
              </label>
            )}
          </div>

          <div className="layer-list">
            <h3>Layers {isAlreadyExecuted && <span className="locked-badge">🔒 Locked</span>}</h3>
            <LayerTree
              layers={layers}
              visibleLayers={visibleLayers}
              onToggleVisibility={handleToggleVisibility}
              onDelete={handleDelete}
              onDeleteFile={handleDeleteFile}
              disabled={isAlreadyExecuted || !sharedEditAllowed}
            />
          </div>

          {message && (
            <div className={`message message-${message.type}`}>
              {message.text}
              <button className="message-close" onClick={() => setMessage(null)}>×</button>
            </div>
          )}
        </div>

        {/* Fixed buttons at bottom */}
        <div className="editor-actions">
          {isAlreadyExecuted ? (
            <div className="domain-executed-notice">
              <div className="executed-badge">✓ Domain Executed</div>
              <p className="executed-date">
                Executed on: {domainState.executedAt ? new Date(domainState.executedAt).toLocaleString() : 'Unknown'}
              </p>
              <p className="executed-hint">
                Domain is locked. To modify domain selection, create a new project.
              </p>
            </div>
          ) : (
            <>
              <button className="btn-primary" onClick={handleSaveLayers} disabled={!hasDomainFile || loading || !sharedEditAllowed}>
                Save Layers
              </button>
              <button className="btn-primary btn-execute" onClick={handleExecuteClick} disabled={!hasDomainFile || loading || !sharedEditAllowed}>
                Execute Domain
              </button>
            </>
          )}
        </div>
      </div>
      
      {/* Execute Confirmation Modal */}
      {showExecuteConfirm && (
        <div className="modal-overlay" onClick={() => setShowExecuteConfirm(false)}>
          <div className="modal-content execute-confirm-modal" onClick={(e) => e.stopPropagation()}>
            <h3>Execute Domain?</h3>
            <div className="modal-body">
              <p className="modal-warning">
                ⚠️ This will lock your domain selection for this project. 
                You cannot change it later.
              </p>
              <div className="modal-details">
                <div className="detail-row">
                  <span className="detail-label">Selected Layers:</span>
                  <span className="detail-value">{Array.from(visibleLayers).length} of {layers.length}</span>
                </div>
                <div className="detail-row">
                  <span className="detail-label">Time Window:</span>
                  <span className="detail-value">
                    {startTime ? new Date(startTime).toLocaleString() : 'Not set'}
                    {endTime ? ` - ${new Date(endTime).toLocaleString()}` : ' - Now'}
                  </span>
                </div>
                <div className="detail-row">
                  <span className="detail-label">Mode:</span>
                  <span className="detail-value">{mode === 'realtime' ? 'Real-time' : 'Archive'}</span>
                </div>
              </div>
            </div>
            <div className="modal-actions">
              <button className="btn-secondary" onClick={() => setShowExecuteConfirm(false)}>
                Cancel
              </button>
              <button className="btn-primary btn-execute" onClick={handleExecuteDomain}>
                Execute Domain
              </button>
            </div>
          </div>
        </div>
      )}

      <div className="editor-map">
        <MapContainer
          ref={protectMapTeardown}
          center={[39.5, -98.35]}
          zoom={4}
          style={{ height: '100%', width: '100%' }}
        >
          <TileLayer
            url="https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
            attribution="&copy; Esri"
          />
          <TileLayer
            url="https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}"
            attribution=""
          />
          {layers.map((layer) =>
            visibleLayers.has(layer.key) ? (
              <GeoJSON
                key={layer.key}
                data={layer.geojson}
                style={(feature) => {
                  const color = feature?.properties?.color || '#3388ff';
                  return {
                    color: color,
                    fillColor: color,
                    fillOpacity: 0.4,
                    weight: 2,
                  };
                }}
              />
            ) : null
          )}
        </MapContainer>
      </div>
    </div>
  );
};
