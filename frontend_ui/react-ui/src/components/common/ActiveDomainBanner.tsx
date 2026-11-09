/**
 * Active Domain Banner Component
 * Shows domain configuration status across all project tabs
 */
import React from 'react';
import { useApp } from '../../context/AppContext';
import './ActiveDomainBanner.css';

export const ActiveDomainBanner: React.FC = () => {
  const { state } = useApp();
  const domainState = state.domainState;
  const activeDomain = state.activeDomain;
  // On a fresh browser/device there may be no local layer cache. The executed
  // backend domain is the source of truth and must still drive this banner.
  const canonical = activeDomain != null;
  const collectionConfig = canonical ? activeDomain.collection_config : domainState?.collectionConfig;
  const executedAt = canonical ? activeDomain.executed_at : domainState?.executedAt;
  const visibleLayers = domainState?.visibleLayers || new Set<string>();
  const layers = domainState?.layers || [];

  // Get the names of visible layers for display
  const cachedLayerNames = layers
    .filter((layer) => visibleLayers.has(layer.key))
    .map((layer) => layer.name);
  const persistedFeatures = activeDomain?.geojson?.features || [];
  const persistedLayerNames = persistedFeatures
    .map((feature) => String(feature.properties?.name || feature.properties?.layer_name || '').trim())
    .filter(Boolean);
  const visibleLayerNames = canonical ? persistedLayerNames : cachedLayerNames;
  const visibleLayerCount = canonical ? persistedFeatures.length : cachedLayerNames.length;

  const hasConfig = collectionConfig && collectionConfig.start_time;
  const isExecuted = !!executedAt;

  // Format date for display
  const formatDate = (isoString: string | undefined) => {
    if (!isoString) return 'Not set';
    try {
      const date = new Date(isoString);
      return date.toLocaleString('en-US', {
        month: 'short',
        day: 'numeric',
        year: 'numeric',
        hour: 'numeric',
        minute: '2-digit',
        hour12: true,
      });
    } catch {
      return isoString;
    }
  };

  // Truncate layer names list if too long
  const getLayerSummary = () => {
    if (visibleLayerNames.length === 0) return visibleLayerCount ? `${visibleLayerCount} domain feature${visibleLayerCount === 1 ? '' : 's'}` : 'No layers selected';
    if (visibleLayerNames.length <= 3) return visibleLayerNames.join(', ');
    return `${visibleLayerNames.slice(0, 3).join(', ')} +${visibleLayerNames.length - 3} more`;
  };

  return (
    <div className={`active-domain-banner ${isExecuted ? 'executed' : hasConfig ? 'configured' : 'empty'}`}>
      {!hasConfig && !isExecuted ? (
        <div className="banner-empty">
          <span className="banner-icon">📍</span>
          <span className="banner-text">No domain configured - Upload a KMZ/KML file and execute domain to begin</span>
        </div>
      ) : (
        <div className="banner-content">
          <div className="banner-status">
            {!isExecuted && <span className="banner-icon">⏳</span>}
            <span className="banner-label">{isExecuted ? 'Domain Active' : 'Domain Configured'}</span>
          </div>
          
          <div className="banner-details">
            <div className="banner-detail">
              <span className="detail-label">Mode:</span>
              <span className="detail-value">{collectionConfig?.mode || 'realtime'}</span>
            </div>
            
            <div className="banner-detail">
              <span className="detail-label">Start:</span>
              <span className="detail-value">{formatDate(collectionConfig?.start_time)}</span>
            </div>
            
            {collectionConfig?.end_time && (
              <div className="banner-detail">
                <span className="detail-label">End:</span>
                <span className="detail-value">{formatDate(collectionConfig.end_time)}</span>
              </div>
            )}
            
            <div className="banner-detail">
              <span className="detail-label">Layers:</span>
              <span className="detail-value" title={visibleLayerNames.join(', ')}>
                {visibleLayerCount > 0 ? `${visibleLayerCount} selected` : 'None'}
              </span>
            </div>
            
            {isExecuted && (
              <div className="banner-detail executed-at">
                <span className="detail-label">Executed:</span>
                <span className="detail-value">{formatDate(executedAt)}</span>
              </div>
            )}
          </div>
          
          {visibleLayerNames.length > 0 && (
            <div className="banner-layers">
              <span className="layers-summary" title={visibleLayerNames.join(', ')}>
                {getLayerSummary()}
              </span>
            </div>
          )}
        </div>
      )}
    </div>
  );
};
