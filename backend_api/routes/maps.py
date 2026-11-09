"""
Maps API routes
"""
from flask import Blueprint, request, jsonify
from backend_api.services import map_service
from backend_api.extensions import limiter
from backend_api.utils.error_handler import handle_api_error
import logging

logger = logging.getLogger(__name__)

bp = Blueprint('maps', __name__)


@bp.route('/generate', methods=['POST'])
@limiter.limit("20 per minute")  # CPU-intensive operation
def generate_map():
    """
    Generate deployment map.
    
    Request body:
        - project_key: str (required)
        - domain_geojson: dict (optional domain layer)
        - tweets: list (optional, if omitted loads from storage)
        - layer_config: dict (legacy, use display_filters)
        - display_filters: dict (optional display-time filters)
        - basemap: str (default 'OpenStreetMap')
        - center: [lat, lon] (optional)
        - zoom: int (default 8)
        - collection_id: str (optional, specific collection)
        - tweet_type: 'raw' or 'filtered' (default 'filtered')
    """
    try:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({
                'success': False,
                'error': 'Invalid JSON payload'
            }), 400

        project_key = data.get('project_key')
        domain_geojson = data.get('domain_geojson')
        tweets = data.get('tweets')  # None if not provided (loads from storage)
        layer_config = data.get('layer_config', {})
        display_filters = data.get('display_filters')
        basemap = data.get('basemap', 'OpenStreetMap')
        center = data.get('center')
        zoom = data.get('zoom', 8)
        collection_id = data.get('collection_id')
        tweet_type = data.get('tweet_type', 'filtered')
        
        if not project_key:
            return jsonify({
                'success': False,
                'error': 'Project key is required'
            }), 400
        
        # Convert empty list to None to trigger storage load
        if tweets is not None and len(tweets) == 0:
            tweets = None
        
        map_data = map_service.MapService.generate_map(
            project_key=project_key,
            domain_geojson=domain_geojson,
            tweets=tweets,
            layer_config=layer_config,
            display_filters=display_filters,
            basemap=basemap,
            center=center,
            zoom=zoom,
            collection_id=collection_id,
            tweet_type=tweet_type
        )
        
        return jsonify({
            'success': True,
            'map': map_data
        })
        
    except Exception as e:
        response, status = handle_api_error(e, "generate map")
        return jsonify(response), status


@bp.route('/<map_id>', methods=['GET'])
def get_map(map_id: str):
    """Get map data"""
    try:
        project_key = request.args.get('project_key')
        
        map_data = map_service.MapService.get_map(map_id, project_key)
        
        if not map_data:
            return jsonify({
                'success': False,
                'error': 'Map not found'
            }), 404
        
        return jsonify({
            'success': True,
            'map': map_data
        })
        
    except Exception as e:
        response, status = handle_api_error(e, "get map")
        return jsonify(response), status


@bp.route('/<map_id>', methods=['PUT'])
@limiter.limit("30 per minute")
def update_map(map_id: str):
    """Compatibility endpoint for partially updating persisted map state."""
    try:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({
                'success': False,
                'error': 'Invalid JSON payload'
            }), 400

        project_key = data.get('project_key')

        if not project_key:
            return jsonify({
                'success': False,
                'error': 'Project key is required'
            }), 400

        result = map_service.MapService.save_state(
            project_key=project_key,
            center=data.get('center'),
            zoom=data.get('zoom'),
            basemap=data.get('basemap'),
            display_filters=data.get('display_filters'),
            collection_id=data.get('collection_id'),
            tweet_type=data.get('tweet_type'),
            domain_visible=data.get('domain_visible'),
            tweets_visible=data.get('tweets_visible'),
        )
        result['map_id'] = map_id
        return jsonify(result)
        
    except Exception as e:
        response, status = handle_api_error(e, "update map")
        return jsonify(response), status


@bp.route('/save-state', methods=['POST'])
@limiter.limit("30 per minute")
def save_map_state():
    """
    Save current map state (view settings, filters) without regenerating.
    This is what gets used for exports.
    
    Request body:
        - project_key: str (required)
        - center: [lat, lon]
        - zoom: int
        - basemap: str
        - display_filters: dict
        - collection_id: str
        - tweet_type: str
        - domain_visible: bool
        - tweets_visible: bool
    """
    try:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({
                'success': False,
                'error': 'Invalid JSON payload'
            }), 400

        project_key = data.get('project_key')
        
        if not project_key:
            return jsonify({
                'success': False,
                'error': 'Project key is required'
            }), 400
        
        result = map_service.MapService.save_state(
            project_key=project_key,
            center=data.get('center'),
            zoom=data.get('zoom'),
            basemap=data.get('basemap'),
            display_filters=data.get('display_filters'),
            collection_id=data.get('collection_id'),
            tweet_type=data.get('tweet_type'),
            domain_visible=data.get('domain_visible'),
            tweets_visible=data.get('tweets_visible'),
        )
        
        return jsonify(result)
        
    except Exception as e:
        response, status = handle_api_error(e, "save map state")
        return jsonify(response), status


@bp.route('/state/<project_key>', methods=['GET'])
def get_map_state(project_key: str):
    """
    Get saved map state for a project.
    Used to check if there are unsaved changes.
    """
    try:
        result = map_service.MapService.get_saved_state(project_key)
        
        if not result:
            return jsonify({
                'success': True,
                'state': None,
                'message': 'No saved map state found'
            })
        
        return jsonify({
            'success': True,
            'state': result
        })
        
    except Exception as e:
        response, status = handle_api_error(e, "get map state")
        return jsonify(response), status


@bp.route('/<map_id>/annotations', methods=['POST'])
def add_annotation(map_id: str):
    """Add annotation to map"""
    try:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({
                'success': False,
                'error': 'Invalid JSON payload'
            }), 400

        project_key = data.get('project_key')
        
        if not project_key:
            return jsonify({
                'success': False,
                'error': 'Project key is required'
            }), 400
        
        from backend_api.services.control_store import require_project_write
        with require_project_write(project_key, resource='image_annotations') as control:
            data.update(created_by=control.actor.id,created_by_name=control.actor.name)
            result = map_service.MapService.add_annotation(project_key, data)
        
        return jsonify(result)
        
    except Exception as e:
        response, status = handle_api_error(e, "add annotation")
        return jsonify(response), status


@bp.route('/annotations/<project_key>', methods=['GET'])
@limiter.limit("120 per minute")
def get_vector_annotations(project_key: str):
    """Get the project's user-drawn vector annotations (GeoJSON FeatureCollection)."""
    try:
        fc = map_service.MapService.get_vector_annotations(project_key)
        return jsonify({'success': True, 'annotations': fc})
    except Exception as e:
        response, status = handle_api_error(e, "get vector annotations")
        return jsonify(response), status


@bp.route('/annotations/<project_key>', methods=['PUT'])
@limiter.limit("60 per minute")
def save_vector_annotations(project_key: str):
    """Replace the project's vector annotations with the posted FeatureCollection."""
    try:
        data = request.get_json(silent=True) or {}
        fc = data.get('annotations') if isinstance(data, dict) else None
        if fc is None:
            return jsonify({'success': False, 'error': 'annotations FeatureCollection is required'}), 400
        from backend_api.services.control_store import save_legacy_annotations
        saved = save_legacy_annotations(project_key, fc)
        return jsonify({'success': True, 'annotations': saved})
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        response, status = handle_api_error(e, "save vector annotations")
        return jsonify(response), status
