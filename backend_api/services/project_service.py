"""
Project Service
Wraps project management logic from legacy central_ui.py
"""
import json
import logging
from backend_api.utils.artifact_retention import retention_guard
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime

from backend_api.services.tweet_storage import atomic_json_write
from typing import Dict, List, Optional, Any

# Import from utils
from backend_api.utils.project_config import get_projects_base_dir, get_project_dir

logger = logging.getLogger(__name__)


class ProjectDeletionBlockedError(Exception):
    """Raised when a project can't be deleted because background jobs
    (collection / radar / DAT) or a live streaming session are still active for
    it. The route maps this to HTTP 409."""


@contextmanager
def project_lock(project_dir: Path):
    """
    Acquire an exclusive lock on a project directory.
    
    Args:
        project_dir: Path to the project directory to lock
        
    Yields:
        None once lock is acquired
    """
    # Delegate to tweet_storage.timed_flock: the SAME project '.lock' file as
    # before (preserving cross-service mutual exclusion) but with a non-blocking
    # 30s deadline instead of a bare blocking flock that could hang a thread.
    from backend_api.services.tweet_storage import timed_flock
    with timed_flock(project_dir / '.lock'):
        yield


class ProjectService:
    """Service for managing projects"""

    @staticmethod
    def _generate_unique_project_key(name: str) -> str:
        """
        Generate a filesystem-safe, collision-resistant project key.
        """
        # ASCII-only: ch.isalnum() accepts unicode letters (é, 测, …), which
        # would yield a non-ASCII key that sanitize_project_key now rejects.
        # Keep only [a-z0-9] so generated keys are always path- and URL-safe.
        base_key = ''.join(ch.lower() for ch in (name or '') if ch.isascii() and ch.isalnum())
        if not base_key:
            base_key = f"proj{int(datetime.now().timestamp())}"

        max_key_len = 64
        base_key = base_key[:max_key_len]

        projects_base_dir = get_projects_base_dir()
        projects_base_dir.mkdir(parents=True, exist_ok=True)

        max_attempts = 1000
        for attempt in range(max_attempts):
            suffix = "" if attempt == 0 else f"-{attempt + 1}"
            candidate = f"{base_key[:max_key_len - len(suffix)]}{suffix}"
            from backend_api.services.control_store import db
            with db() as connection:
                if connection.execute('SELECT 1 FROM team_projects WHERE project_key=?',(candidate,)).fetchone():
                    continue
            project_dir = get_project_dir(candidate)
            try:
                # Atomic key claim to avoid cross-request collisions.
                project_dir.mkdir(parents=True, exist_ok=False)
                return candidate
            except FileExistsError:
                continue

        raise Exception("Failed to allocate a unique project key after many attempts")
    
    @staticmethod
    def _get_domain_files(project_dir: Path) -> List[Dict[str, Any]]:
        """
        Get list of uploaded domain files from the domain_files directory.
        
        Returns:
            List of dictionaries with file info (name, size, modified_at)
        """
        domain_files = []
        domain_files_dir = project_dir / 'domain_files'
        
        if not domain_files_dir.exists():
            return domain_files
        
        try:
            for file_path in domain_files_dir.iterdir():
                if file_path.is_file():
                    stat = file_path.stat()
                    domain_files.append({
                        'name': file_path.name,
                        'size': stat.st_size,
                        'size_formatted': ProjectService._format_file_size(stat.st_size),
                        'modified_at': datetime.fromtimestamp(stat.st_mtime).isoformat(),
                        'extension': file_path.suffix.lower(),
                    })
            
            # Sort by modified date (most recent first)
            domain_files.sort(key=lambda f: f.get('modified_at', ''), reverse=True)
            
        except Exception as e:
            logger.debug(f"Error listing domain files: {e}")
        
        return domain_files
    
    @staticmethod
    def _format_file_size(size_bytes: int) -> str:
        """Format file size to human-readable string."""
        if size_bytes < 1024:
            return f"{size_bytes} B"
        elif size_bytes < 1024 * 1024:
            return f"{size_bytes / 1024:.1f} KB"
        elif size_bytes < 1024 * 1024 * 1024:
            return f"{size_bytes / (1024 * 1024):.1f} MB"
        else:
            return f"{size_bytes / (1024 * 1024 * 1024):.1f} GB"
    
    @staticmethod
    def _get_project_metadata(project_dir: Path) -> Dict[str, Any]:
        """
        Get additional metadata for a project by checking files in the project directory.

        Returns:
            Dictionary with:
            - domain_count: Number of features in domain
            - has_domain: Boolean if domain is configured
            - geoserver_exported: True if any data (domain map OR any tweet
              collection) has been published to GeoServer. The status badge
              uses this to distinguish "lives only on local device" from
              "data is live on GeoServer."
            - published_collection_count: Number of tweet collections that
              have been published to GeoServer (subset of geoserver_exported).
            - created_at: Creation timestamp
            - updated_at: Last modification timestamp
            - domain_files: List of uploaded domain files
        """
        metadata = {
            'domain_count': 0,
            'has_domain': False,
            'geoserver_exported': False,
            'published_collection_count': 0,
            'created_at': None,
            'updated_at': None,
            'domain_files': [],
        }

        try:
            # Check manifest for timestamps
            manifest_path = project_dir / 'manifest.json'
            manifest_data: Dict[str, Any] = {}
            if manifest_path.exists():
                stat = manifest_path.stat()
                metadata['created_at'] = datetime.fromtimestamp(stat.st_ctime).isoformat()
                metadata['updated_at'] = datetime.fromtimestamp(stat.st_mtime).isoformat()
                try:
                    with open(manifest_path, 'r') as f:
                        manifest_data = json.load(f)
                except (json.JSONDecodeError, IOError):
                    manifest_data = {}

            # Check domain status from multiple sources (first match wins):
            #   1. domain_selection.json — saved/executed layers with geojson
            #   2. manifest.json domain — metadata written by _update_manifest_domain
            #   3. domain_export.json — spatial domain written by export_domain
            domain_selection_path = project_dir / 'domain_selection.json'
            if domain_selection_path.exists():
                try:
                    with open(domain_selection_path, 'r') as f:
                        domain_data = json.load(f)

                    geojson = domain_data.get('geojson', {})
                    features = geojson.get('features', [])
                    count = len(features) if isinstance(features, list) else 0
                    metadata['domain_count'] = count
                    # Domain is active if it has features OR has been executed
                    metadata['has_domain'] = count > 0 or bool(domain_data.get('executed_at'))
                except (json.JSONDecodeError, IOError):
                    pass

            # Fallback: manifest domain metadata (written by set_domain/save_layers)
            if not metadata.get('has_domain'):
                manifest_domain = manifest_data.get('domain', {})
                if isinstance(manifest_domain, dict):
                    if manifest_domain.get('active') or manifest_domain.get('executed_at'):
                        metadata['has_domain'] = True
                        metadata['domain_count'] = metadata.get('domain_count') or manifest_domain.get('feature_count', 0)

            # Fallback: domain_export.json (written by export_domain/execute)
            if not metadata.get('has_domain'):
                domain_export_path = project_dir / 'domain_export.json'
                if domain_export_path.exists():
                    try:
                        with open(domain_export_path, 'r') as f:
                            export_data = json.load(f)
                        spatial = export_data.get('spatial_domain', {})
                        export_features = spatial.get('features', [])
                        if isinstance(export_features, list) and len(export_features) > 0:
                            metadata['has_domain'] = True
                            metadata['domain_count'] = metadata.get('domain_count') or len(export_features)
                    except (json.JSONDecodeError, IOError):
                        pass

            # GeoServer publication state. The badge must only flip to
            # "Published" when project data is actually live on GeoServer —
            # NOT when the user has merely executed a domain locally.
            #
            # Two signals count:
            #   1. Any tweet_collections[] entry has geoserver.published=true
            #      → at least one collection has been published.
            #   2. manifest.exports[] contains an entry whose `type` marks it
            #      as a real GeoServer publication. Today only tweet
            #      publications are recorded there (`type='tweets'` from
            #      tweet_storage.record_geoserver_publication). Domain export
            #      entries (`type='domain_export'`) are LOCAL — they record
            #      that the user clicked Execute Domain — and must never
            #      flip the badge.
            #
            # Note: domain_export.json existing on disk is also a local-only
            # signal (created by DomainService.export_domain), so we do not
            # consult it for this flag.
            tweet_collections = manifest_data.get('tweet_collections') or []
            if isinstance(tweet_collections, list):
                published = sum(
                    1
                    for entry in tweet_collections
                    if isinstance(entry, dict)
                    and isinstance(entry.get('geoserver'), dict)
                    and entry['geoserver'].get('published')
                )
                metadata['published_collection_count'] = published
                if published > 0:
                    metadata['geoserver_exported'] = True

            exports = manifest_data.get('exports') or []
            if isinstance(exports, list):
                geoserver_publish_types = {'tweets', 'geoserver', 'geoserver_publish'}
                if any(
                    isinstance(entry, dict)
                    and entry.get('type') in geoserver_publish_types
                    for entry in exports
                ):
                    metadata['geoserver_exported'] = True

            # Get domain files list
            metadata['domain_files'] = ProjectService._get_domain_files(project_dir)

        except Exception as e:
            logger.debug(f"Error getting project metadata: {e}")

        return metadata
    
    @staticmethod
    def list_projects() -> List[Dict[str, Any]]:
        """
        List all projects from filesystem.
        Wraps _load_projects_from_filesystem() logic.
        """
        projects = []
        try:
            projects_base_dir = get_projects_base_dir()
            
            if not projects_base_dir.exists():
                logger.debug(f"Projects directory does not exist: {projects_base_dir}")
                return []
            
            # Scan for project directories
            for project_dir in projects_base_dir.iterdir():
                if not project_dir.is_dir():
                    continue
                
                manifest_path = project_dir / 'manifest.json'
                if not manifest_path.exists():
                    continue
                
                try:
                    with open(manifest_path, 'r') as f:
                        manifest = json.load(f)
                    
                    project_key = manifest.get('key') or project_dir.name
                    
                    # Get additional metadata
                    metadata = ProjectService._get_project_metadata(project_dir)
                    
                    # Create project entry from manifest
                    project_entry = {
                        'id': project_key,
                        'name': manifest.get('name', project_dir.name),
                        'date': manifest.get('date', datetime.now().strftime('%Y-%m-%d')),
                        'status': manifest.get('status', 'Local'),
                        'key': project_key,
                        'file': manifest.get('file', ''),
                        'description': manifest.get('description', ''),
                        'manifest': manifest,
                        # Metadata fields
                        'domain_count': metadata['domain_count'],
                        'has_domain': metadata['has_domain'],
                        'geoserver_exported': metadata['geoserver_exported'],
                        'published_collection_count': metadata.get('published_collection_count', 0),
                        'created_at': metadata['created_at'],
                        'updated_at': metadata['updated_at'],
                        'storage': 'local',
                        'domain_files': metadata['domain_files'],
                        # Tweet collection fields
                        'tweet_collections': manifest.get('tweet_collections', []),
                        'active_collection_id': manifest.get('active_collection_id'),
                        'collection_count': len(manifest.get('tweet_collections', [])),
                    }
                    
                    projects.append(project_entry)
                    logger.debug(f"Loaded project: {project_entry['name']} ({project_key})")
                    
                except json.JSONDecodeError as e:
                    logger.warning(f"Invalid manifest.json in {project_dir}: {e}")
                    continue
                except Exception as e:
                    logger.warning(f"Error loading project from {project_dir}: {e}")
                    continue
            
            # Sort by updated_at descending (most recent first)
            projects.sort(key=lambda p: p.get('updated_at') or '', reverse=True)
            
            logger.debug(f"Loaded {len(projects)} projects from filesystem")
            return projects
            
        except Exception as e:
            logger.error(f"Failed to load projects from filesystem: {e}")
            return []
    
    @staticmethod
    def create_project(name: str, description: Optional[str] = None) -> Dict[str, Any]:
        """
        Create a new project.
        Wraps _new_project() logic.
        """
        try:
            # Generate and claim a unique project key from name.
            key = ProjectService._generate_unique_project_key(name)
            project_dir = get_project_dir(key)
            
            # Create domain_files directory
            (project_dir / 'domain_files').mkdir(exist_ok=True)
            
            now = datetime.now()
            now_iso = now.isoformat()
            
            # Create initial manifest
            manifest = {
                'name': name,
                'date': now.strftime('%Y-%m-%d'),
                'status': 'Local',
                'key': key,
                'domain': {},
                'description': description or '',
                'created_at': now_iso,
                'updated_at': now_iso,
                # Tweet collection tracking
                'tweet_collections': [],
                'active_collection_id': None,
                # Export tracking
                'exports': [],
            }
            
            manifest_path = project_dir / 'manifest.json'
            atomic_json_write(manifest_path, manifest)

            logger.info(f"Created project: {name} ({key})")
            
            return {
                'id': key,
                'name': name,
                'date': manifest['date'],
                'status': 'Local',
                'key': key,
                'description': description or '',
                'manifest': manifest,
                # New metadata fields
                'domain_count': 0,
                'has_domain': False,
                'geoserver_exported': False,
                'published_collection_count': 0,
                'created_at': now_iso,
                'updated_at': now_iso,
                'storage': 'local',
            }
            
        except Exception as e:
            logger.error(f"Failed to create project: {e}")
            raise Exception(f"Failed to create project: {e}")
    
    @staticmethod
    def get_project(project_key: str) -> Optional[Dict[str, Any]]:
        """
        Get project details.
        Wraps _load_project_data() logic.
        """
        try:
            project_dir = get_project_dir(project_key)
            manifest_path = project_dir / 'manifest.json'
            
            if not manifest_path.exists():
                return None
            
            with open(manifest_path, 'r') as f:
                manifest = json.load(f)
            
            # Load deployment map state if exists
            map_state = None
            map_state_path = project_dir / 'deployment_map_state.json'
            if map_state_path.exists():
                try:
                    with open(map_state_path, 'r') as f:
                        map_state = json.load(f)
                except (json.JSONDecodeError, IOError):
                    # A corrupt map-state file must not 404 the whole project;
                    # the manifest and tweets are still valid. Matches the
                    # domain_selection read below.
                    map_state = None
            
            # Get additional metadata
            metadata = ProjectService._get_project_metadata(project_dir)
            
            # Load domain selection if exists
            domain_selection = None
            domain_selection_path = project_dir / 'domain_selection.json'
            if domain_selection_path.exists():
                try:
                    with open(domain_selection_path, 'r') as f:
                        domain_selection = json.load(f)
                except (json.JSONDecodeError, IOError):
                    pass
            
            return {
                'id': project_key,
                'name': manifest.get('name', project_key),
                'date': manifest.get('date'),
                'status': manifest.get('status', 'Local'),
                'key': project_key,
                'description': manifest.get('description', ''),
                'manifest': manifest,
                'map_state': map_state,
                'domain': manifest.get('domain', {}),
                'domain_selection': domain_selection,
                # New metadata fields
                'domain_count': metadata['domain_count'],
                'has_domain': metadata['has_domain'],
                'geoserver_exported': metadata['geoserver_exported'],
                'published_collection_count': metadata.get('published_collection_count', 0),
                'created_at': metadata['created_at'],
                'updated_at': metadata['updated_at'],
                'storage': 'local',
                'domain_files': metadata['domain_files'],
                # Tweet collection fields
                'tweet_collections': manifest.get('tweet_collections', []),
                'active_collection_id': manifest.get('active_collection_id'),
                'exports': manifest.get('exports', []),
            }
            
        except Exception as e:
            logger.error(f"Failed to get project {project_key}: {e}")
            return None
    
    @staticmethod
    def update_project(project_key: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        """
        Update project.
        Wraps _save_project_data() logic.
        Uses file locking for concurrent write protection.
        """
        try:
            project_dir = get_project_dir(project_key)
            manifest_path = project_dir / 'manifest.json'
            
            if not manifest_path.exists():
                raise Exception(f"Project {project_key} not found")
            
            # Use file lock for concurrent write protection
            with project_lock(project_dir):
                # Load existing manifest
                with open(manifest_path, 'r') as f:
                    manifest = json.load(f)
                
                # Update manifest with provided updates
                if 'name' in updates:
                    manifest['name'] = updates['name']
                if 'description' in updates:
                    manifest['description'] = updates.get('description', '')
                if 'domain' in updates:
                    manifest['domain'] = updates['domain']
                if 'status' in updates:
                    manifest['status'] = updates['status']
                
                # Update timestamp
                manifest['updated_at'] = datetime.now().isoformat()
                
                # Save updated manifest (atomic temp+replace)
                atomic_json_write(manifest_path, manifest)
            
            logger.info(f"Updated project: {project_key}")
            
            # Get metadata for response
            metadata = ProjectService._get_project_metadata(project_dir)
            
            return {
                'id': project_key,
                'name': manifest.get('name', project_key),
                'date': manifest.get('date'),
                'status': manifest.get('status', 'Local'),
                'key': project_key,
                'description': manifest.get('description', ''),
                'manifest': manifest,
                # New metadata fields
                'domain_count': metadata['domain_count'],
                'has_domain': metadata['has_domain'],
                'geoserver_exported': metadata['geoserver_exported'],
                'published_collection_count': metadata.get('published_collection_count', 0),
                'created_at': metadata['created_at'],
                'updated_at': metadata['updated_at'],
                'storage': 'local',
                'domain_files': metadata['domain_files'],
            }

        except Exception as e:
            logger.error(f"Failed to update project {project_key}: {e}")
            raise Exception(f"Failed to update project: {e}")
    
    @staticmethod
    def _assert_no_active_work(project_key: str) -> None:
        """Raise ProjectDeletionBlockedError if the project has active background
        jobs or a live streaming session. Lazy imports avoid import cycles (the
        streaming session registry lives in the routes layer)."""
        try:
            from backend_api.services.job_service import JobService
            active_jobs = JobService.get_active_jobs(project_key)
        except Exception:
            active_jobs = []
        if active_jobs:
            raise ProjectDeletionBlockedError(
                "Project has active collection/radar/DAT jobs. Cancel or wait "
                "for them to finish before deleting."
            )
        try:
            from backend_api.routes.streaming import _get_session
            session = _get_session(project_key)
        except Exception:
            session = None
        finalized = getattr(session, '_finalized_event', None) if session is not None else None
        if session is not None and not (finalized is not None and finalized.is_set()):
            raise ProjectDeletionBlockedError(
                "Project has a live streaming session. Stop streaming before "
                "deleting."
            )

    @staticmethod
    @retention_guard
    def delete_project(project_key: str, delete_files: bool = True) -> bool:
        """
        Delete project.

        Refuses to delete while background jobs (collection / radar / DAT) or a
        live streaming session are active, so a collaborator can't rmtree the
        directory out from under an in-flight writer and corrupt state. The
        active-work check and the delete run together under the project lock.
        Raises ProjectDeletionBlockedError when blocked (route -> HTTP 409).
        """
        try:
            project_dir = get_project_dir(project_key)

            from backend_api.services.job_service import collection_start_lock
            with collection_start_lock:
                if not project_dir.exists():
                    return False
                with project_lock(project_dir):
                    ProjectService._assert_no_active_work(project_key)

                    if delete_files:
                        import shutil
                        shutil.rmtree(project_dir)
                        logger.info(f"Deleted project directory: {project_key}")
                    else:
                        # Just remove manifest (soft delete)
                        manifest_path = project_dir / 'manifest.json'
                        if manifest_path.exists():
                            manifest_path.unlink()

            return True

        except ProjectDeletionBlockedError:
            # Surfaced to the route as 409 — not an internal failure.
            raise
        except Exception as e:
            logger.error(f"Failed to delete project {project_key}: {e}")
            return False
