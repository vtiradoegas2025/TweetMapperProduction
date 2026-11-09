"""
Backend API Utilities Package

Provides:
- project_config: Project directory management with path traversal protection
- error_handler: Safe error handling that doesn't leak sensitive info
- geospatial_file_handler: KMZ/KML/GeoJSON file processing
- kml_parser: KML/KMZ parsing with style extraction
- spc_color_mapping: SPC outlook color mappings
- spc_metadata_extractor: Extract hazard metadata from SPC placemarks
"""

from .project_config import (
    get_project_dir,
    get_projects_base_dir,
    sanitize_project_key,
    validate_filename,
    SecurityError
)

from .error_handler import (
    sanitize_error_message,
    safe_error_response,
    handle_api_error
)

__all__ = [
    'get_project_dir',
    'get_projects_base_dir',
    'sanitize_project_key',
    'validate_filename',
    'SecurityError',
    'sanitize_error_message',
    'safe_error_response',
    'handle_api_error',
]
