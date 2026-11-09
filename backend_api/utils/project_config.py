"""
Deployment Module Configuration
Configuration for deployment map management.
"""
import os
import re
import logging
from pathlib import Path

logger = logging.getLogger(__name__)


class SecurityError(Exception):
    """Raised when a security violation is detected"""
    pass


def sanitize_project_key(project_key: str) -> str:
    """
    Sanitize a project key to prevent path traversal attacks.
    
    Args:
        project_key: Raw project key input
        
    Returns:
        Sanitized project key safe for filesystem use
        
    Raises:
        SecurityError: If the key contains path traversal attempts
    """
    if not project_key:
        raise SecurityError("Project key cannot be empty")
    
    # Check for null bytes
    if '\x00' in project_key:
        raise SecurityError("Invalid characters in project key")
    
    # Check for path traversal patterns
    traversal_patterns = [
        r'\.\.',           # Parent directory
        r'\./',            # Current directory reference
        r'/\.',            # Hidden files/dirs starting with dot
        r'^/',             # Absolute path
        r'^\\',            # Windows absolute path
        r'[<>:"|?*]',      # Windows reserved characters
        r'%[0-9a-fA-F]{2}', # URL encoded characters
    ]
    
    for pattern in traversal_patterns:
        if re.search(pattern, project_key):
            logger.warning(f"Path traversal attempt detected in project key: {project_key[:50]}")
            raise SecurityError("Invalid project key format")
    
    # Ensure key doesn't start with a dash (could be interpreted as command flag)
    if project_key.startswith('-'):
        raise SecurityError("Invalid project key format")
    
    # Only allow alphanumeric, dash, underscore. Reject anything else rather
    # than normalizing it: silently rewriting e.g. 'abc!' -> 'abc' would alias
    # two distinct keys onto the same project directory (collision).
    if not re.match(r'^[a-zA-Z0-9_-]+$', project_key):
        raise SecurityError("Invalid project key format")

    return project_key


def validate_job_id(job_id: str) -> str:
    """Validate a job_id before it is used to build a filesystem path.

    Job IDs are generated as collect_*/job_*/stream_*/poll_* — strictly
    ``[A-Za-z0-9_-]``. Rejects '/', '\\', '..', null bytes, etc. Defense in depth
    alongside Flask's <string> URL converter, and consistent with how
    collection_ids are validated in tweet_storage.
    """
    if not job_id or not re.fullmatch(r'[A-Za-z0-9_-]+', job_id):
        raise SecurityError("Invalid job_id format")
    return job_id


def get_projects_base_dir() -> Path:
    """
    Get the base directory for projects storage.
    Configurable via TWEETMAPPER_PROJECTS_DIR environment variable.
    Falls back to {project_root}/data/projects if not set.
    
    Returns:
        Path object to projects base directory
    """
    # Check environment variable first
    env_dir = os.getenv('TWEETMAPPER_PROJECTS_DIR')
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    
    # Fallback: derive from project root (assuming this file is in backend_api/utils/)
    # Go up to project root: backend_api/utils -> backend_api -> project_root
    project_root = Path(__file__).resolve().parents[2]
    default_dir = project_root / 'data' / 'projects'
    
    # Ensure the directory exists
    default_dir.mkdir(parents=True, exist_ok=True)
    
    return default_dir


def get_project_dir(project_key: str) -> Path:
    """
    Get the directory path for a specific project.
    Includes path traversal protection.
    
    Args:
        project_key: Unique project identifier/key
        
    Returns:
        Path object to project directory
        
    Raises:
        SecurityError: If project_key contains path traversal attempts
    """
    # Sanitize the project key first
    safe_key = sanitize_project_key(project_key)
    # Export handlers temporarily read a frozen, server-created capture. This
    # mapping lives only in the request context and is never client supplied.
    from flask import g, has_request_context
    if has_request_context():
        snapshot=getattr(g,'project_snapshot_paths',{}).get(safe_key)
        if snapshot is not None:
            return Path(snapshot)
    
    base_dir = get_projects_base_dir()
    project_path = (base_dir / safe_key).resolve()
    
    # Double-check the resolved path is still within base_dir
    # This catches any edge cases not caught by sanitization
    try:
        project_path.relative_to(base_dir.resolve())
    except ValueError:
        logger.error(f"Path traversal blocked: {project_path} is outside {base_dir}")
        raise SecurityError("Invalid project path")
    
    return project_path


def validate_filename(filename: str) -> str:
    """
    Validate and sanitize a filename for safe filesystem use.
    
    Args:
        filename: Raw filename input
        
    Returns:
        Sanitized filename
        
    Raises:
        SecurityError: If filename is invalid or malicious
    """
    if not filename:
        raise SecurityError("Filename cannot be empty")
    
    # Check for null bytes
    if '\x00' in filename:
        raise SecurityError("Invalid characters in filename")
    
    # Check for path separators
    if '/' in filename or '\\' in filename:
        # Extract just the filename portion
        filename = filename.replace('\\', '/').split('/')[-1]
    
    # Check for parent directory references
    if '..' in filename:
        raise SecurityError("Invalid filename")
    
    # Remove leading dots (hidden files)
    while filename.startswith('.'):
        filename = filename[1:]
    
    if not filename:
        raise SecurityError("Invalid filename")
    
    return filename


# DeploymentConfig class removed - not used in new architecture
# Map settings are handled directly in MapService.generate_map()
