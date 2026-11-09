"""
Domains API routes
"""
from flask import Blueprint, request, jsonify
from werkzeug.utils import secure_filename
from backend_api.services import domain_service
from backend_api.config import Config
from backend_api.utils.error_handler import handle_api_error
import logging
import os
import tempfile
from contextlib import nullcontext
from backend_api.services.control_store import require_project_write

logger = logging.getLogger(__name__)

bp = Blueprint('domains', __name__)


@bp.route('/upload', methods=['POST'])
def upload():
    """Upload KMZ/KML files"""
    try:
        if 'file' not in request.files:
            return jsonify({
                'success': False,
                'error': 'No file provided'
            }), 400
        
        file = request.files['file']
        project_key = request.form.get('project_key')
        
        if file.filename == '':
            return jsonify({
                'success': False,
                'error': 'No file selected'
            }), 400
        
        # Sanitize filename to prevent path traversal attacks
        original_filename = file.filename
        filename = secure_filename(file.filename)
        
        # If filename was sanitized (different from original), log it
        if filename != original_filename:
            logger.warning(f"Filename sanitized: '{original_filename}' -> '{filename}'")
        
        # Reject if filename becomes empty after sanitization
        if not filename:
            return jsonify({
                'success': False,
                'error': 'Invalid filename (sanitized to empty)'
            }), 400
        
        if project_key:
            from backend_api.utils.project_config import get_project_dir
            project_dir = get_project_dir(project_key)
            if not (project_dir / 'manifest.json').is_file():
                raise FileNotFoundError('Project not found')
        # Parse in an isolated request directory. Failed replacements must not
        # overwrite an existing project's uploaded evidence or another request.
        os.makedirs(Config.UPLOAD_FOLDER, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=Config.UPLOAD_FOLDER, prefix='domain-')
        file_path = os.path.join(temporary.name, filename)
        
        try:
            file.save(file_path)
            with require_project_write(project_key, resource='domain') if project_key else nullcontext():
                result = domain_service.DomainService.upload_file(file_path, project_key)
            return jsonify(result)
        except Exception as upload_error:
            # File processing errors are validation errors (400), not server errors (500)
            error_msg = str(upload_error)
            # Common validation errors that should be 400
            if any(phrase in error_msg.lower() for phrase in [
                'unsupported file type',
                'could not extract',
                'invalid',
                'not a valid',
                'corrupt',
                'empty',
                'no features'
            ]):
                return jsonify({
                    'success': False,
                    'error': f'Failed to upload file: {error_msg}'
                }), 400
            raise  # Re-raise other errors to be handled by outer except
        finally:
            temporary.cleanup()
        
    except Exception as e:
        response, status = handle_api_error(e, "upload domain file")
        return jsonify(response), status


@bp.route('/save-layers', methods=['POST'])
def save_layers():
    """Save selected layers"""
    try:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({
                'success': False,
                'error': 'Invalid JSON payload'
            }), 400

        selected = data.get('selected', {'type': 'FeatureCollection', 'features': []})
        selected_layer_keys = data.get('selected_layer_keys', [])
        project_key = data.get('project_key')
        
        with require_project_write(project_key, resource='domain') if project_key else nullcontext():
            result = domain_service.DomainService.save_layers(
                selected, selected_layer_keys, project_key
            )
        
        return jsonify(result)
        
    except Exception as e:
        response, status = handle_api_error(e, "save layers")
        return jsonify(response), status


@bp.route('/export', methods=['POST'])
def export():
    """Export domain"""
    try:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({
                'success': False,
                'error': 'Invalid JSON payload'
            }), 400

        geojson = data.get('geojson') or data.get('selected')
        collection_config = data.get('collection_config')
        project_key = data.get('project_key')
        
        if not geojson:
            return jsonify({
                'success': False,
                'error': 'No domain data to export'
            }), 400
        
        with require_project_write(project_key, resource='domain', payload={'action': 'execute'}) if project_key else nullcontext():
            result = domain_service.DomainService.export_domain(
                geojson, collection_config, project_key
            )
        
        return jsonify(result)
        
    except Exception as e:
        response, status = handle_api_error(e, "export domain")
        return jsonify(response), status


@bp.route('/projects/<project_key>/domain', methods=['GET'])
def get_project_domain(project_key: str):
    """Get active domain for a project"""
    try:
        domain = domain_service.DomainService.get_domain(project_key)
        
        if not domain:
            return jsonify({
                'success': False,
                'error': 'No domain found'
            }), 404
        
        return jsonify({
            'success': True,
            'domain': domain
        })
        
    except Exception as e:
        response, status = handle_api_error(e, "get domain")
        return jsonify(response), status


@bp.route('/projects/<project_key>/domain', methods=['POST'])
def set_project_domain(project_key: str):
    """Set active domain for a project"""
    try:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({
                'success': False,
                'error': 'Invalid JSON payload'
            }), 400

        with require_project_write(project_key, resource='domain', payload={'action': 'draft'}):
            result = domain_service.DomainService.set_domain(project_key, data, require_execution_record=True)
        
        return jsonify(result)
        
    except Exception as e:
        response, status = handle_api_error(e, "set domain")
        return jsonify(response), status
