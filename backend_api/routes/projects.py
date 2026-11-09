"""
Projects API routes
"""
from flask import Blueprint, request, jsonify
from backend_api.services import project_service
from backend_api.utils.error_handler import handle_api_error
from backend_api.utils.project_config import SecurityError
from backend_api.extensions import limiter
import logging

logger = logging.getLogger(__name__)

bp = Blueprint('projects', __name__)


@bp.route('', methods=['GET'])
@limiter.limit("60 per minute")  # List operations
def list_projects():
    """List all projects"""
    try:
        projects = project_service.ProjectService.list_projects()
        from backend_api.services.control_store import project_summaries
        controls = project_summaries([project['key'] for project in projects])
        for project in projects:
            project.update(controls[project['key']])
        return jsonify({
            'success': True,
            'projects': projects
        })
    except Exception as e:
        response, status = handle_api_error(e, "list projects")
        return jsonify(response), status


@bp.route('', methods=['POST'])
@limiter.limit("10 per minute")  # Prevent project spam
def create_project():
    """Create a new project"""
    try:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({
                'success': False,
                'error': 'Invalid JSON payload'
            }), 400
        name = data.get('name')
        description = data.get('description')
        
        if not name:
            return jsonify({
                'success': False,
                'error': 'Project name is required'
            }), 400
        
        project = project_service.ProjectService.create_project(name, description)
        from backend_api.services.control_store import register_project
        project['team'] = register_project(project['key'])
        project.update(owner_id=project['team']['owner_id'],can_edit_shared=True,revision=project['team']['revision'])
        return jsonify({
            'success': True,
            'project': project
        }), 201
        
    except Exception as e:
        response, status = handle_api_error(e, "create project")
        return jsonify(response), status


@bp.route('/<project_key>', methods=['GET'])
def get_project(project_key: str):
    """Get project details"""
    try:
        project = project_service.ProjectService.get_project(project_key)
        
        if not project:
            return jsonify({
                'success': False,
                'error': 'Project not found'
            }), 404
        from backend_api.services.control_store import project_summaries
        project.update(project_summaries([project_key])[project_key])
        
        return jsonify({
            'success': True,
            'project': project
        })
        
    except SecurityError:
        return jsonify({'success': False, 'error': 'Invalid project key'}), 400
    except Exception as e:
        response, status = handle_api_error(e, "get project")
        return jsonify(response), status


@bp.route('/<project_key>', methods=['PUT'])
def update_project(project_key: str):
    """Update project"""
    try:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({
                'success': False,
                'error': 'Invalid JSON payload'
            }), 400
        from backend_api.services.control_store import require_project_write
        with require_project_write(project_key, resource='project_metadata', payload=data):
            project = project_service.ProjectService.update_project(project_key, data)
        
        return jsonify({
            'success': True,
            'project': project
        })
        
    except SecurityError:
        return jsonify({'success': False, 'error': 'Invalid project key'}), 400
    except Exception as e:
        response, status = handle_api_error(e, "update project")
        return jsonify(response), status


@bp.route('/<project_key>', methods=['DELETE'])
def delete_project(project_key: str):
    """Delete project"""
    try:
        delete_files = request.args.get('delete_files', 'true').lower() == 'true'
        from backend_api.services.control_store import require_project_write, artifact_is_pinned
        if artifact_is_pinned(project_key, reason='export'):
            return jsonify(success=False, error='Project evidence is pinned by an active export'), 409
        with require_project_write(project_key, resource='delete') as control:
            success = project_service.ProjectService.delete_project(project_key, delete_files)
        
        if not success:
            return jsonify({
                'success': False,
                'error': 'Project not found'
            }), 404
        
        return jsonify({
            'success': True,
            'message': 'Project deleted successfully'
        })

    except project_service.ProjectDeletionBlockedError as e:
        # Active jobs / live streaming session — refuse rather than corrupt state.
        return jsonify({'success': False, 'error': str(e)}), 409
    except SecurityError:
        return jsonify({'success': False, 'error': 'Invalid project key'}), 400
    except Exception as e:
        response, status = handle_api_error(e, "delete project")
        return jsonify(response), status

