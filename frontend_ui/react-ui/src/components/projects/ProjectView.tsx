/**
 * Project View Component
 * Main workspace for a project with navigation
 */
import React, { useEffect, useState } from 'react';
import { Routes, Route, Link, useParams, useLocation, useNavigate } from 'react-router-dom';
import { DomainEditor } from '../domains/DomainEditor';
import { TweetControls } from '../tweets/TweetControls';
import { DeploymentMap } from '../maps/DeploymentMap';
import { ProjectManifest } from './ProjectManifest';
import { ActiveDomainBanner } from '../common/ActiveDomainBanner';
import { ThemeToggle } from '../common/ThemeToggle';
import { useApp } from '../../context/AppContext';
import { ProjectCollaborationProvider, SharedEditingStatus, useIdentity } from '../../context/TeamContext';
import '../workspace/workspace.css';
import { LivePreviewBridge } from '../workspace/LivePreviewBridge';
import { projectsAPI } from '../../services/api';
import './ProjectView.css';

export const ProjectView: React.FC = () => {
  const { id } = useParams<{ id: string }>();
  const { state, dispatch } = useApp();
  const [loadError, setLoadError] = useState<{ id: string; message: string } | null>(null);
  const projectMatchesRoute = !!id && !!state.currentProject && (
    state.currentProject.id === id || state.currentProject.key === id
  );

  useEffect(() => {
    if (!id || projectMatchesRoute) return;
    let cancelled = false;
    setLoadError(null);
    projectsAPI.get(id).then((response) => {
      if (cancelled) return;
      if (!response.data.success || !response.data.project) {
        throw new Error('Project could not be loaded.');
      }
      dispatch({ type: 'SET_PROJECT', payload: response.data.project });
    }).catch((error) => {
      if (cancelled) return;
      setLoadError({
        id,
        message: error?.response?.status === 404
          ? 'Project not found.'
          : 'Could not load this project. Reload the page to retry.',
      });
    });
    return () => { cancelled = true; };
  }, [id, projectMatchesRoute, dispatch]);

  // Do not mount controls for a cached project while a different route loads.
  if (!projectMatchesRoute) {
    return <div className="project-view" role="status">
      <p>{loadError && loadError.id === id ? loadError.message : 'Loading project...'}</p>
      <Link to="/">Return to projects</Link>
    </div>;
  }

  return <ProjectCollaborationProvider projectKey={state.currentProject!.key}>
    <ProjectWorkspace id={id!} />
  </ProjectCollaborationProvider>;
};

function ProjectWorkspace({ id }: { id: string }) {
  const location = useLocation();
  const navigate = useNavigate();
  const { state, dispatch } = useApp();
  const { actor } = useIdentity();
  const [workspaceStatusTarget, setWorkspaceStatusTarget] = useState<HTMLDivElement | null>(null);
  const isActive = (path: string) => location.pathname.includes(path);

  return (
    <div className="project-view">
      {state.error && (
        <div style={{
          background: '#fef2f2',
          border: '1px solid #fca5a5',
          color: '#991b1b',
          padding: '0.5rem 1rem',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          fontSize: '0.875rem',
        }}>
          <span>{state.error.message}</span>
          <button
            onClick={() => dispatch({ type: 'CLEAR_ERROR' })}
            style={{ background: 'none', border: 'none', cursor: 'pointer', color: '#991b1b', fontWeight: 'bold', fontSize: '1rem' }}
          >
            ×
          </button>
        </div>
      )}
      <nav className="project-nav">
        <div className="nav-header">
          <button className="home-button" onClick={() => navigate('/')} title="Home">
            ← Home
          </button>
          <h2>{state.currentProject?.name || 'Project'}</h2>
        </div>
        <div className="nav-links">
          <Link
            to={`/project/${id}/manifest`}
            className={isActive('/manifest') ? 'active' : ''}
          >
            Manifest
          </Link>
          <Link
            to={`/project/${id}/domain`}
            className={isActive('/domain') ? 'active' : ''}
          >
            Domain Selection
          </Link>
          <Link
            to={`/project/${id}/tweets`}
            className={isActive('/tweets') ? 'active' : ''}
          >
            Tweet Controls
          </Link>
          <Link
            to={`/project/${id}/map`}
            className={isActive('/map') ? 'active' : ''}
          >
            Deployment Map
          </Link>
        </div>
        <div className="nav-links"><Link to="/operations">Operations</Link><Link to="/autopilot">Autopilot</Link><Link to="/team">Team</Link></div>
        <div className="workspace-status-slot" ref={setWorkspaceStatusTarget} />
        <span className="workspace-analyst">{actor?.name}</span><ThemeToggle />
      </nav>
      <LivePreviewBridge />
      <SharedEditingStatus restoreTarget={workspaceStatusTarget} />
      <ActiveDomainBanner />
      <div className="project-content" key={state.currentProject!.key}>
        <Routes>
          <Route path="manifest" element={<ProjectManifest />} />
          <Route path="domain" element={<DomainEditor />} />
          <Route path="tweets" element={<TweetControls />} />
          <Route path="map" element={<DeploymentMap />} />
          <Route path="*" element={<ProjectManifest />} />
        </Routes>
      </div>
    </div>
  );
};
