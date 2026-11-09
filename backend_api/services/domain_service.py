"""
Domain Service
Wraps domain management logic from legacy web_editor_ui.py
"""
import os
import json
import logging
from pathlib import Path
from datetime import datetime, timezone
from copy import deepcopy
from typing import Dict, List, Optional, Any

# Import from utils
from backend_api.utils.geospatial_file_handler import (
    handle_geospatial_zip,
    handle_kmz_kml,
    handle_geojson,
)
from backend_api.utils.project_config import SecurityError, get_project_dir
from backend_api.utils.geojson_limits import validate_domain_geojson
from backend_api.services.tweet_storage import file_lock, atomic_json_write

logger = logging.getLogger(__name__)


class DomainService:
    """Service for managing domains"""

    @staticmethod
    def domain_has_execution(domain: Any) -> bool:
        if not isinstance(domain, dict):
            return False
        marker = domain.get('executed_at')
        geojson = domain.get('geojson')
        if not isinstance(marker, str) or not marker.strip():
            return False
        try:
            datetime.fromisoformat(marker.replace('Z', '+00:00'))
        except ValueError:
            return False
        return bool(isinstance(geojson, dict) and geojson.get('type') == 'FeatureCollection'
                    and isinstance(geojson.get('features'), list) and geojson['features'])

    @staticmethod
    def _same_geometry(first: Any, second: Any) -> bool:
        def geometries(value):
            if not isinstance(value, dict):
                return None
            features = value.get('features')
            if not isinstance(features, list):
                return None
            if any(not isinstance(feature, dict) for feature in features):
                return None
            return sorted(json.dumps(feature.get('geometry'), sort_keys=True) for feature in features)
        first_parts = geometries(first)
        return first_parts is not None and first_parts == geometries(second)

    @staticmethod
    def _selection_in_full(selected: Dict[str, Any], full: Any) -> bool:
        if not isinstance(full, dict) or not isinstance(full.get('features'), list):
            return False
        if any(not isinstance(feature, dict) for feature in full['features']):
            return False
        geometries = {json.dumps(feature.get('geometry'), sort_keys=True) for feature in full['features']}
        return all(json.dumps(feature.get('geometry'), sort_keys=True) in geometries for feature in selected['features'])

    @staticmethod
    def _existing_project(project_key: str) -> Path:
        directory = get_project_dir(project_key)
        if not (directory / 'manifest.json').is_file():
            raise FileNotFoundError('Project not found')
        return directory

    @staticmethod
    def _validate_collection_config(config: Any) -> Dict[str, Any]:
        if config is None:
            return {}
        if not isinstance(config, dict):
            raise ValueError('collection_config must be an object')
        result = deepcopy(config)
        if 'mode' in result and result['mode'] not in ('realtime', 'archive'):
            raise ValueError('Collection mode must be realtime or archive')
        times = {}
        for name in ('start_time', 'end_time'):
            value = result.get(name)
            if value in (None, ''):
                continue
            if not isinstance(value, str):
                raise ValueError(f'{name} must be an ISO datetime')
            try:
                parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
                times[name] = parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
            except ValueError as exc:
                raise ValueError(f'{name} must be an ISO datetime') from exc
        if len(times) == 2 and times['end_time'] <= times['start_time']:
            raise ValueError('end_time must be after start_time')
        if 'archive_window_days' in result:
            days = result['archive_window_days']
            if isinstance(days, bool) or not isinstance(days, int) or days < 1:
                raise ValueError('archive_window_days must be a positive integer')
        return result

    @staticmethod
    def _read_selection(path: Path) -> Dict[str, Any]:
        try:
            value = json.loads(path.read_text())
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _update_manifest_domain(project_dir: Path, domain_geojson: Dict[str, Any],
                                executed_at: Optional[str] = None,
                                loaded_filename: Optional[str] = None) -> None:
        """
        Persist domain summary fields into manifest.json when available.

        IMPORTANT: The caller must hold file_lock(project_dir) to prevent
        concurrent manifest reads/writes from racing.
        """
        manifest_path = project_dir / 'manifest.json'
        if not manifest_path.exists():
            return

        try:
            with open(manifest_path, 'r') as f:
                manifest = json.load(f)

            features = domain_geojson.get('features', []) if isinstance(domain_geojson, dict) else []
            feature_count = len(features) if isinstance(features, list) else 0
            manifest['domain'] = {
                'active': feature_count > 0,
                'feature_count': feature_count,
                'executed_at': executed_at,
                'loaded_filename': loaded_filename,
            }
            manifest['updated_at'] = datetime.now().isoformat()

            atomic_json_write(manifest_path, manifest)
        except Exception as e:
            logger.error(f"Could not update manifest domain metadata: {e}")

    @staticmethod
    def _append_manifest_export(project_dir: Path, export_entry: Dict[str, Any]) -> None:
        """
        Append an export record into manifest.json when available.

        IMPORTANT: The caller must hold file_lock(project_dir) to prevent
        concurrent manifest reads/writes from racing.
        """
        manifest_path = project_dir / 'manifest.json'
        if not manifest_path.exists():
            return

        try:
            with open(manifest_path, 'r') as f:
                manifest = json.load(f)

            exports = manifest.get('exports')
            if not isinstance(exports, list):
                exports = []
            exports.append(export_entry)
            manifest['exports'] = exports
            manifest['updated_at'] = datetime.now().isoformat()

            atomic_json_write(manifest_path, manifest)
        except Exception as e:
            logger.error(f"Could not append manifest export entry: {e}")
    
    @staticmethod
    def upload_file(file_path: str, project_key: Optional[str] = None) -> Dict[str, Any]:
        """
        Upload and process a geospatial file.
        Wraps /upload route logic from web_editor_ui.py
        Note: file_path should be the path to an already-saved file
        """
        try:
            filename = os.path.basename(file_path)
            
            # Determine if we should move the file to project directory
            if project_key:
                project_dir = DomainService._existing_project(project_key)
                domain_files_dir = project_dir / 'domain_files'
                saved_path = domain_files_dir / filename
            else:
                saved_path = Path(file_path)
            
            # Process file based on extension
            geojson_data = None
            
            if filename.lower().endswith('.zip'):
                result = handle_geospatial_zip(file_path)
                if isinstance(result, tuple):
                    geojson_data, error = result
                    if error:
                        raise ValueError(error)
            elif filename.lower().endswith(('.kml', '.kmz')):
                result = handle_kmz_kml(file_path)
                if isinstance(result, tuple):
                    geojson_data, error = result
                    if error:
                        raise ValueError(error)
            elif filename.lower().endswith(('.geojson', '.json')):
                result = handle_geojson(file_path)
                if isinstance(result, tuple):
                    geojson_data, error = result
                    if error:
                        raise ValueError(error)
            else:
                raise ValueError('Unsupported file type')
            
            if not geojson_data:
                raise ValueError('Unable to parse file')

            # Bound the parsed GeoJSON (feature / coordinate / depth caps) at the
            # upload choke point, before it is returned to the client or persisted.
            validate_domain_geojson(geojson_data, context=filename)

            # Update manifest with uploaded file info
            if project_key:
                manifest_path = project_dir / 'manifest.json'
                if manifest_path.exists():
                    try:
                        # Hold the project lock across the read-modify-write so a
                        # concurrent collection finalize or GeoServer publish
                        # (which also mutate manifest.json under file_lock) can't
                        # clobber this update or be clobbered by it.
                        with file_lock(project_dir):
                            # Publish only successfully parsed/validated uploads.
                            # An invalid replacement must not destroy the prior file.
                            if Path(file_path).resolve() != saved_path.resolve():
                                import shutil
                                import tempfile
                                domain_files_dir.mkdir(parents=True, exist_ok=True)
                                fd, pending = tempfile.mkstemp(dir=domain_files_dir, prefix='.upload-')
                                try:
                                    with os.fdopen(fd, 'wb') as target, open(file_path, 'rb') as source:
                                        shutil.copyfileobj(source, target)
                                        target.flush()
                                        os.fsync(target.fileno())
                                    os.replace(pending, saved_path)
                                finally:
                                    if os.path.exists(pending):
                                        os.unlink(pending)
                            with open(manifest_path, 'r') as f:
                                manifest = json.load(f)

                            # Track uploaded domain files in manifest
                            if 'domain_files' not in manifest:
                                manifest['domain_files'] = []

                            # Add file if not already tracked
                            file_entry = {
                                'filename': filename,
                                'uploaded_at': datetime.now().isoformat(),
                            }

                            # Check if file already exists in list
                            existing = [f for f in manifest['domain_files'] if f.get('filename') == filename]
                            if not existing:
                                manifest['domain_files'].append(file_entry)
                            else:
                                existing[0].update(file_entry)

                            # Update timestamp
                            manifest['updated_at'] = datetime.now().isoformat()

                            atomic_json_write(manifest_path, manifest)

                    except Exception as e:
                        logger.warning(f"Could not update manifest with domain file: {e}")
                        raise
            
            return {
                'success': True,
                'geojson': geojson_data,
                'layer_name': filename,
                'file_path': str(saved_path) if project_key else None
            }
            
        except (ValueError, SecurityError, FileNotFoundError):
            raise
        except Exception as e:
            logger.error(f"Error uploading file: {e}")
            raise Exception(f"Failed to upload file: {e}")
    
    @staticmethod
    def save_layers(selected_geojson: Dict[str, Any], selected_layer_keys: List[str], 
                   project_key: Optional[str] = None) -> Dict[str, Any]:
        """
        Save selected layers.
        Wraps /save_layers route logic.
        """
        try:
            if not isinstance(selected_geojson, dict):
                raise ValueError('selected must be a GeoJSON object')

            if selected_geojson.get('type') != 'FeatureCollection':
                raise ValueError('GeoJSON must be a FeatureCollection')

            features = selected_geojson.get('features')
            if not isinstance(features, list):
                raise ValueError('GeoJSON features must be an array')

            count = len(features)
            
            # Validate we have features to save
            if count == 0:
                raise ValueError('No features to save. Please select at least one layer.')

            # Bound features/coordinates/depth before persisting the domain.
            validate_domain_geojson(selected_geojson, context='domain selection')

            # Store in project if project_key provided
            if project_key:
                saved = DomainService.set_domain(project_key, {
                    'geojson': selected_geojson,
                    'selected_layer_keys': selected_layer_keys,
                }, require_execution_record=True)
            
            return {
                'success': True,
                'count': count,
                'selected_layer_keys': selected_layer_keys,
                **({'domain': saved['domain']} if project_key else {}),
            }
            
        except (ValueError, SecurityError, FileNotFoundError):
            raise
        except Exception as e:
            logger.error(f"Error saving layers: {e}")
            raise Exception(f"Failed to save layers: {e}")
    
    @staticmethod
    def export_domain(geojson: Dict[str, Any], collection_config: Optional[Dict[str, Any]] = None,
                     project_key: Optional[str] = None) -> Dict[str, Any]:
        """
        Export domain with collection configuration.
        Wraps /export route logic.
        """
        try:
            if not isinstance(geojson, dict):
                raise ValueError('geojson must be an object')

            # Strengthen empty GeoJSON validation
            if not geojson:
                raise ValueError('No domain data to export')
            
            features = geojson.get('features')
            if not features or not isinstance(features, list) or len(features) == 0:
                raise ValueError('No domain features to export. Please select at least one layer.')

            # Bound features/coordinates/depth before exporting/persisting.
            validate_domain_geojson(geojson, context='domain export')
            collection_config = DomainService._validate_collection_config(collection_config)

            export_data = {
                'spatial_domain': geojson,
                'collection_config': collection_config or {}
            }
            
            # Save export data if project_key provided
            if project_key:
                project_dir = DomainService._existing_project(project_key)
                export_file = project_dir / 'domain_export.json'

                with file_lock(project_dir):
                    domain = DomainService._read_selection(project_dir / 'domain_selection.json')
                    if not DomainService._same_geometry(domain.get('geojson'), geojson):
                        domain['full_geojson'] = deepcopy(geojson)
                        domain['selected_layer_keys'] = []
                    domain['geojson'] = deepcopy(geojson)
                    domain['collection_config'] = collection_config
                    domain['executed_at'] = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
                    atomic_json_write(export_file, export_data)
                    atomic_json_write(project_dir / 'domain_selection.json', domain)
                    DomainService._update_manifest_domain(project_dir, geojson, domain['executed_at'], domain.get('loaded_filename'))

                    DomainService._append_manifest_export(
                        project_dir=project_dir,
                        export_entry={
                            'type': 'domain_export',
                            'created_at': datetime.now().isoformat(),
                            'feature_count': len(geojson.get('features', [])),
                        }
                    )
            
            return {
                'success': True,
                'message': f'Domain exported with {len(geojson.get("features", []))} features',
                'export_data': export_data,
                **({'domain': domain, 'executed_at': domain['executed_at']} if project_key else {}),
            }
            
        except (ValueError, SecurityError, FileNotFoundError):
            raise
        except Exception as e:
            logger.error(f"Error exporting domain: {e}")
            raise Exception(f"Failed to export domain: {e}")
    
    @staticmethod
    def get_domain(project_key: str) -> Optional[Dict[str, Any]]:
        """Get active domain for a project"""
        try:
            project_dir = get_project_dir(project_key)
            if not (project_dir / 'manifest.json').is_file():
                return None
            domain_file = project_dir / 'domain_selection.json'
            
            if domain_file.exists():
                with open(domain_file, 'r') as f:
                    domain_data = json.load(f)
                    # Ensure collection_config is included if present
                    return domain_data
            
            return None
            
        except Exception as e:
            logger.error(f"Error getting domain: {e}")
            return None
    
    @staticmethod
    def set_domain(project_key: str, domain_data: Dict[str, Any], *, require_execution_record: bool = False) -> Dict[str, Any]:
        """Set active domain for a project"""
        try:
            project_dir = DomainService._existing_project(project_key)
            domain_file = project_dir / 'domain_selection.json'

            if not isinstance(domain_data, dict):
                raise ValueError('Domain data must be an object')
            if require_execution_record and 'geojson' not in domain_data:
                raise ValueError('geojson is required to save a domain')
            # Internal import/test callers may restore an existing execution
            # marker. HTTP callers can only obtain one through export_domain.
            domain_to_save = {
                'geojson': deepcopy(domain_data.get('geojson', {'type': 'FeatureCollection', 'features': []})),
                'selected_layer_keys': domain_data.get('selected_layer_keys', []),
            }

            # Include collection_config if present
            if 'collection_config' in domain_data:
                domain_to_save['collection_config'] = DomainService._validate_collection_config(domain_data['collection_config'])

            # Include full_geojson (all layers) if present
            if 'full_geojson' in domain_data:
                domain_to_save['full_geojson'] = deepcopy(domain_data['full_geojson'])

            # Include loaded_filename if present
            if 'loaded_filename' in domain_data:
                if domain_data['loaded_filename'] is not None and not isinstance(domain_data['loaded_filename'], str):
                    raise ValueError('loaded_filename must be a string or null')
                domain_to_save['loaded_filename'] = domain_data['loaded_filename']

            # Include executed_at if present (locks the domain)
            if 'executed_at' in domain_data and not require_execution_record:
                domain_to_save['executed_at'] = domain_data['executed_at']

            # Bound the client-supplied geometry before persisting it (this is a
            # direct, client-controlled domain set — not a server-parsed upload).
            validate_domain_geojson(domain_to_save.get('geojson'), context='domain', allow_empty=True)
            if 'full_geojson' in domain_to_save:
                validate_domain_geojson(domain_to_save.get('full_geojson'), context='domain (all layers)', allow_empty=True)
                if not DomainService._selection_in_full(domain_to_save['geojson'], domain_to_save['full_geojson']):
                    raise ValueError('Selected domain geometry must be included in full_geojson')
            keys = domain_to_save['selected_layer_keys']
            if not isinstance(keys, list) or any(not isinstance(key, str) for key in keys):
                raise ValueError('selected_layer_keys must be an array of strings')

            with file_lock(project_dir):
                existing = DomainService._read_selection(domain_file)
                same_geometry = DomainService._same_geometry(existing.get('geojson'), domain_to_save['geojson'])
                if same_geometry and 'selected_layer_keys' not in domain_data:
                    domain_to_save['selected_layer_keys'] = existing.get('selected_layer_keys', [])
                for key in ('collection_config', 'full_geojson', 'loaded_filename'):
                    if key not in domain_to_save and key in existing:
                        domain_to_save[key] = existing[key]
                if 'full_geojson' in domain_to_save and not DomainService._selection_in_full(
                    domain_to_save['geojson'], domain_to_save['full_geojson']
                ):
                    domain_to_save['full_geojson'] = deepcopy(domain_to_save['geojson'])
                if same_geometry and DomainService.domain_has_execution(existing):
                    domain_to_save['executed_at'] = existing['executed_at']
                elif require_execution_record:
                    domain_to_save.pop('executed_at', None)
                if not domain_to_save['geojson']['features']:
                    domain_to_save.pop('executed_at', None)
                atomic_json_write(domain_file, domain_to_save)
                export_file = project_dir / 'domain_export.json'
                if DomainService.domain_has_execution(domain_to_save):
                    atomic_json_write(export_file, {
                        'spatial_domain': domain_to_save['geojson'],
                        'collection_config': domain_to_save.get('collection_config', {}),
                    })
                elif export_file.exists():
                    export_file.unlink()

                DomainService._update_manifest_domain(
                    project_dir=project_dir,
                    domain_geojson=domain_to_save.get('geojson', {}),
                    executed_at=domain_to_save.get('executed_at'),
                    loaded_filename=domain_to_save.get('loaded_filename'),
                )

            return {
                'success': True,
                'message': 'Domain set successfully',
                'domain': domain_to_save,
            }

        except (ValueError, SecurityError, FileNotFoundError):
            raise
        except Exception as e:
            logger.error(f"Error setting domain: {e}")
            raise Exception(f"Failed to set domain: {e}")
