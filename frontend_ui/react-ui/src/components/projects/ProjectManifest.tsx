/**
 * Project Manifest Component
 * Displays project details, domain files, and provides export options
 */
import React, { useState, useEffect, useMemo, useCallback } from 'react';
import { useProjectTeam } from '../../context/TeamContext';
import { useApp } from '../../context/AppContext';
import { projectsAPI, exportAPI, mapsAPI, domainsAPI, MapState } from '../../services/api';
import { ProjectLogSummary, TweetCollectionEntry } from '../../types';
import { Toast } from '../common/Toast';
import './ProjectManifest.css';

interface DomainFile {
  name: string;
  size: number;
  size_formatted: string;
  modified_at: string;
  extension: string;
}

export const ProjectManifest: React.FC = () => {
  const { state, dispatch } = useApp();
  const team = useProjectTeam();
  const sharedEditAllowed = !team || (team.isOwner && team.hasLease);
  const [isEditing, setIsEditing] = useState(false);
  const [editName, setEditName] = useState('');
  const [editDescription, setEditDescription] = useState('');
  const [exporting, setExporting] = useState<string | null>(null);
  // Per-collection publish-in-progress tracker. Keyed by collection_id so
  // multiple buttons could in theory be clicked back-to-back without
  // collapsing to one global "publishing" state.
  const [publishingCollectionId, setPublishingCollectionId] = useState<string | null>(null);
  const [message, setMessage] = useState<{ type: 'success' | 'error'; text: string } | null>(null);
  const [projectData, setProjectData] = useState<any>(null);
  const [savedMapState, setSavedMapState] = useState<MapState | null>(null);
  const [logSummary, setLogSummary] = useState<ProjectLogSummary | null>(null);
  const [loadingLogSummary, setLoadingLogSummary] = useState(false);
  const [logsErrorsOnly, setLogsErrorsOnly] = useState(false);
  const [includeDatPhotos, setIncludeDatPhotos] = useState(false);

  const project = state.currentProject;
  const domainState = state.domainState;
  const tweets = useMemo(() => state.tweets ?? [], [state.tweets]);

  // Calculate tweet statistics
  const tweetStats = useMemo(() => {
    const stats = {
      total: tweets.length,
      exact: 0,
      approximate: 0,
      unknown: 0,
      withMedia: 0,
    };
    
    tweets.forEach((tweet: any) => {
      const locClass = tweet.location_class || 'unknown';
      if (locClass === 'exact') stats.exact++;
      else if (locClass === 'approximate') stats.approximate++;
      else stats.unknown++;
      
      if (tweet.media && tweet.media.length > 0) stats.withMedia++;
    });
    
    return stats;
  }, [tweets]);

  const loadProjectData = useCallback(async () => {
    if (!project?.key) return;
    try {
      const response = await projectsAPI.get(project.key);
      if (response.data.success) {
        setProjectData(response.data.project);
      } else {
        console.warn('[ProjectManifest] loadProjectData: backend returned success=false', response.data);
      }
    } catch (error) {
      console.warn('[ProjectManifest] Failed to load project data:', error);
    }
  }, [project?.key]);

  const loadMapState = useCallback(async () => {
    if (!project?.key) return;
    try {
      const response = await mapsAPI.getState(project.key);
      if (response.data.success && response.data.state) {
        setSavedMapState(response.data.state);
      } else if (!response.data.success) {
        console.warn('[ProjectManifest] loadMapState: backend returned success=false', response.data);
      }
    } catch (error) {
      console.warn('[ProjectManifest] Failed to load map state:', error);
    }
  }, [project?.key]);

  const loadLogSummary = useCallback(async () => {
    if (!project?.key) return;
    setLoadingLogSummary(true);
    try {
      const response = await exportAPI.getProjectLogSummary(project.key);
      if (response.data.success) {
        setLogSummary(response.data.summary);
      } else {
        console.warn('[ProjectManifest] loadLogSummary: backend returned success=false', response.data);
      }
    } catch (error) {
      console.warn('[ProjectManifest] Failed to load project log summary:', error);
    } finally {
      setLoadingLogSummary(false);
    }
  }, [project?.key]);

  useEffect(() => {
    if (project) {
      setEditName(project.name);
      setEditDescription(project.description || '');
      loadProjectData();
      loadMapState();
      loadLogSummary();
    }
  }, [project, loadProjectData, loadMapState, loadLogSummary]);

  // Re-fetch project data when activeDomain changes (e.g. after reconciliation)
  useEffect(() => {
    if (project && state.activeDomain) {
      loadProjectData();
    }
  }, [state.activeDomain, project, loadProjectData]);

  const handleBundleExport = async () => {
    if (!project) return;
    
    // Check if map state has been saved
    if (!savedMapState?.saved_at) {
      const proceed = window.confirm(
        'Map state has not been saved yet. The export bundle will include the last auto-saved map settings.\n\n' +
        'To include your current map filters and view, go to Deployment Map and click "Save Map" first.\n\n' +
        'Do you want to continue with the export anyway?'
      );
      if (!proceed) return;
    }
    
    setExporting('bundle');
    setMessage(null);
    
    try {
      await exportAPI.downloadProjectBundle(project.key, {
        include_dat_attachment_binaries: includeDatPhotos,
      });
      setMessage({ type: 'success', text: 'Project bundle exported successfully' });
    } catch (error: any) {
      setMessage({ type: 'error', text: `Bundle export failed: ${error.response?.data?.error || error.message}` });
    } finally {
      setExporting(null);
    }
  };

  const handleLogsExport = async (format: 'zip' | 'jsonl') => {
    if (!project) return;

    setExporting(`logs-${format}`);
    setMessage(null);

    try {
      await exportAPI.downloadProjectLogs(project.key, {
        format,
        errors_only: logsErrorsOnly,
      });
      setMessage({ type: 'success', text: `Operational logs exported as ${format.toUpperCase()}` });
      await loadLogSummary();
    } catch (error: any) {
      setMessage({ type: 'error', text: `Log export failed: ${error.response?.data?.error || error.message}` });
    } finally {
      setExporting(null);
    }
  };

  const handlePublishCollection = useCallback(async (collectionId: string) => {
    if (!project?.key || !sharedEditAllowed) return;

    setPublishingCollectionId(collectionId);
    setMessage(null);

    try {
      const response = await exportAPI.geoserverTweets({
        project_key: project.key,
        collection_id: collectionId,
      });

      if (response.data.success) {
        setMessage({
          type: 'success',
          text: `Published collection ${collectionId} as "${response.data.layer_name}"`,
        });
        // Refresh so the new geoserver block on the manifest entry shows up
        // and the project-level Published badge updates if this was the
        // first publication.
        loadProjectData();
      } else {
        setMessage({
          type: 'error',
          text: response.data.error || 'Failed to publish collection to GeoServer',
        });
      }
    } catch (error: any) {
      setMessage({
        type: 'error',
        text: `Publish failed: ${error.response?.data?.error || error.message}`,
      });
    } finally {
      setPublishingCollectionId(null);
    }
  }, [project?.key, loadProjectData, sharedEditAllowed]);

  const handleSave = async () => {
    if (!project || !sharedEditAllowed) return;
    
    try {
      const response = await projectsAPI.update(project.key, {
        name: editName,
        description: editDescription
      });
      
      if (response.data.success) {
        dispatch({ type: 'SET_PROJECT', payload: response.data.project, projectKey: project.key });
        setIsEditing(false);
        setMessage({ type: 'success', text: 'Project updated successfully' });
        loadProjectData();
      }
    } catch (error: any) {
      setMessage({ type: 'error', text: `Failed to update project: ${error.response?.data?.error || error.message}` });
    }
  };

  const handleTweetExport = async (locationClass: string, format: 'geojson' | 'json') => {
    if (!project || tweets.length === 0) {
      setMessage({ type: 'error', text: 'No tweets to export' });
      return;
    }
    
    setExporting(`tweets-${locationClass}-${format}`);
    setMessage(null);
    
    try {
      const filename = `${project.name.replace(/[^a-zA-Z0-9]/g, '_')}_tweets_${locationClass}`;
      
      await exportAPI.downloadTweets({
        tweets,
        location_class: locationClass,
        format,
        filename,
        include_media: true,
      });
      
      setMessage({ type: 'success', text: `${locationClass === 'all' ? 'All tweets' : `${locationClass} tweets`} exported successfully` });
    } catch (error: any) {
      setMessage({ type: 'error', text: `Export failed: ${error.response?.data?.error || error.message}` });
    } finally {
      setExporting(null);
    }
  };

  const handleExport = async (format: string) => {
    if (!project) return;

    // Canonical project exports must not silently use an older editable cache.
    let geojson: GeoJSON.FeatureCollection | null = null;
    let useDraft = false;
    try {
      const response = await domainsAPI.get(project.key);
      if (!response.data.success) throw new Error('Saved domain read failed');
      if (response.data.domain?.geojson) geojson = response.data.domain.geojson;
      else useDraft = true;
    } catch (error: any) {
      if (error?.response?.status === 404) useDraft = true;
      else {
        setMessage({ type: 'error', text: 'The current saved domain could not be loaded. Export was not started; retry when the server is available.' });
        return;
      }
    }
    if (useDraft && format === 'geoserver') {
      setMessage({ type: 'error', text: 'Save and execute a backend domain before publishing.' });
      return;
    }
    // Explicitly missing server data keeps browser-draft file recovery usable.
    if (useDraft && domainState) {
      const features = (domainState.layers || [])
        .filter((layer) => domainState.visibleLayers?.has(layer.key))
        .flatMap((layer) => layer.geojson?.features || []);
      if (features.length) geojson = { type: 'FeatureCollection', features };
    }

    if (!geojson || geojson.features.length === 0) {
      setMessage({ type: 'error', text: 'No domain layers to export. Please configure a domain first.' });
      return;
    }
    
    setExporting(format);
    setMessage(null);
    
    try {
      const filename = `${project.name.replace(/[^a-zA-Z0-9]/g, '_')}_${useDraft ? 'browser_draft' : 'domain_export'}`;
      const notice = (kind: string) => useDraft ? `Browser draft exported as ${kind}; no saved backend domain exists.` : `${kind} exported successfully`;
      
      switch (format) {
        case 'geojson':
          await exportAPI.downloadGeoJSON({ geojson, filename });
          setMessage({ type: 'success', text: notice('GeoJSON') });
          break;
          
        case 'json':
          await exportAPI.downloadJSON({ 
            data: { project: projectData, domain: geojson },
            filename 
          });
          setMessage({ type: 'success', text: notice('JSON') });
          break;
          
        case 'kml':
          await exportAPI.downloadKML({ geojson, filename, name: project.name });
          setMessage({ type: 'success', text: notice('KML') });
          break;
          
        case 'kmz':
          await exportAPI.downloadKMZ({ geojson, filename, name: project.name });
          setMessage({ type: 'success', text: notice('KMZ') });
          break;
          
        case 'geoserver':
          const layerName = project.key.toLowerCase().replace(/[^a-z0-9]/g, '_');
          const result = await exportAPI.geoserver({
            geojson,
            layer_name: layerName,
            title: project.name,
            description: project.description || `TweetMapper export for ${project.name}`,
            project_key: project.key
          });
          
          if (result.data.success) {
            setMessage({ type: 'success', text: `Published to GeoServer as "${layerName}"` });
            loadProjectData(); // Refresh to show updated status
          } else {
            setMessage({ type: 'error', text: result.data.error || 'Failed to publish to GeoServer' });
          }
          break;
      }
    } catch (error: any) {
      setMessage({ type: 'error', text: `Export failed: ${error.response?.data?.error || error.message}` });
    } finally {
      setExporting(null);
    }
  };

  const formatDate = (dateStr?: string) => {
    if (!dateStr) return 'Unknown';
    try {
      const date = new Date(dateStr);
      return date.toLocaleString('en-US', {
        month: 'long',
        day: 'numeric',
        year: 'numeric',
        hour: 'numeric',
        minute: '2-digit',
        hour12: true
      });
    } catch {
      return dateStr;
    }
  };

  if (!project) {
    return (
      <div className="project-manifest">
        <div className="manifest-empty">
          <p>No project selected</p>
        </div>
      </div>
    );
  }

  const displayData = projectData || project;

  // Domain status: backend is primary, but fall back to frontend domainState
  // which is always up-to-date (persisted in localStorage on every change).
  const backendDomainCount = displayData.domain_count || 0;
  const frontendDomainCount = domainState?.layers
    ?.filter((l: any) => domainState.visibleLayers?.has(l.key))
    .reduce((sum: number, l: any) => sum + (l.geojson?.features?.length || 0), 0) || 0;
  const domainCount = backendDomainCount || frontendDomainCount;
  const hasDomain = displayData.has_domain || !!domainState?.executedAt || domainCount > 0;
  const geoserverExported = displayData.geoserver_exported || false;
  const publishedCollectionCount = displayData.published_collection_count || 0;
  const domainFiles: DomainFile[] = displayData.domain_files || [];

  // Tweet collections sourced from the manifest. Newest first so the most
  // recent stream / archive run shows at the top — matches the order
  // TweetStorage.list_collections returns and what users expect to see.
  // Sorted inline instead of via useMemo so the call sits below the
  // `if (!project)` early return without violating react-hooks/rules-of-hooks;
  // the array is bounded by MAX_COLLECTIONS_PER_PROJECT (50) so re-sorting
  // on each render is negligible.
  const tweetCollections: TweetCollectionEntry[] = [
    ...((displayData.tweet_collections || []) as TweetCollectionEntry[]),
  ].sort((a, b) => (b.created_at || '').localeCompare(a.created_at || ''));

  return (
    <div className="project-manifest">
      <h2>Project Manifest</h2>
      
      {/* Project Details Section */}
      <section className="manifest-section">
        <div className="section-header">
          <h3>Project Details</h3>
          {!isEditing && (
            <button className="btn-edit" disabled={!sharedEditAllowed} onClick={() => setIsEditing(true)}>
              Edit
            </button>
          )}
        </div>
        
        {isEditing ? (
          <div className="edit-form">
            <div className="form-group">
              <label>Project Name</label>
              <input
                type="text"
                value={editName}
                onChange={(e) => setEditName(e.target.value)}
              />
            </div>
            <div className="form-group">
              <label>Description</label>
              <textarea
                value={editDescription}
                onChange={(e) => setEditDescription(e.target.value)}
                rows={3}
              />
            </div>
            <div className="edit-actions">
              <button className="btn-secondary" onClick={() => setIsEditing(false)}>
                Cancel
              </button>
              <button className="btn-primary" onClick={handleSave}>
                Save Changes
              </button>
            </div>
          </div>
        ) : (
          <div className="details-grid">
            <div className="detail-row">
              <span className="detail-label">Name</span>
              <span className="detail-value">{displayData.name}</span>
            </div>
            {displayData.description && (
              <div className="detail-row">
                <span className="detail-label">Description</span>
                <span className="detail-value">{displayData.description}</span>
              </div>
            )}
            <div className="detail-row">
              <span className="detail-label">Created</span>
              <span className="detail-value">{formatDate(displayData.created_at || displayData.date)}</span>
            </div>
            {displayData.updated_at && (
              <div className="detail-row">
                <span className="detail-label">Last Modified</span>
                <span className="detail-value">{formatDate(displayData.updated_at)}</span>
              </div>
            )}
            <div className="detail-row">
              <span className="detail-label">Status</span>
              <span className={`detail-value status-badge ${geoserverExported ? 'status-published' : 'status-local'}`}>
                {geoserverExported ? '🌐 Published' : '💾 Local'}
              </span>
            </div>
          </div>
        )}
      </section>
      
      {/* Domain Files Section */}
      <section className="manifest-section">
        <h3>Domain Files</h3>

        {domainFiles.length > 0 ? (
          <div className="domain-files-list">
            {domainFiles.map((file, index) => (
              <div key={index} className="domain-file-item">
                <div className="file-icon">
                  {file.extension === '.kmz' || file.extension === '.kml' ? '🗺️' : '📄'}
                </div>
                <div className="file-info">
                  <span className="file-name">{file.name}</span>
                  <span className="file-meta">{file.size_formatted} • {formatDate(file.modified_at)}</span>
                </div>
              </div>
            ))}
          </div>
        ) : hasDomain ? (
          <div className="details-grid">
            <div className="detail-row">
              <span className="detail-label">Source</span>
              <span className="detail-value">
                {state.activeDomain?.loaded_filename
                  || domainState?.loadedFilename
                  || 'Domain loaded from selection'}
              </span>
            </div>
            <div className="detail-row">
              <span className="detail-label">Features</span>
              <span className="detail-value">{domainCount} {domainCount === 1 ? 'feature' : 'features'}</span>
            </div>
            {(state.activeDomain?.executed_at || domainState?.executedAt) && (
              <div className="detail-row">
                <span className="detail-label">Executed</span>
                <span className="detail-value">{formatDate(state.activeDomain?.executed_at || domainState?.executedAt || '')}</span>
              </div>
            )}
          </div>
        ) : (
          <div className="no-domain-message">
            <p>No domain files uploaded. Go to the Domain Selection tab to upload KMZ/KML files.</p>
          </div>
        )}
      </section>
      
      {/* Collection Settings Section */}
      <section className="manifest-section">
        <h3>Collection Settings</h3>
        
        {hasDomain || domainState?.collectionConfig ? (
          <div className="details-grid">
            <div className="detail-row">
              <span className="detail-label">Domain Layers</span>
              <span className="detail-value">{domainCount} {domainCount === 1 ? 'feature' : 'features'}</span>
            </div>
            {domainState?.collectionConfig && (
              <>
                <div className="detail-row">
                  <span className="detail-label">Mode</span>
                  <span className="detail-value capitalize">{domainState.collectionConfig.mode || 'Realtime'}</span>
                </div>
                {domainState.collectionConfig.start_time && (
                  <div className="detail-row">
                    <span className="detail-label">Start Time</span>
                    <span className="detail-value">{formatDate(domainState.collectionConfig.start_time)}</span>
                  </div>
                )}
                {domainState.collectionConfig.end_time && (
                  <div className="detail-row">
                    <span className="detail-label">End Time</span>
                    <span className="detail-value">{formatDate(domainState.collectionConfig.end_time)}</span>
                  </div>
                )}
              </>
            )}
            {domainState?.executedAt && (
              <div className="detail-row">
                <span className="detail-label">Domain Executed</span>
                <span className="detail-value">{formatDate(domainState.executedAt)}</span>
              </div>
            )}
          </div>
        ) : (
          <div className="no-domain-message">
            <p>No collection settings configured. Go to the Domain Selection tab to configure.</p>
          </div>
        )}
      </section>
      
      {/* Tweet Data Export Section */}
      <section className="manifest-section">
        <h3>Tweet Data</h3>
        
        {tweetStats.total > 0 ? (
          <>
            <div className="tweet-stats-grid">
              <div className="stat-item">
                <span className="stat-value">{tweetStats.total}</span>
                <span className="stat-label">Total Tweets</span>
              </div>
              <div className="stat-item stat-exact">
                <span className="stat-value">{tweetStats.exact}</span>
                <span className="stat-label">Exact Location</span>
              </div>
              <div className="stat-item stat-approx">
                <span className="stat-value">{tweetStats.approximate}</span>
                <span className="stat-label">Approximate</span>
              </div>
              <div className="stat-item stat-unknown">
                <span className="stat-value">{tweetStats.unknown}</span>
                <span className="stat-label">Unknown Location</span>
              </div>
            </div>
            
            <div className="tweet-export-options">
              <h4>Export Options</h4>
              <div className="export-buttons-row">
                <button 
                  className="btn-tweet-export"
                  onClick={() => handleTweetExport('all', 'geojson')}
                  disabled={exporting !== null || tweetStats.total === 0}
                >
                  {exporting === 'tweets-all-geojson' ? 'Exporting...' : 'All Tweets (GeoJSON)'}
                </button>
                <button 
                  className="btn-tweet-export"
                  onClick={() => handleTweetExport('exact', 'geojson')}
                  disabled={exporting !== null || tweetStats.exact === 0}
                >
                  {exporting === 'tweets-exact-geojson' ? 'Exporting...' : 'Exact Only (GeoJSON)'}
                </button>
                <button 
                  className="btn-tweet-export"
                  onClick={() => handleTweetExport('approximate', 'geojson')}
                  disabled={exporting !== null || tweetStats.approximate === 0}
                >
                  {exporting === 'tweets-approximate-geojson' ? 'Exporting...' : 'Approximate (GeoJSON)'}
                </button>
                <button 
                  className="btn-tweet-export"
                  onClick={() => handleTweetExport('all', 'json')}
                  disabled={exporting !== null || tweetStats.total === 0}
                >
                  {exporting === 'tweets-all-json' ? 'Exporting...' : 'Summary (JSON)'}
                </button>
              </div>
            </div>
          </>
        ) : (
          <div className="no-domain-message">
            <p>No tweets collected yet. Go to the Tweet Controls tab to collect tweets.</p>
          </div>
        )}
      </section>

      {/* Tweet Collections Section
          Lists every saved collection (archive runs and finalized streaming
          sessions both land here) with its provenance badge and a per-card
          Publish-to-GeoServer button. This is the manual GeoServer wiring
          the user asked for: streaming sessions never auto-publish, and
          each session becomes its own GeoServer layer when the user clicks. */}
      <section className="manifest-section">
        <h3>Tweet Collections</h3>

        {tweetCollections.length === 0 ? (
          <div className="no-domain-message">
            <p>
              No saved collections yet. Run a tweet collection from the
              Tweet Controls tab or start a streaming session.
            </p>
          </div>
        ) : (
          <div className="collection-list">
            {tweetCollections.map((collection) => {
              // source defaults: old entries written before the schema
              // refactor may not carry the field. Infer from mode so the
              // UI never renders an empty badge.
              const source: 'streaming' | 'archive' | 'polling_realtime' =
                collection.source ||
                (collection.mode === 'realtime' ? 'streaming' : 'archive');
              const sourceBadge =
                source === 'streaming'
                  ? { cls: 'collection-source-streaming', label: '🔴 Live Stream' }
                  : source === 'polling_realtime'
                    ? { cls: 'collection-source-polling', label: '📡 Near-real-time' }
                    : { cls: 'collection-source-archive', label: '📦 Archive' };
              const counts = collection.counts || {};
              const rawCount = counts.raw ?? 0;
              const filteredCount = counts.filtered ?? 0;
              const isPublished = !!collection.geoserver?.published;
              const isPublishingThis = publishingCollectionId === collection.id;
              const isPublishDisabled =
                publishingCollectionId !== null || rawCount === 0 || !sharedEditAllowed;

              // Filter-drop breakdown — only present on collections written
              // after the filter_counts wiring. Each entry: [label, count]
              // where count > 0. Built as a flat array so the UI can either
              // hide the whole block (no drops to report) or render badges
              // for the ones that mattered. Order matches the order the
              // backend filter pipeline applies them, so the user sees the
              // first one to drop tweets at the top.
              const dropEntries: Array<[string, number]> = [
                ['blocked users', counts.dropped_blocked_users ?? 0],
                ['off-topic', counts.dropped_non_relevant ?? 0],
                ['below min likes', counts.dropped_likes ?? 0],
                ['unverified accounts', counts.dropped_unverified ?? 0],
                ['no media', counts.dropped_without_media ?? 0],
                ['outside domain bounds', counts.dropped_out_of_bounds ?? 0],
                ['invalid coordinates', counts.dropped_invalid_coordinates ?? 0],
                ['duplicates', counts.dropped_duplicates ?? 0],
              ].filter(([, n]) => (n as number) > 0) as Array<[string, number]>;
              const totalDropped = rawCount - filteredCount;
              // Show the breakdown when *anything* was dropped — even if
              // dropEntries is empty (older collections lack the per-reason
              // counts), the user still gets a "200 → 0" tally so they
              // know to widen their filters next run.
              const showDropBreakdown = totalDropped > 0;

              return (
                <div key={collection.id} className="collection-card">
                  <div className="collection-card-header">
                    <span className="collection-id">{collection.id}</span>
                    <div className="collection-badges">
                      <span className={`collection-source-badge ${sourceBadge.cls}`}>
                        {sourceBadge.label}
                      </span>
                      {isPublished && (
                        <span className="collection-published-badge">
                          🌐 Published
                        </span>
                      )}
                    </div>
                  </div>
                  <div className="collection-card-meta">
                    <span>{formatDate(collection.created_at)}</span>
                    <span>·</span>
                    <span>
                      {filteredCount} mapped / {rawCount} raw
                    </span>
                    {collection.query_used && (
                      <>
                        <span>·</span>
                        <span
                          className="collection-query"
                          title={collection.query_used}
                        >
                          query: {collection.query_used}
                        </span>
                      </>
                    )}
                  </div>
                  {showDropBreakdown && (
                    <div className="collection-drop-breakdown">
                      <span className="drop-breakdown-label">
                        {totalDropped} of {rawCount} dropped by filters
                        {filteredCount === 0 && rawCount > 0 && (
                          <strong> — try loosening your config</strong>
                        )}
                        {dropEntries.length > 0 ? ':' : '.'}
                      </span>
                      {dropEntries.length > 0 && (
                        <div className="drop-breakdown-chips">
                          {dropEntries.map(([label, count]) => (
                            <span
                              key={label}
                              className="drop-breakdown-chip"
                              title={`${count} tweets dropped because: ${label}`}
                            >
                              {label}: {count}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                  {isPublished && collection.geoserver?.layer_name && (
                    <div className="collection-card-published-info">
                      Layer:{' '}
                      <code>{collection.geoserver.layer_name}</code>
                      {collection.geoserver.published_at && (
                        <>
                          {' · '}
                          {formatDate(collection.geoserver.published_at)}
                        </>
                      )}
                    </div>
                  )}
                  <div className="collection-card-actions">
                    <button
                      className="btn-export btn-geoserver"
                      onClick={() => handlePublishCollection(collection.id)}
                      disabled={isPublishDisabled}
                    >
                      {isPublishingThis
                        ? 'Publishing...'
                        : isPublished
                        ? 'Republish to GeoServer'
                        : 'Publish to GeoServer'}
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {publishedCollectionCount > 0 && (
          <p className="collection-published-summary">
            {publishedCollectionCount} of {tweetCollections.length} collections
            published to GeoServer
          </p>
        )}
      </section>

      {/* Operational Logs Section */}
      <section className="manifest-section">
        <h3>Operational Logs</h3>

        {loadingLogSummary ? (
          <div className="no-domain-message">
            <p>Loading log summary...</p>
          </div>
        ) : logSummary ? (
          <>
            <div className="logs-summary-grid">
              <div className="log-stat-card">
                <span className="log-stat-value">{logSummary.counts.total}</span>
                <span className="log-stat-label">Total Events</span>
              </div>
              <div className="log-stat-card">
                <span className="log-stat-value">{logSummary.counts.errors}</span>
                <span className="log-stat-label">Errors</span>
              </div>
              <div className="log-stat-card">
                <span className="log-stat-value">
                  {logSummary.window.to ? formatDate(logSummary.window.to) : 'No Events'}
                </span>
                <span className="log-stat-label">Last Event</span>
              </div>
            </div>

            <div className="logs-controls">
              <label className="logs-errors-toggle">
                <input
                  type="checkbox"
                  checked={logsErrorsOnly}
                  onChange={(e) => setLogsErrorsOnly(e.target.checked)}
                />
                <span>Errors only</span>
              </label>

              <div className="export-buttons-row">
                <button
                  className="btn-tweet-export"
                  onClick={() => handleLogsExport('zip')}
                  disabled={exporting !== null}
                >
                  {exporting === 'logs-zip' ? 'Exporting...' : 'Download Logs (ZIP)'}
                </button>
                <button
                  className="btn-tweet-export"
                  onClick={() => handleLogsExport('jsonl')}
                  disabled={exporting !== null}
                >
                  {exporting === 'logs-jsonl' ? 'Exporting...' : 'Download Logs (JSONL)'}
                </button>
              </div>

              <p className="logs-retention-hint">
                Retention: {logSummary.retention.max_days} days or {(logSummary.retention.max_total_bytes / (1024 * 1024)).toFixed(0)}MB per project
              </p>
            </div>
          </>
        ) : (
          <div className="no-domain-message">
            <p>No logs captured yet for this project.</p>
          </div>
        )}
      </section>
      
      {/* Project Bundle Export Section */}
      <section className="manifest-section">
        <h3>Full Project Export</h3>
        
        <div className="export-card export-bundle">
          <div className="export-icon">📦</div>
          <div className="export-info">
            <h4>Download Project Bundle</h4>
            <p>Lossless project records plus GIS-ready tweets, all DAT snapshots, radar frames, domain, and map state</p>
            <label className="bundle-photo-option">
              <input
                type="checkbox"
                checked={includeDatPhotos}
                onChange={(event) => setIncludeDatPhotos(event.target.checked)}
                disabled={exporting !== null}
              />
              Include size-capped NOAA DAT survey photos
            </label>
            {savedMapState?.saved_at ? (
              <span className="map-state-saved">✓ Map state saved {new Date(savedMapState.saved_at).toLocaleString()}</span>
            ) : (
              <span className="map-state-warning">⚠️ Map state not explicitly saved</span>
            )}
          </div>
          <button 
            className="btn-export btn-bundle"
            onClick={handleBundleExport}
            disabled={exporting !== null}
          >
            {exporting === 'bundle' ? 'Exporting...' : 'Download Bundle'}
          </button>
        </div>
      </section>
      
      {/* Domain Export Options Section */}
      <section className="manifest-section">
        <h3>Domain Export Options</h3>
        
        <div className="export-grid">
          {/* GeoServer Export */}
          <div className="export-card export-primary">
            <div className="export-icon">🌐</div>
            <div className="export-info">
              <h4>Publish to GeoServer</h4>
              <p>Deploy as a web map service layer</p>
            </div>
            <button 
              className="btn-export btn-geoserver"
              onClick={() => handleExport('geoserver')}
              disabled={!hasDomain || exporting !== null || !sharedEditAllowed}
            >
              {exporting === 'geoserver' ? 'Publishing...' : geoserverExported ? 'Republish' : 'Publish'}
            </button>
          </div>
          
          {/* File Downloads */}
          <div className="export-card">
            <div className="export-icon">📄</div>
            <div className="export-info">
              <h4>Download KMZ</h4>
              <p>Google Earth compressed format</p>
            </div>
            <button 
              className="btn-export"
              onClick={() => handleExport('kmz')}
              disabled={!hasDomain || exporting !== null}
            >
              {exporting === 'kmz' ? 'Exporting...' : 'Download'}
            </button>
          </div>
          
          <div className="export-card">
            <div className="export-icon">📄</div>
            <div className="export-info">
              <h4>Download KML</h4>
              <p>Google Earth markup format</p>
            </div>
            <button 
              className="btn-export"
              onClick={() => handleExport('kml')}
              disabled={!hasDomain || exporting !== null}
            >
              {exporting === 'kml' ? 'Exporting...' : 'Download'}
            </button>
          </div>
          
          <div className="export-card">
            <div className="export-icon">📄</div>
            <div className="export-info">
              <h4>Download GeoJSON</h4>
              <p>Standard geospatial format</p>
            </div>
            <button 
              className="btn-export"
              onClick={() => handleExport('geojson')}
              disabled={!hasDomain || exporting !== null}
            >
              {exporting === 'geojson' ? 'Exporting...' : 'Download'}
            </button>
          </div>
          
          <div className="export-card">
            <div className="export-icon">📄</div>
            <div className="export-info">
              <h4>Download JSON</h4>
              <p>Full project data export</p>
            </div>
            <button 
              className="btn-export"
              onClick={() => handleExport('json')}
              disabled={!hasDomain || exporting !== null}
            >
              {exporting === 'json' ? 'Exporting...' : 'Download'}
            </button>
          </div>
        </div>
      </section>
      
      <Toast message={message} onClose={() => setMessage(null)} />
    </div>
  );
};
