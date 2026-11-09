/**
 * Project List Component
 * Displays all projects and allows creation/opening
 */
import React, { useEffect, useState } from 'react';
import { browserStorage } from '../../utils/browserStorage';
import { useNavigate } from 'react-router-dom';
import { projectsAPI } from '../../services/api';
import { useApp } from '../../context/AppContext';
import { Project } from '../../types';
import { Toast } from '../common/Toast';
import { useIdentity } from '../../context/TeamContext';
import { workspaceAPI } from '../../services/workspace';
import { WorkspaceNav } from '../workspace/WorkspaceNav';
import './ProjectList.css';

export const ProjectList: React.FC = () => {
  const { state, dispatch } = useApp();
  const { actor } = useIdentity();
  const navigate = useNavigate();
  const [projects, setProjects] = useState<Project[]>([]);
  const [loading, setLoading] = useState(true);
  const [showCreateDialog, setShowCreateDialog] = useState(false);
  const [newProjectName, setNewProjectName] = useState('');
  const [newProjectDescription, setNewProjectDescription] = useState('');
  const [message, setMessage] = useState<{ type: 'success' | 'error'; text: string } | null>(null);
  
  // Delete confirmation state
  const [deleteTarget, setDeleteTarget] = useState<Project | null>(null);
  const [deleteConfirmText, setDeleteConfirmText] = useState('');
  const [deleting, setDeleting] = useState(false);

  useEffect(() => {
    loadProjects();
  }, []);

  const loadProjects = async () => {
    try {
      const response = await projectsAPI.list();
      if (response.data.success) {
        setProjects(response.data.projects);
      }
    } catch (error) {
      console.error('Failed to load projects:', error);
    } finally {
      setLoading(false);
    }
  };

  const handleCreateProject = async () => {
    if (!newProjectName.trim()) {
      setMessage({ type: 'error', text: 'Please enter a project name' });
      return;
    }

    setMessage(null);
    try {
      const response = await projectsAPI.create({
        name: newProjectName.trim(),
        description: newProjectDescription.trim()
      });
      if (response.data.success) {
        await loadProjects();
        setShowCreateDialog(false);
        setNewProjectName('');
        setNewProjectDescription('');
        setMessage({ type: 'success', text: 'Project created successfully' });
      } else {
        console.warn('[ProjectList] handleCreateProject: backend returned success=false', response.data);
        setMessage({ type: 'error', text: 'Project creation did not succeed. Please try again.' });
      }
    } catch (error: any) {
      setMessage({ type: 'error', text: `Failed to create project: ${error.response?.data?.error || error.message}` });
    }
  };

  const handleOpenProject = async (project: Project) => {
    dispatch({ type: 'SET_PROJECT', payload: project });
    navigate(`/project/${project.id}`);
  };

  const handleDeleteProject = (project: Project, e: React.MouseEvent) => {
    e.stopPropagation();
    setDeleteTarget(project);
    setDeleteConfirmText('');
  };

  const closeDeleteDialog = () => {
    setDeleteTarget(null);
    setDeleteConfirmText('');
    setDeleting(false);
  };

  const confirmDelete = async () => {
    if (!deleteTarget || deleteConfirmText !== deleteTarget.name) return;

    setDeleting(true);
    setMessage(null);

    try {
      await workspaceAPI.acquireForWrite(deleteTarget.key);
      const response = await projectsAPI.delete(deleteTarget.id, true);
      if (response.data.success) {
        // Clear global state if the deleted project is the currently loaded one
        if (state.currentProject?.key === deleteTarget.key) {
          dispatch({ type: 'CLEAR_STATE' });
        }
        // Remove cached domain state for the deleted project
        browserStorage.removeItem(`domainState_${deleteTarget.key}`);

        await loadProjects();
        setMessage({ type: 'success', text: `Project "${deleteTarget.name}" deleted successfully` });
        closeDeleteDialog();
      } else {
        console.warn('[ProjectList] confirmDelete: backend returned success=false', response.data);
        setMessage({ type: 'error', text: 'Project deletion did not succeed. Please try again.' });
      }
    } catch (error: any) {
      setMessage({ type: 'error', text: `Failed to delete project: ${error.response?.data?.error || error.message}` });
    } finally {
      setDeleting(false);
    }
  };

  // Check if a project has unsaved/unexported data
  const getDeleteWarnings = (project: Project): string[] => {
    const warnings: string[] = [];
    
    // Check if has domain but not published to GeoServer
    if (project.has_domain && !project.geoserver_exported) {
      warnings.push('Domain has not been published to GeoServer');
    }
    
    // Check if has tweet collections
    if (project.tweet_collection_count && project.tweet_collection_count > 0) {
      warnings.push(`${project.tweet_collection_count} tweet collection(s) will be permanently deleted`);
    }
    
    // General reminder
    if (project.has_domain) {
      warnings.push('No project bundle (ZIP) download detected - consider exporting first');
    }
    
    return warnings;
  };

  const formatDate = (dateStr?: string) => {
    if (!dateStr) return 'Unknown';
    try {
      const date = new Date(dateStr);
      return date.toLocaleDateString('en-US', {
        month: 'short',
        day: 'numeric',
        year: 'numeric'
      });
    } catch {
      return dateStr;
    }
  };

  if (loading) {
    return (
      <div className="project-list">
        <div className="loading-state">
          <div className="loading-spinner"></div>
          <p>Loading projects...</p>
        </div>
      </div>
    );
  }

  return (
    <div className="project-list">
      <WorkspaceNav />
      <div className="project-list-header">
        <div className="header-content">
          <h1>TweetMapper</h1>
          <p className="header-subtitle">Tornado Damage Mapping Research Tool</p>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem' }}>
          <button className="btn-primary" onClick={() => setShowCreateDialog(true)}>
            + New Project
          </button>
        </div>
      </div>

      {showCreateDialog && (
        <div className="modal-overlay" onClick={() => setShowCreateDialog(false)}>
          <div className="modal-content" onClick={(e) => e.stopPropagation()}>
            <h2>Create New Project</h2>
            <div className="form-group">
              <label>Project Name</label>
              <input
                type="text"
                placeholder="Enter project name"
                value={newProjectName}
                onChange={(e) => setNewProjectName(e.target.value)}
                onKeyPress={(e) => e.key === 'Enter' && handleCreateProject()}
                autoFocus
              />
            </div>
            <div className="form-group">
              <label>Description (optional)</label>
              <textarea
                placeholder="Brief description of the project"
                value={newProjectDescription}
                onChange={(e) => setNewProjectDescription(e.target.value)}
                rows={3}
              />
            </div>
            <div className="modal-actions">
              <button className="btn-secondary" onClick={() => setShowCreateDialog(false)}>
                Cancel
              </button>
              <button className="btn-primary" onClick={handleCreateProject}>
                Create Project
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Delete Confirmation Modal */}
      {deleteTarget && (
        <div className="modal-overlay" onClick={closeDeleteDialog}>
          <div className="modal-content modal-delete" onClick={(e) => e.stopPropagation()}>
            <div className="delete-modal-header">
              <span className="delete-icon">⚠️</span>
              <h2>Delete Project</h2>
            </div>
            
            <p className="delete-warning-main">
              You are about to permanently delete <strong>"{deleteTarget.name}"</strong>. 
              This action cannot be undone.
            </p>
            
            {/* Warnings */}
            {getDeleteWarnings(deleteTarget).length > 0 && (
              <div className="delete-warnings">
                <h4>⚠️ Before you delete:</h4>
                <ul>
                  {getDeleteWarnings(deleteTarget).map((warning, idx) => (
                    <li key={idx}>{warning}</li>
                  ))}
                </ul>
              </div>
            )}
            
            <div className="delete-confirm-section">
              <label>
                Type <strong>{deleteTarget.name}</strong> to confirm:
              </label>
              <input
                type="text"
                placeholder="Enter project name"
                value={deleteConfirmText}
                onChange={(e) => setDeleteConfirmText(e.target.value)}
                className={deleteConfirmText === deleteTarget.name ? 'confirm-match' : ''}
                autoFocus
              />
            </div>
            
            <div className="modal-actions">
              <button className="btn-secondary" onClick={closeDeleteDialog} disabled={deleting}>
                Cancel
              </button>
              <button 
                className="btn-danger" 
                onClick={confirmDelete}
                disabled={deleteConfirmText !== deleteTarget.name || deleting}
              >
                {deleting ? 'Deleting...' : 'Permanently Delete'}
              </button>
            </div>
          </div>
        </div>
      )}

      <div className="projects-container">
        {projects.length === 0 ? (
          <div className="empty-state">
            <div className="empty-icon">📁</div>
            <h3>No projects yet</h3>
            <p>Create your first project to get started with tornado damage mapping.</p>
            <button className="btn-primary" onClick={() => setShowCreateDialog(true)}>
              Create Your First Project
            </button>
          </div>
        ) : (
          <div className="projects-stack">
            {projects.map((project) => (
              <div
                key={project.id}
                className="project-card"
                onClick={() => handleOpenProject(project)}
              >
                <div className="project-card-main">
                  <div className="project-card-header">
                    <h3>{project.name}</h3>
                    {(!actor || actor.is_admin || project.owner_id === actor.id) && <button
                      className="btn-delete"
                      onClick={(e) => handleDeleteProject(project, e)}
                      title="Delete project"
                    >
                      ×
                    </button>}
                  </div>
                  {project.description && (
                    <p className="project-description">{project.description}</p>
                  )}
                  <p className="project-date">
                    Created: {formatDate(project.created_at || project.date)}
                    {project.updated_at && project.updated_at !== project.created_at && (
                      <span className="date-separator"> • Updated: {formatDate(project.updated_at)}</span>
                    )}
                  </p>
                </div>
                
                <div className="project-card-badges">
                  {/* Storage Badge */}
                  <span className="badge badge-storage">
                    💾 Local
                  </span>
                  
                  {/* Domain Badge */}
                  {project.has_domain ? (
                    <span className="badge badge-domain-active">
                      🗺️ Domain: {project.domain_count} {project.domain_count === 1 ? 'layer' : 'layers'}
                    </span>
                  ) : (
                    <span className="badge badge-domain-empty">
                      🗺️ No Domain
                    </span>
                  )}
                  
                  {/* GeoServer Badge */}
                  {project.geoserver_exported ? (
                    <span className="badge badge-geoserver-active">
                      🌐 Published
                    </span>
                  ) : (
                    <span className="badge badge-geoserver-empty">
                      🌐 Not Published
                    </span>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
      <Toast message={message} onClose={() => setMessage(null)} />
    </div>
  );
};
