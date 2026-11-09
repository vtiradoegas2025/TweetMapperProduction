"""
Export API routes
"""
from flask import Blueprint, request, jsonify, Response, send_file, current_app
from werkzeug.wsgi import ClosingIterator
import logging
import json
import os
import tempfile
import zipfile
import io
import hashlib
from datetime import datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr
from werkzeug.utils import secure_filename

# Import from backend_services
try:
    from backend_services.geoserver.export_service import GeoServerExportService
except ImportError as e:
    logger = logging.getLogger(__name__)
    logger.warning(f"Could not import GeoServer export service: {e}")
    GeoServerExportService = None

from backend_api.extensions import limiter
from backend_api.utils.error_handler import handle_api_error
from backend_api.services.audit_log_service import AuditLogService
from backend_api.services.export_snapshot import consistent_export

logger = logging.getLogger(__name__)

bp = Blueprint('export', __name__)


def _xml_text(value: Any) -> str:
    """Escape text for safe XML element content."""
    return escape("" if value is None else str(value))


def _safe_download_name(value: Any, fallback: str = "export") -> str:
    """Sanitize user-supplied file names for Content-Disposition headers."""
    safe = secure_filename(str(value or "").strip())
    return safe or fallback


def _parse_json_payload():
    """
    Parse request JSON body safely.
    Returns (data, error_response). If error_response is not None, return it from the route.
    """
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return None, (jsonify({'success': False, 'error': 'Invalid JSON payload'}), 400)
    return data, None


def _json_compact(payload: Any) -> str:
    """Serialize JSON without pretty-print whitespace for smaller payloads."""
    return json.dumps(payload, ensure_ascii=False, separators=(',', ':'))


def _kml_coord_string(coords: Any) -> str:
    if not isinstance(coords, list):
        return ''
    parts = []
    for coord in coords:
        if isinstance(coord, list) and len(coord) >= 2:
            parts.append(f'{coord[0]},{coord[1]},0')
    return ' '.join(parts)


def _append_kml_polygon(kml_parts: list, coords: Any) -> bool:
    if not isinstance(coords, list):
        return False
    outer_ring = coords[0] if coords else []
    outer = _kml_coord_string(outer_ring)
    if not outer:
        return False
    kml_parts.append('<Polygon>')
    kml_parts.append('<outerBoundaryIs>')
    kml_parts.append('<LinearRing>')
    kml_parts.append(f'<coordinates>{outer}</coordinates>')
    kml_parts.append('</LinearRing>')
    kml_parts.append('</outerBoundaryIs>')
    for inner_ring in coords[1:]:
        inner = _kml_coord_string(inner_ring)
        if not inner:
            continue
        kml_parts.append('<innerBoundaryIs>')
        kml_parts.append('<LinearRing>')
        kml_parts.append(f'<coordinates>{inner}</coordinates>')
        kml_parts.append('</LinearRing>')
        kml_parts.append('</innerBoundaryIs>')
    kml_parts.append('</Polygon>')
    return True


def _append_kml_geometry(kml_parts: list, geometry: dict) -> bool:
    geom_type = geometry.get('type', '')
    coords = geometry.get('coordinates', [])

    if geom_type == 'Point':
        if not (isinstance(coords, list) and len(coords) >= 2):
            return False
        kml_parts.append('<Point>')
        kml_parts.append(f'<coordinates>{coords[0]},{coords[1]},0</coordinates>')
        kml_parts.append('</Point>')
        return True

    if geom_type == 'LineString':
        coord_str = _kml_coord_string(coords)
        if not coord_str:
            return False
        kml_parts.append('<LineString>')
        kml_parts.append(f'<coordinates>{coord_str}</coordinates>')
        kml_parts.append('</LineString>')
        return True

    if geom_type == 'Polygon':
        return _append_kml_polygon(kml_parts, coords)

    if geom_type in {'MultiPoint', 'MultiLineString', 'MultiPolygon', 'GeometryCollection'}:
        children = geometry.get('geometries') if geom_type == 'GeometryCollection' else []
        if geom_type == 'MultiPoint':
            children = [{'type': 'Point', 'coordinates': c} for c in coords]
        elif geom_type == 'MultiLineString':
            children = [{'type': 'LineString', 'coordinates': c} for c in coords]
        elif geom_type == 'MultiPolygon':
            children = [{'type': 'Polygon', 'coordinates': c} for c in coords]

        wrote = False
        kml_parts.append('<MultiGeometry>')
        for child in children or []:
            if isinstance(child, dict):
                wrote = _append_kml_geometry(kml_parts, child) or wrote
        kml_parts.append('</MultiGeometry>')
        return wrote

    return False


def _parse_bool_query(param_name: str, default: bool = False) -> bool:
    raw = request.args.get(param_name)
    if raw is None:
        return default
    return raw.strip().lower() in {'1', 'true', 'yes', 'on'}


def _parse_log_window_params():
    """Parse and validate since/until/errors_only query params for log exports."""
    since = request.args.get('since')
    until = request.args.get('until')
    errors_only = _parse_bool_query('errors_only', default=False)

    if since and AuditLogService.parse_timestamp(since) is None:
        return None, None, None, (
            jsonify({'success': False, 'error': 'Invalid since timestamp. Use ISO-8601 format.'}),
            400,
        )
    if until and AuditLogService.parse_timestamp(until) is None:
        return None, None, None, (
            jsonify({'success': False, 'error': 'Invalid until timestamp. Use ISO-8601 format.'}),
            400,
        )

    return since, until, errors_only, None


def geojson_to_kml(geojson_data: dict, name: str = "TweetMapper Export") -> str:
    """
    Convert GeoJSON FeatureCollection to KML format.
    
    Args:
        geojson_data: GeoJSON FeatureCollection dictionary
        name: Name for the KML document
        
    Returns:
        KML string
    """
    features = geojson_data.get('features', [])
    
    kml_parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<kml xmlns="http://www.opengis.net/kml/2.2">',
        '<Document>',
        f'<name>{_xml_text(name)}</name>',
        f'<description>Exported from TweetMapper on {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}</description>',
    ]
    
    # Add styles
    kml_parts.append('''
<Style id="defaultStyle">
  <LineStyle>
    <color>ff0000ff</color>
    <width>2</width>
  </LineStyle>
  <PolyStyle>
    <color>4d0000ff</color>
  </PolyStyle>
</Style>
<Style id="pointStyle">
  <IconStyle>
    <scale>1.0</scale>
    <Icon>
      <href>http://maps.google.com/mapfiles/kml/pushpin/red-pushpin.png</href>
    </Icon>
  </IconStyle>
</Style>
''')
    
    for i, feature in enumerate(features):
        geometry = feature.get('geometry', {})
        properties = feature.get('properties', {})
        geom_type = geometry.get('type', '')
        
        # Get feature name and description
        feat_name = _xml_text(properties.get('name', f'Feature {i + 1}'))
        feat_desc = _xml_text(properties.get('description', ''))
        
        # Add extended data from properties
        extended_data = []
        for key, value in properties.items():
            if key not in ['name', 'description'] and value is not None:
                safe_key_attr = quoteattr(str(key))
                safe_value = _xml_text(value)
                extended_data.append(f'<Data name={safe_key_attr}><value>{safe_value}</value></Data>')
        
        kml_parts.append('<Placemark>')
        kml_parts.append(f'<name>{feat_name}</name>')
        if feat_desc:
            kml_parts.append(f'<description>{feat_desc}</description>')
        
        if extended_data:
            kml_parts.append('<ExtendedData>')
            kml_parts.extend(extended_data)
            kml_parts.append('</ExtendedData>')
        
        # Handle different geometry types, including valid GeoJSON multi-part
        # geometries. Unsupported or malformed geometries are marked explicitly
        # instead of being emitted as silent empty Placemarks.
        if geom_type in {'Point', 'MultiPoint'}:
            kml_parts.append('<styleUrl>#pointStyle</styleUrl>')
        else:
            kml_parts.append('<styleUrl>#defaultStyle</styleUrl>')
        if not _append_kml_geometry(kml_parts, geometry):
            kml_parts.append('<description>Unsupported or malformed geometry was not exported.</description>')
        
        kml_parts.append('</Placemark>')
    
    kml_parts.append('</Document>')
    kml_parts.append('</kml>')
    
    return '\n'.join(kml_parts)


@bp.route('/geojson', methods=['POST'])
def export_geojson():
    """Export map to GeoJSON"""
    try:
        data, error_response = _parse_json_payload()
        if error_response:
            return error_response

        geojson_data = data.get('geojson')
        filename = _safe_download_name(data.get('filename'), 'export')
        download = data.get('download', False)
        
        if not isinstance(geojson_data, dict):
            return jsonify({
                'success': False,
                'error': 'GeoJSON data is required'
            }), 400
        
        if download:
            # Return as downloadable file
            geojson_str = json.dumps(geojson_data, indent=2)
            return Response(
                geojson_str,
                mimetype='application/geo+json',
                headers={
                    'Content-Disposition': f'attachment; filename="{filename}.geojson"'
                }
            )
        
        # Return the GeoJSON directly
        return jsonify({
            'success': True,
            'geojson': geojson_data,
            'feature_count': len(geojson_data.get('features', []))
        })
        
    except Exception as e:
        response, status = handle_api_error(e, "export geojson")
        return jsonify(response), status


@bp.route('/json', methods=['POST'])
def export_json():
    """Export project data to JSON"""
    try:
        data, error_response = _parse_json_payload()
        if error_response:
            return error_response

        export_data = data.get('data')
        filename = _safe_download_name(data.get('filename'), 'export')
        download = data.get('download', False)
        
        if not export_data:
            return jsonify({
                'success': False,
                'error': 'Data is required'
            }), 400
        
        if download:
            # Return as downloadable file
            json_str = json.dumps(export_data, indent=2)
            return Response(
                json_str,
                mimetype='application/json',
                headers={
                    'Content-Disposition': f'attachment; filename="{filename}.json"'
                }
            )
        
        return jsonify({
            'success': True,
            'data': export_data
        })
        
    except Exception as e:
        response, status = handle_api_error(e, "export json")
        return jsonify(response), status


@bp.route('/kml', methods=['POST'])
def export_kml():
    """Export map to KML format"""
    try:
        data, error_response = _parse_json_payload()
        if error_response:
            return error_response

        geojson_data = data.get('geojson')
        filename = _safe_download_name(data.get('filename'), 'export')
        name = data.get('name', 'TweetMapper Export')
        
        if not isinstance(geojson_data, dict):
            return jsonify({
                'success': False,
                'error': 'GeoJSON data is required'
            }), 400
        
        # Convert GeoJSON to KML
        kml_content = geojson_to_kml(geojson_data, name)
        
        # Return as downloadable file
        return Response(
            kml_content,
            mimetype='application/vnd.google-earth.kml+xml',
            headers={
                'Content-Disposition': f'attachment; filename="{filename}.kml"'
            }
        )
        
    except Exception as e:
        response, status = handle_api_error(e, "export kml")
        return jsonify(response), status


@bp.route('/kmz', methods=['POST'])
def export_kmz():
    """Export map to KMZ format (compressed KML)"""
    try:
        data, error_response = _parse_json_payload()
        if error_response:
            return error_response

        geojson_data = data.get('geojson')
        filename = _safe_download_name(data.get('filename'), 'export')
        name = data.get('name', 'TweetMapper Export')
        
        if not isinstance(geojson_data, dict):
            return jsonify({
                'success': False,
                'error': 'GeoJSON data is required'
            }), 400
        
        # Convert GeoJSON to KML
        kml_content = geojson_to_kml(geojson_data, name)
        
        # Create KMZ (ZIP containing doc.kml)
        kmz_buffer = io.BytesIO()
        with zipfile.ZipFile(kmz_buffer, 'w', zipfile.ZIP_DEFLATED) as kmz:
            kmz.writestr('doc.kml', kml_content)
        
        kmz_buffer.seek(0)
        
        # Return as downloadable file
        return Response(
            kmz_buffer.getvalue(),
            mimetype='application/vnd.google-earth.kmz',
            headers={
                'Content-Disposition': f'attachment; filename="{filename}.kmz"'
            }
        )
        
    except Exception as e:
        response, status = handle_api_error(e, "export kmz")
        return jsonify(response), status


@bp.route('/shapefile', methods=['POST'])
def export_shapefile():
    """Reject the unsupported legacy export; Shapefile ZIP import is supported."""
    try:
        data, error_response = _parse_json_payload()
        if error_response:
            return error_response

        geojson_data = data.get('geojson')
        
        if not isinstance(geojson_data, dict):
            return jsonify({
                'success': False,
                'error': 'GeoJSON data is required'
            }), 400
        
        return jsonify({
            'success': False,
            'error': 'Shapefile export is not supported. Use GeoJSON, JSON, KML, KMZ, or a project bundle.',
            'supported_formats': ['geojson', 'json', 'kml', 'kmz', 'bundle'],
        }), 501
        
    except Exception as e:
        response, status = handle_api_error(e, "export shapefile")
        return jsonify(response), status


@bp.route('/tweets', methods=['POST'])
def export_tweets():
    """
    Export tweet data with optional location_class filter.
    
    Request body:
        - tweets: List of tweet objects
        - location_class: Filter by location class ('exact', 'approximate', 'unknown', 'all')
        - format: Export format ('geojson', 'json')
        - filename: Output filename
        - include_media: (deprecated — media fields are always included as flat attributes)
    """
    try:
        data, error_response = _parse_json_payload()
        if error_response:
            return error_response

        tweets = data.get('tweets', [])
        location_class = data.get('location_class', 'all')
        export_format = data.get('format', 'geojson')
        filename = _safe_download_name(data.get('filename'), 'tweets_export')
        download = data.get('download', True)

        if not isinstance(tweets, list):
            return jsonify({
                'success': False,
                'error': 'tweets must be an array'
            }), 400
        
        if not tweets:
            return jsonify({
                'success': False,
                'error': 'No tweets to export'
            }), 400
        
        # Filter tweets by location_class
        filtered_tweets = tweets
        if location_class != 'all':
            filtered_tweets = [
                t for t in tweets 
                if t.get('location_class', 'unknown') == location_class
            ]
        
        if export_format == 'geojson':
            # Convert tweets to GeoJSON FeatureCollection with flat
            # properties for GeoServer / QGIS / ArcGIS compatibility.
            features = []
            for tweet in filtered_tweets:
                geo = tweet.get('geo') or {}
                coords_data = geo.get('coordinates') or {}
                coords = coords_data.get('coordinates') if isinstance(coords_data, dict) else None

                if not coords:
                    continue

                features.append({
                    'type': 'Feature',
                    'geometry': {
                        'type': 'Point',
                        'coordinates': coords,
                    },
                    'properties': _tweet_to_flat_properties(tweet),
                })

            geojson_data = {
                'type': 'FeatureCollection',
                'features': features,
            }
            
            if download:
                geojson_str = json.dumps(geojson_data, indent=2)
                return Response(
                    geojson_str,
                    mimetype='application/geo+json',
                    headers={
                        'Content-Disposition': f'attachment; filename="{filename}.geojson"'
                    }
                )
            
            return jsonify({
                'success': True,
                'geojson': geojson_data,
                'tweet_count': len(features),
                'total_tweets': len(filtered_tweets)
            })
            
        elif export_format == 'json':
            # Export as plain JSON with summary
            export_data = {
                'tweets': filtered_tweets,
                'summary': {
                    'total_count': len(filtered_tweets),
                    'location_class_filter': location_class,
                    'exported_at': datetime.now().isoformat(),
                    'location_breakdown': {
                        'exact': len([t for t in filtered_tweets if t.get('location_class') == 'exact']),
                        'approximate': len([t for t in filtered_tweets if t.get('location_class') == 'approximate']),
                        'unknown': len([t for t in filtered_tweets if t.get('location_class') == 'unknown']),
                    }
                }
            }
            
            if download:
                json_str = json.dumps(export_data, indent=2)
                return Response(
                    json_str,
                    mimetype='application/json',
                    headers={
                        'Content-Disposition': f'attachment; filename="{filename}.json"'
                    }
                )
            
            return jsonify({
                'success': True,
                'data': export_data
            })
        
        else:
            return jsonify({
                'success': False,
                'error': f'Unsupported format: {export_format}'
            }), 400
        
    except Exception as e:
        response, status = handle_api_error(e, "export tweets")
        return jsonify(response), status


def _sanitize_geoserver_layer_name(value: str) -> str:
    """
    Coerce a layer-name candidate into the alphanumeric-and-underscore form
    GeoServer accepts. Lowercases, replaces anything not [a-z0-9_] with an
    underscore, and collapses runs of underscores so adjacent dashes don't
    leave double-underscores in the published name.

    Used by /geoserver/tweets to derive a default layer name from the
    project key + collection id, and also to defensively sanitize any
    client-supplied layer_name (so a malicious client can't inject path
    components into the GeoServer REST URL).
    """
    if not value:
        return ''
    cleaned = ''.join(
        ch.lower() if (ch.isalnum() or ch == '_') else '_'
        for ch in str(value)
    )
    while '__' in cleaned:
        cleaned = cleaned.replace('__', '_')
    return cleaned.strip('_')


def _project_geoserver_layer(project_key,layer_name):
    # A custom name must never let one project's owner overwrite another
    # project's remote store. The digest also separates legacy keys whose
    # punctuation/case would collapse to the same sanitized namespace.
    prefix=_sanitize_geoserver_layer_name(project_key)[:48]+'_'+hashlib.sha256(project_key.encode()).hexdigest()[:16]+'_'
    if str(layer_name).startswith(prefix):
        return str(layer_name)[:len(prefix)+120]
    return prefix+_sanitize_geoserver_layer_name(layer_name)[:120]


@bp.route('/geoserver', methods=['POST'])
@limiter.limit("10 per minute")  # External API call
def export_geoserver():
    """Export map to GeoServer"""
    try:
        data, error_response = _parse_json_payload()
        if error_response:
            return error_response

        geojson_data = data.get('geojson')
        layer_name = data.get('layer_name')
        title = data.get('title')
        description = data.get('description')
        project_key = data.get('project_key')

        if not isinstance(geojson_data, dict):
            return jsonify({
                'success': False,
                'error': 'GeoJSON data is required'
            }), 400

        if not layer_name:
            return jsonify({
                'success': False,
                'error': 'Layer name is required'
            }), 400

        # Sanitize the client-supplied layer name exactly like /geoserver/tweets
        # already does, so it can't inject path components into the GeoServer
        # REST URL / multipart filename.
        layer_name = _sanitize_geoserver_layer_name(layer_name)
        if not layer_name:
            return jsonify({
                'success': False,
                'error': 'Layer name is invalid (must contain alphanumeric characters)'
            }), 400

        if not GeoServerExportService:
            return jsonify({
                'success': False,
                'error': 'GeoServer export service not available'
            }), 503

        from backend_services.geoserver.config import GeoServerConfig
        from backend_api.services.control_store import require_project_write, ControlError
        if not GeoServerConfig().is_configured():
            return jsonify(success=False,error='GeoServer is not configured'),503
        if not isinstance(project_key,str) or not project_key:
            return jsonify(success=False,error='project_key is required for publication'),400
        layer_name=_project_geoserver_layer(project_key,layer_name)
        with require_project_write(project_key,resource='geoserver_publication',payload={'layer_name':layer_name}):
            export_service = GeoServerExportService()
            result = export_service.export_deployment_map(
                geojson_data,
                layer_name,
                title=title,
                description=description
            )

            if not result.get('success'):
                raise ControlError(result.get('error','GeoServer publication failed'),502)

            # If successful and project_key provided, update project status
            if result.get('success') and project_key:
                try:
                    from backend_api.services.project_service import ProjectService
                    ProjectService.update_project(project_key, {'status': 'Published'})
                except Exception as e:
                    logger.warning(f"Failed to update project status: {e}")

            return jsonify(result)

    except Exception as e:
        response, status = handle_api_error(e, "export to geoserver")
        return jsonify(response), status


@bp.route('/geoserver/tweets', methods=['POST'])
@limiter.limit("10 per minute")  # External API call
def export_geoserver_tweets():
    """
    Publish a tweet collection to GeoServer as its own vector layer.

    Request body:
        - project_key (required): the project that owns the collection
        - collection_id (required): which saved collection to publish
        - layer_name (optional): defaults to {project_slug}_{collection_id}
        - title (optional): GeoServer layer title
        - description (optional): GeoServer layer description

    On success, records the publication on the matching tweet_collections[]
    entry in manifest.json AND appends an audit record to manifest.exports[].

    Per the user's design (one layer per session): each call creates / updates
    a single layer named after the collection. Republishing the same
    collection overwrites the existing layer and refreshes published_at.
    """
    try:
        data, error_response = _parse_json_payload()
        if error_response:
            return error_response

        project_key = data.get('project_key')
        collection_id = data.get('collection_id')
        client_layer_name = data.get('layer_name')
        title = data.get('title')
        description = data.get('description')

        if not project_key or not isinstance(project_key, str):
            return jsonify({
                'success': False,
                'error': 'project_key is required',
            }), 400

        if not collection_id or not isinstance(collection_id, str):
            return jsonify({
                'success': False,
                'error': 'collection_id is required',
            }), 400

        if not GeoServerExportService:
            return jsonify({
                'success': False,
                'error': 'GeoServer export service not available',
            }), 503

        # Sanitize the project key + verify the project exists. get_project_dir
        # rejects path traversal; .exists() catches typo'd / deleted projects.
        from backend_api.utils.project_config import get_project_dir
        from backend_api.services.tweet_storage import TweetStorage
        from backend_services.geoserver.config import GeoServerConfig

        try:
            project_dir = get_project_dir(project_key)
        except Exception:
            return jsonify({
                'success': False,
                'error': 'Invalid project_key',
            }), 400

        if not project_dir.exists():
            return jsonify({
                'success': False,
                'error': 'Project not found',
            }), 404

        # Validate the collection exists. get_collection_metadata returns
        # None if the collection_id doesn't match a saved collection.
        collection_metadata = TweetStorage.get_collection_metadata(
            project_key, collection_id
        )
        if not collection_metadata:
            return jsonify({
                'success': False,
                'error': f'Collection {collection_id} not found for project',
            }), 404

        # Refuse to publish before the GeoServer client is even configured —
        # otherwise the export call would surface a confusing connection
        # error to the user. is_configured() returns false if any of URL,
        # username, or password are missing.
        if not GeoServerConfig().is_configured():
            return jsonify({
                'success': False,
                'error': (
                    'GeoServer is not configured. Set GEOSERVER_URL, '
                    'GEOSERVER_USER, and GEOSERVER_PASSWORD to enable '
                    'publication.'
                ),
            }), 503

        # Load the filtered tweets that should be published. We publish the
        # filtered set rather than raw because the filtered set is what the
        # user actually mapped — out-of-bounds and below-threshold tweets
        # were intentionally dropped and shouldn't appear in the published
        # GeoServer layer.
        tweets = TweetStorage.get_collection_tweets(
            project_key, collection_id, tweet_type='filtered'
        )
        if not tweets:
            return jsonify({
                'success': False,
                'error': (
                    'Collection has no filtered tweets to publish. Confirm '
                    'the collection ran successfully and produced results.'
                ),
            }), 400

        # Derive layer name. Client may pass one but it's sanitized through
        # the same path so a malicious client can't inject extra REST URL
        # segments. Default: {project_slug}_{collection_id}.
        if client_layer_name:
            layer_name = _sanitize_geoserver_layer_name(client_layer_name)
        else:
            layer_name = _sanitize_geoserver_layer_name(
                f"{project_key}_{collection_id}"
            )

        if not layer_name:
            return jsonify({
                'success': False,
                'error': 'layer_name resolved to an empty string after sanitization',
            }), 400

        from backend_api.services.control_store import require_project_write, ControlError
        layer_name=_project_geoserver_layer(project_key,layer_name)
        with require_project_write(project_key,resource='geoserver_publication',payload={'collection_id':collection_id,'layer_name':layer_name}):
            export_service = GeoServerExportService()
            result = export_service.export_tweets(
                tweets,
                layer_name,
                title=title or f"TweetMapper Tweets: {collection_id}",
                description=description,
            )

            if not result.get('success'):
                raise ControlError(result.get('error','Failed to publish to GeoServer'),502,layer_name=layer_name)

            # Record the publication on the manifest. Failures here are logged
            # but don't fail the request — the layer IS in GeoServer, the
            # manifest is just out of sync. The user can re-click Publish to
            # retry the manifest update without re-uploading the layer.
            layer_url = result.get('layer_url') or result.get('wms_url') or ''
            recorded = TweetStorage.record_geoserver_publication(
                project_key=project_key,
                collection_id=collection_id,
                layer_name=layer_name,
                layer_url=layer_url,
            )
            if not recorded:
                logger.warning(
                    f"GeoServer publish succeeded for {project_key}/{collection_id} "
                    f"but manifest record update failed."
                )

            return jsonify({
                'success': True,
                'collection_id': collection_id,
                'layer_name': layer_name,
                'layer_url': layer_url,
                'manifest_updated': recorded,
            }), 200

    except Exception as e:
        response, status = handle_api_error(e, "export tweets to geoserver")
        return jsonify(response), status


# =============================================================================
# Storage-based Export Endpoints
# =============================================================================

@bp.route('/project/<project_key>/tweets', methods=['GET'])
@consistent_export
def export_project_tweets(project_key: str):
    """
    Export tweets from project storage.
    
    Query params:
        - collection_id: str (optional, defaults to active collection)
        - type: 'raw' or 'filtered' (default: 'filtered')
        - format: 'geojson' or 'json' (default: 'geojson')
        - location_class: filter by location class (optional)
    
    Returns:
        Downloadable file in requested format
    """
    try:
        from backend_api.services.tweet_storage import TweetStorage
        
        collection_id = request.args.get('collection_id')
        tweet_type = request.args.get('type', 'filtered')
        export_format = request.args.get('format', 'geojson')
        location_class = request.args.get('location_class')
        
        # Validate tweet_type
        if tweet_type not in ('raw', 'filtered'):
            tweet_type = 'filtered'
        
        # Get collection_id if not specified
        if not collection_id:
            collection_id = TweetStorage.get_active_collection(project_key)
        
        if not collection_id:
            return jsonify({
                'success': False,
                'error': 'No collections found for this project'
            }), 404
        
        # Load tweets from storage
        tweets = TweetStorage.get_collection_tweets(project_key, collection_id, tweet_type)
        
        if not tweets:
            return jsonify({
                'success': False,
                'error': 'No tweets found in collection'
            }), 404
        
        # Apply location class filter if specified
        if location_class and location_class != 'all':
            tweets = [
                t for t in tweets
                if t.get('location_class', 'unknown') == location_class
            ]
        
        # Build filename
        filename = f"{project_key}_{collection_id}_{tweet_type}"
        
        if export_format == 'geojson':
            geojson_data = _tweets_to_geojson(tweets, project_key, collection_id, tweet_type)
            
            return Response(
                json.dumps(geojson_data, indent=2),
                mimetype='application/geo+json',
                headers={
                    'Content-Disposition': f'attachment; filename="{filename}.geojson"'
                }
            )
        
        elif export_format == 'json':
            export_data = {
                'project_key': project_key,
                'collection_id': collection_id,
                'tweet_type': tweet_type,
                'tweets': tweets,
                'summary': {
                    'total_count': len(tweets),
                    'exported_at': datetime.now().isoformat(),
                    'location_breakdown': {
                        'exact': len([t for t in tweets if t.get('location_class') == 'exact']),
                        'approximate': len([t for t in tweets if t.get('location_class') == 'approximate']),
                        'unknown': len([t for t in tweets if t.get('location_class') == 'unknown']),
                    }
                }
            }
            
            return Response(
                json.dumps(export_data, indent=2),
                mimetype='application/json',
                headers={
                    'Content-Disposition': f'attachment; filename="{filename}.json"'
                }
            )
        
        else:
            return jsonify({
                'success': False,
                'error': f'Unsupported format: {export_format}'
            }), 400
        
    except Exception as e:
        response, status = handle_api_error(e, "export project tweets")
        return jsonify(response), status


@bp.route('/project/<project_key>/domain', methods=['GET'])
@consistent_export
def export_project_domain(project_key: str):
    """
    Export domain GeoJSON from project storage.
    
    Returns:
        Downloadable GeoJSON file with domain selection
    """
    try:
        from backend_api.utils.project_config import get_project_dir
        
        project_dir = get_project_dir(project_key)
        domain_path = project_dir / 'domain_selection.json'
        
        if not domain_path.exists():
            return jsonify({
                'success': False,
                'error': 'No domain selection found for this project'
            }), 404
        
        with open(domain_path, 'r') as f:
            domain_data = json.load(f)
        
        geojson = domain_data.get('geojson', domain_data)
        
        return Response(
            json.dumps(geojson, indent=2),
            mimetype='application/geo+json',
            headers={
                'Content-Disposition': f'attachment; filename="{project_key}_domain.geojson"'
            }
        )
        
    except Exception as e:
        response, status = handle_api_error(e, "export project domain")
        return jsonify(response), status


@bp.route('/project/<project_key>/logs/summary', methods=['GET'])
def export_project_logs_summary(project_key: str):
    """
    Return structured summary metadata for project audit logs.

    Query params:
        - since: ISO-8601 timestamp (optional)
        - until: ISO-8601 timestamp (optional)
        - errors_only: bool (optional)
    """
    try:
        since, until, errors_only, error_response = _parse_log_window_params()
        if error_response:
            return error_response

        summary = AuditLogService.build_summary(
            project_key=project_key,
            since=since,
            until=until,
            errors_only=errors_only,
            retention_days=current_app.config.get('AUDIT_LOG_RETENTION_DAYS', 30),
            max_total_bytes=current_app.config.get('AUDIT_LOG_MAX_BYTES_PER_PROJECT', 50 * 1024 * 1024),
        )
        return jsonify({
            'success': True,
            'summary': summary,
        })
    except Exception as e:
        response, status = handle_api_error(e, "export project logs summary")
        return jsonify(response), status


@bp.route('/project/<project_key>/logs', methods=['GET'])
@limiter.limit("20 per minute")
@consistent_export
def export_project_logs(project_key: str):
    """
    Export project audit logs.

    Query params:
        - format: zip|jsonl (default zip)
        - since: ISO-8601 timestamp (optional)
        - until: ISO-8601 timestamp (optional)
        - errors_only: bool (optional)
    """
    try:
        export_format = (request.args.get('format') or 'zip').strip().lower()
        if export_format not in {'zip', 'jsonl'}:
            return jsonify({
                'success': False,
                'error': 'Invalid format. Use "zip" or "jsonl".'
            }), 400

        since, until, errors_only, error_response = _parse_log_window_params()
        if error_response:
            return error_response

        events = AuditLogService.read_events(
            project_key=project_key,
            since=since,
            until=until,
            errors_only=errors_only,
        )
        summary = AuditLogService.build_summary(
            project_key=project_key,
            since=since,
            until=until,
            errors_only=errors_only,
            retention_days=current_app.config.get('AUDIT_LOG_RETENTION_DAYS', 30),
            max_total_bytes=current_app.config.get('AUDIT_LOG_MAX_BYTES_PER_PROJECT', 50 * 1024 * 1024),
        )
        events_jsonl = AuditLogService.serialize_events_jsonl(events)

        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        if export_format == 'jsonl':
            filename = f"{project_key}_logs_{timestamp}.jsonl"
            return Response(
                events_jsonl,
                mimetype='application/x-ndjson',
                headers={
                    'Content-Disposition': f'attachment; filename="{filename}"'
                }
            )

        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
            zf.writestr('logs/events.jsonl', events_jsonl)
            zf.writestr('logs/summary.json', _json_compact(summary))
        zip_buffer.seek(0)

        filename = f"{project_key}_logs_{timestamp}.zip"
        return send_file(
            zip_buffer,
            mimetype='application/zip',
            as_attachment=True,
            download_name=filename,
            max_age=0,
        )
    except Exception as e:
        response, status = handle_api_error(e, "export project logs")
        return jsonify(response), status


@bp.route('/project/<project_key>/bundle', methods=['GET'])
@limiter.limit("5 per minute")  # Heavy I/O operation
@consistent_export
def export_project_bundle(project_key: str):
    """
    Export entire project as a ZIP bundle.
    
    Bundle contents:
        - manifest.json
        - domain/
            - domain_selection.geojson
            - domain_selection.json (lossless project configuration)
            - domain_export.json
            - original_files/ (uploaded domain files)
        - tweets/
            - collections/
                - {collection_id}_raw.geojson
                - {collection_id}_filtered.geojson
                - {collection_id}_metadata.json
                - {collection_id}/raw.jsonl (lossless normalized tweets)
                - {collection_id}/filtered.jsonl
            - index.json
        - map/
            - deployment_map_state.json
            - annotations.geojson
            - image_annotations.json
            - map_images/
        - damage/
            - active snapshot compatibility export
            - index.json and snapshots/{snapshot_id}/ for every DAT snapshot
        - radar/ (every persisted loop, including frames and legends)
        - logs/
            - audit_YYYYMMDD.jsonl
            - summary.json
        - README.txt
    
    Returns:
        Downloadable ZIP file
    """
    tmp_path = None
    try:
        from backend_api.utils.project_config import get_project_dir
        from backend_api.services.tweet_storage import TweetStorage

        project_dir = get_project_dir(project_key)
        
        if not project_dir.exists():
            return jsonify({
                'success': False,
                'error': 'Project not found'
            }), 404
        
        # Build the ZIP on disk, not in memory. A full project bundle can pull
        # up to 50 collections x 10k tweets plus DAT/radar snapshots into one
        # archive; assembling it in io.BytesIO could OOM the single Gunicorn
        # worker (a self-inflicted outage). We write to a temp file, stream it,
        # and delete it once the response has been fully sent (or on error).
        tmp = tempfile.NamedTemporaryFile(
            prefix='tm_bundle_', suffix='.zip', delete=False
        )
        tmp_path = tmp.name

        with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as zf:
            # Add manifest.json
            manifest_path = project_dir / 'manifest.json'
            if not manifest_path.is_file() or manifest_path.is_symlink():
                raise FileNotFoundError('Project manifest is missing')
            with open(manifest_path, 'r') as f:
                manifest = json.load(f)
            export_manifest = dict(manifest)
            export_manifest['bundle_export'] = {
                    'included_when_present': [
                        'domain boundary and uploaded domain files',
                        'tweet collections and registry',
                        'deployment map state',
                        'user-drawn vector and image annotations',
                        'all DAT damage snapshots and active-snapshot export',
                        'rendered archived radar loop snapshots',
                        'audit log metadata',
                        'Autopilot policy and SPC forecast provenance',
                    ],
                    'not_included': [
                        'current weather tile imagery',
                        'active NWS warning overlay responses',
                        'DAT survey photo binaries by default unless include_dat_attachment_binaries=true is used',
                        'external tweet media binaries (all media metadata and URLs remain in the lossless JSONL files)',
                        'raw external NEXRAD Level II objects (rendered frames, legends, provenance, and source S3 keys are included)',
                    ],
            }
            zf.writestr('manifest.json', _json_compact(export_manifest))
            automation_origin=project_dir/'automation_origin.json'
            if automation_origin.is_file():
                zf.write(automation_origin,'automation/origin.json')
            team_directory=project_dir/'team'
            if team_directory.is_dir():
                for team_file in team_directory.glob('*.json'):
                    zf.write(team_file,'team/'+team_file.name)
            
            # Add domain_selection.json as GeoJSON
            domain_path = project_dir / 'domain_selection.json'
            if domain_path.exists():
                with open(domain_path, 'r') as f:
                    domain_data = json.load(f)
                geojson = domain_data.get('geojson', domain_data)
                zf.writestr('domain/domain_selection.json', _json_compact(domain_data))
                zf.writestr('domain/domain_selection.geojson', _json_compact(geojson))

            # Preserve the executed collection configuration / spatial-domain
            # wrapper exactly as stored, in addition to the GIS-ready GeoJSON.
            domain_export_path = project_dir / 'domain_export.json'
            if domain_export_path.exists():
                with open(domain_export_path, 'r') as f:
                    zf.writestr('domain/domain_export.json', _json_compact(json.load(f)))
            
            # Add original domain files
            domain_files_dir = project_dir / 'domain_files'
            if domain_files_dir.exists():
                for file_path in domain_files_dir.iterdir():
                    if file_path.is_file() and not file_path.is_symlink():
                        zf.write(file_path, f'domain/original_files/{file_path.name}')
            
            # Add tweet collections
            collections = TweetStorage.list_collections(project_key)
            seen_collection_ids = set()
            exported_collection_entries = []
            for collection in collections:
                collection_id = collection.get('id')
                if not collection_id or collection_id in seen_collection_ids:
                    continue
                TweetStorage._validate_collection_id(collection_id)
                seen_collection_ids.add(collection_id)
                exported_collection_entries.append({
                    key: value
                    for key, value in collection.items()
                    if key != 'is_active'
                })

                # Preserve the complete normalized records exactly as stored.
                # The flat GeoJSON files below are intentionally GIS-friendly,
                # but omit unlocated tweets and nested media/author metadata.
                collection_dir = project_dir / 'tweets' / 'collections' / collection_id
                for tweet_type in ('raw', 'filtered'):
                    source_path = collection_dir / f'{tweet_type}.jsonl'
                    if not source_path.is_file() or source_path.is_symlink():
                        raise FileNotFoundError(
                            f'Tweet collection {collection_id} is missing {tweet_type}.jsonl'
                        )
                    zf.write(
                        source_path,
                        f'tweets/collections/{collection_id}/{tweet_type}.jsonl',
                    )
                
                # Export raw tweets as GeoJSON
                raw_tweets = TweetStorage.get_collection_tweets(project_key, collection_id, 'raw')
                raw_geojson = _tweets_to_geojson(raw_tweets, project_key, collection_id, 'raw')
                zf.writestr(
                    f'tweets/collections/{collection_id}_raw.geojson',
                    _json_compact(raw_geojson)
                )
                
                # Export filtered tweets as GeoJSON
                filtered_tweets = TweetStorage.get_collection_tweets(project_key, collection_id, 'filtered')
                filtered_geojson = _tweets_to_geojson(filtered_tweets, project_key, collection_id, 'filtered')
                zf.writestr(
                    f'tweets/collections/{collection_id}_filtered.geojson',
                    _json_compact(filtered_geojson)
                )
                
                # Export metadata
                metadata = TweetStorage.get_collection_metadata(project_key, collection_id)
                if not metadata:
                    raise FileNotFoundError(
                        f'Tweet collection {collection_id} is missing metadata.json'
                    )
                zf.writestr(
                    f'tweets/collections/{collection_id}_metadata.json',
                    _json_compact(metadata)
                )
            
            # Add tweets index
            tweets_dir = project_dir / 'tweets'
            if tweets_dir.exists():
                zf.writestr('tweets/index.json', _json_compact({
                    'collections': exported_collection_entries,
                    'active_collection_id': TweetStorage.get_active_collection(project_key),
                }))
            
            # Add deployment map state
            map_state_path = project_dir / 'deployment_map_state.json'
            if map_state_path.exists():
                with open(map_state_path, 'r') as f:
                    map_state = json.load(f)
                zf.writestr('map/deployment_map_state.json', _json_compact(map_state))
                zf.writestr(
                    'map/visible_tweets.geojson',
                    _json_compact(_combined_tweets_dat_geojson(project_key, {'layers': {}})),
                )

            # Add user-drawn vector annotations
            annotations_geojson = project_dir / 'map_annotations.geojson'
            if annotations_geojson.exists():
                with open(annotations_geojson, 'r') as f:
                    zf.writestr('map/annotations.geojson', f.read())

            # Add image annotations and every referenced local image. Paths are
            # kept relative to map/image_annotations.json inside the archive.
            image_annotations_path = project_dir / 'annotations.json'
            if image_annotations_path.exists():
                with open(image_annotations_path, 'r') as f:
                    image_annotations = json.load(f)
                if not isinstance(image_annotations, list):
                    raise ValueError('Stored image annotations must be a JSON array')
                zf.writestr(
                    'map/image_annotations.json',
                    _json_compact(image_annotations),
                )
                for annotation in image_annotations:
                    if not isinstance(annotation, dict):
                        continue
                    relative_path = annotation.get('relative_path')
                    if not relative_path:
                        continue
                    rel = str(relative_path).replace('\\', '/')
                    parts = rel.split('/')
                    if len(parts) != 2 or parts[0] != 'map_images' or not parts[1]:
                        raise ValueError(f'Invalid stored annotation image path: {relative_path!r}')
                    image_path = project_dir / 'map_images' / parts[1]
                    if not image_path.is_file() or image_path.is_symlink():
                        raise FileNotFoundError(
                            f'Annotation image referenced by metadata is missing: {relative_path}'
                        )
                    zf.write(image_path, f'map/map_images/{parts[1]}')

            # Add every immutable DAT snapshot. The active snapshot is also
            # duplicated at damage/* for backward compatibility with existing
            # bundle consumers. Missing indexed snapshots fail the export: a
            # successful ZIP must never silently omit persisted evidence.
            from backend_api.services.damage_service import DamageService
            from backend_api.services.damage_export import damage_export_files

            dat_entries = DamageService.list_snapshots(project_key)
            active_dat_id = DamageService.get_active_snapshot_id(project_key)
            if dat_entries:
                dat_index = {
                    'snapshots': dat_entries,
                    'active_snapshot_id': active_dat_id,
                }
                zf.writestr('damage/index.json', _json_compact(dat_index))
                dat_sync_state = project_dir / 'damage' / 'sync_state.json'
                if dat_sync_state.exists():
                    with open(dat_sync_state, 'r') as f:
                        zf.writestr(
                            'damage/project_sync_state.json',
                            _json_compact(json.load(f)),
                        )

                include_dat_binaries = (
                    _parse_bool_query('include_dat_attachment_binaries', default=False)
                    or _parse_bool_query('include_attachment_binaries', default=False)
                )
                exported_dat_ids = set()
                for dat_entry in dat_entries:
                    snapshot_id = dat_entry.get('snapshot_id')
                    if not snapshot_id:
                        raise ValueError('DAT index contains an entry without snapshot_id')
                    dat_snapshot = DamageService.read_snapshot(project_key, snapshot_id)
                    if not dat_snapshot:
                        raise FileNotFoundError(
                            f'DAT snapshot indexed by the project is missing: {snapshot_id}'
                        )
                    exported_dat_ids.add(snapshot_id)
                    dat_files = damage_export_files(
                        dat_snapshot,
                        include_attachment_binaries=include_dat_binaries,
                        include_geopackage=(snapshot_id == active_dat_id),
                    )
                    prefix = f'damage/snapshots/{snapshot_id}'
                    for rel, content in dat_files.items():
                        zf.writestr(f'{prefix}/{rel}', content)
                    combined = _json_compact(
                        _combined_tweets_dat_geojson(project_key, dat_snapshot)
                    )
                    zf.writestr(f'{prefix}/combined_tweets_and_damage.geojson', combined)

                    if snapshot_id == active_dat_id:
                        for rel, content in dat_files.items():
                            zf.writestr(f'damage/{rel}', content)
                        zf.writestr('damage/combined_tweets_and_damage.geojson', combined)

                if active_dat_id and active_dat_id not in exported_dat_ids:
                    raise FileNotFoundError(
                        f'Active DAT snapshot is not present in the snapshot index: {active_dat_id}'
                    )

            # Add archived radar loops -- frozen rendered frames + provenance.
            # Referenced-but-missing assets fail the whole request rather than
            # returning a successful partial handoff.
            from backend_api.services.radar_export import radar_export_files
            for rel, content in radar_export_files(project_key, include_all=True, asset_paths=True).items():
                if isinstance(content, Path):
                    zf.write(content, f'radar/{rel}')
                else:
                    zf.writestr(f'radar/{rel}', content)

            # Add audit logs
            log_files = AuditLogService.list_log_files(project_key)
            for log_file in log_files:
                zf.write(log_file, f'logs/{log_file.name}')

            log_summary = AuditLogService.build_summary(
                project_key=project_key,
                retention_days=current_app.config.get('AUDIT_LOG_RETENTION_DAYS', 30),
                max_total_bytes=current_app.config.get('AUDIT_LOG_MAX_BYTES_PER_PROJECT', 50 * 1024 * 1024),
            )
            zf.writestr('logs/summary.json', _json_compact(log_summary))
            
            # Add README
            readme_content = _generate_bundle_readme(project_key, manifest)
            zf.writestr('README.txt', readme_content)

        # ZipFile is closed (finalized) but the underlying temp file object is
        # still open — flush it to disk before we stream it by path.
        tmp.flush()
        os.fsync(tmp.fileno())
        tmp.close()

        # Generate filename with timestamp
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]
        filename = f"{project_key}_export_{timestamp}.zip"

        response = send_file(
            tmp_path,
            mimetype='application/zip',
            as_attachment=True,
            download_name=filename,
            max_age=0,
        )

        # Delete the temp bundle once the response has been fully streamed.
        _bundle_tmp_path = tmp_path
        tmp_path = None  # ownership transferred to the response

        def _cleanup_bundle_tmp():
            try:
                os.remove(_bundle_tmp_path)
            except OSError:
                pass

        # send_file returns a direct-passthrough response, so WSGI closes its
        # iterable rather than Response.close(). Attach cleanup to that actual
        # iterable; keep passthrough enabled to avoid buffering the archive.
        response.response = ClosingIterator(response.response, _cleanup_bundle_tmp)

        return response

    except Exception as e:
        response, status = handle_api_error(e, "export project bundle")
        return jsonify(response), status
    finally:
        # If we failed before handing the temp file to the response, close and
        # remove it (tmp_path is only truthy once the temp file exists).
        if tmp_path:
            try:
                tmp.close()
            except Exception:
                pass
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _combined_tweets_dat_geojson(project_key: str, snapshot: dict) -> dict:
    """Merge the active filtered tweets and the DAT snapshot into one
    FeatureCollection, tagging each feature with a ``source`` so QGIS/ArcGIS can
    show crowd reports next to surveyed damage in a single file."""
    features: list = []
    try:
        from backend_api.services.tweet_storage import TweetStorage
        from backend_api.services.map_service import MapService, _apply_display_filters, filter_tweets_to_domain
        state = MapService.get_saved_state(project_key) or {}
        active = state.get('collection_id') or TweetStorage.get_active_collection(project_key)
        tweet_type = state.get('tweet_type', 'filtered')
        if tweet_type not in ('raw', 'filtered'):
            tweet_type = 'filtered'
        if state.get('tweets_visible') is False:
            active = None
        if active:
            tweets = TweetStorage.get_collection_tweets(project_key, active, tweet_type)
            tweets = _apply_display_filters(tweets, state.get('display_filters') or {})
            tweets = filter_tweets_to_domain(tweets, project_key)
            if tweets:
                tw_fc = _tweets_to_geojson(tweets, project_key, active, tweet_type)
                for feat in tw_fc.get('features', []):
                    feat.setdefault('properties', {})['source'] = 'tweet'
                    features.append(feat)
    except Exception as e:
        logger.warning("Combined export: tweets skipped for %s: %s", project_key, e)

    source_by_layer = {'points': 'dat_point', 'lines': 'dat_line', 'polygons': 'dat_polygon'}
    for name, fc in (snapshot.get('layers') or {}).items():
        src = source_by_layer.get(name, 'dat')
        for feat in (fc.get('features') or []):
            features.append({
                'type': 'Feature',
                'geometry': feat.get('geometry'),
                'properties': {**(feat.get('properties') or {}), 'source': src},
            })
    return {'type': 'FeatureCollection', 'features': features}


@bp.route('/project/<project_key>/damage', methods=['GET'])
@limiter.limit("10 per minute")
@consistent_export
def export_project_damage(project_key: str):
    """Download a DAT snapshot as a ZIP: per-layer GeoJSON, summary.csv,
    all_attributes.json, attachments.json, metadata.json, a combined
    tweets+damage GeoJSON, and (when available) a GeoPackage. Defaults to the
    active snapshot; pass ``?snapshot_id=...`` for a pinned snapshot. Exported
    as frozen for reproducible post-analysis."""
    try:
        from backend_api.services.damage_service import DamageService
        from backend_api.services.damage_export import damage_export_files

        snapshot_id = request.args.get('snapshot_id') or None
        include_attachment_binaries = _parse_bool_query('include_attachment_binaries', default=False)
        snapshot = DamageService.read_snapshot(project_key, snapshot_id)
        if not snapshot:
            return jsonify({
                'success': False,
                'error': 'No DAT snapshot for this project. Sync DAT first.'
            }), 404

        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
            for rel, content in damage_export_files(
                snapshot,
                include_attachment_binaries=include_attachment_binaries,
            ).items():
                zf.writestr(f'damage/{rel}', content)
            zf.writestr(
                'damage/combined_tweets_and_damage.geojson',
                _json_compact(_combined_tweets_dat_geojson(project_key, snapshot)),
            )

        zip_buffer.seek(0)
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        return send_file(
            zip_buffer,
            mimetype='application/zip',
            as_attachment=True,
            download_name=f"{project_key}_damage_{timestamp}.zip",
            max_age=0,
        )
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        response, status = handle_api_error(e, "export project damage")
        return jsonify(response), status


@bp.route('/project/<project_key>/radar', methods=['GET'])
@limiter.limit("10 per minute")
@consistent_export
def export_project_radar(project_key: str):
    """Download a radar loop as a ZIP: index.json, manifest.json, referenced
    frame PNGs, legend PNGs, and a short README. Defaults to the active loop;
    pass ``?loop_id=...`` for a pinned loop or ``?include_all=true`` for history.
    Both PNG assets and the final ZIP are streamed through disk, so high
    definition history does not materialize as a multi-gigabyte byte array.
    """
    tmp_path = None
    tmp = None
    try:
        from backend_api.services.radar_export import radar_export_files

        loop_id = request.args.get('loop_id') or None
        include_all = _parse_bool_query('include_all', default=False)
        files = radar_export_files(project_key, loop_id=loop_id, include_all=include_all, asset_paths=True)
        if not files:
            return jsonify({
                'success': False,
                'error': 'No radar loop for this project. Render radar first.'
            }), 404

        tmp = tempfile.NamedTemporaryFile(prefix='tm_radar_', suffix='.zip', delete=False)
        tmp_path = tmp.name
        with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as zf:
            for rel, content in files.items():
                if isinstance(content, Path):
                    zf.write(content, f'radar/{rel}')
                else:
                    zf.writestr(f'radar/{rel}', content)

        tmp.flush()
        os.fsync(tmp.fileno())
        tmp.close()
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        response = send_file(
            tmp_path,
            mimetype='application/zip',
            as_attachment=True,
            download_name=f"{project_key}_radar_{timestamp}.zip",
            max_age=0,
        )
        archive_path = tmp_path
        tmp_path = None
        def cleanup_radar_archive():
            try:
                os.remove(archive_path)
            except OSError:
                pass
        response.response = ClosingIterator(response.response, cleanup_radar_archive)
        return response
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        response, status = handle_api_error(e, "export project radar")
        return jsonify(response), status
    finally:
        if tmp_path:
            if tmp is not None:
                tmp.close()
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _tweet_to_flat_properties(tweet: dict) -> dict:
    """Build a flat property dict from a normalized tweet.

    GeoServer (and most GIS tools) infer attribute schemas from the first
    feature's properties.  Nested objects / arrays cause complex-type columns
    that break WFS queries and attribute tables.  This helper flattens
    everything into simple scalar types so the resulting GeoJSON loads
    cleanly into GeoServer, QGIS, ArcGIS, and standard web viewers.

    Every call returns the *same* set of keys so schema inference is
    consistent across all features in a FeatureCollection.
    """
    author = tweet.get('author') or {}
    metrics = tweet.get('public_metrics') or {}
    geo = tweet.get('geo') or {}
    media = tweet.get('media') or []

    media_types = [m.get('type', '') for m in media if isinstance(m, dict)]

    return {
        'id': tweet.get('id', ''),
        'text': tweet.get('text', ''),
        'username': author.get('username', ''),
        'author_name': author.get('name', ''),
        'verified': bool(author.get('verified', False)),
        'created_at': tweet.get('created_at', ''),
        'location_class': tweet.get('location_class', 'unknown'),
        'coordinate_source': geo.get('coordinate_source', ''),
        'likes': int(metrics.get('like_count', 0)),
        'retweets': int(metrics.get('retweet_count', 0)),
        'replies': int(metrics.get('reply_count', 0)),
        'quotes': int(metrics.get('quote_count', 0)),
        'media_count': len(media),
        'media_types': ','.join(sorted(set(media_types))) if media_types else '',
        'has_photo': 'photo' in media_types,
        'has_video': 'video' in media_types,
        'media_url': media[0].get('url', '') if media else '',
    }


def _tweets_to_geojson(tweets: list, project_key: str, collection_id: str, tweet_type: str) -> dict:
    """Convert tweets list to a GeoServer-compatible GeoJSON FeatureCollection.

    Properties are flat scalars only (no nested arrays/objects) so the output
    works as a direct GeoServer vector datastore, QGIS layer, or ArcGIS import.
    """
    features = []
    for tweet in tweets:
        geo = tweet.get('geo') or {}
        coords_data = geo.get('coordinates') or {}
        coords = coords_data.get('coordinates') if isinstance(coords_data, dict) else None

        if not coords:
            continue

        features.append({
            'type': 'Feature',
            'geometry': {
                'type': 'Point',
                'coordinates': coords,
            },
            'properties': _tweet_to_flat_properties(tweet),
        })

    return {
        'type': 'FeatureCollection',
        'features': features,
    }


def _generate_bundle_readme(project_key: str, manifest: dict) -> str:
    """Generate README content for the export bundle."""
    project_name = manifest.get('name', project_key)
    created_at = manifest.get('created_at', 'Unknown')
    
    return f"""TweetMapper Project Export
==========================

Project: {project_name}
Key: {project_key}
Created: {created_at}
Exported: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}

Contents
--------
- manifest.json: Project metadata and configuration
- domain/: Domain boundary files
  - domain_selection.geojson: Selected domain as GeoJSON
  - domain_selection.json: Lossless domain state, selected layers, and collection window
  - domain_export.json: Executed spatial domain + collection configuration, when present
  - original_files/: Original uploaded domain files (KMZ, KML, etc.)
- tweets/: Tweet collections
  - collections/: Individual collection exports
    - *_raw.geojson: All fetched tweets (before filtering)
    - *_filtered.geojson: Tweets after filtering
    - *_metadata.json: Collection configuration and counts
    - */raw.jsonl and */filtered.jsonl: Lossless normalized records, including all media metadata and unlocated tweets
  - index.json: Collection registry
- map/: Map visualization state
  - deployment_map_state.json: Current map view settings
  - annotations.geojson: User-drawn vector annotations, when present
  - image_annotations.json and map_images/: Image annotation metadata and referenced local files
- damage/: Every immutable DAT snapshot, plus the active snapshot at the top level for compatibility
  - index.json and snapshots/*/: Full DAT snapshot history and active snapshot pointer
  - points.geojson, lines.geojson, polygons.geojson: NOAA DAT damage layers
  - summary.csv: Flattened DAT point summary
  - metadata.json, attachments.json, all_attributes.json: Snapshot provenance and attributes
  - combined_tweets_and_damage.geojson: Filtered tweets merged with DAT damage
- radar/: Rendered archived radar loops, when present
  - index.json: Radar loop registry
  - loops/*/manifest.json: Loop metadata and source S3 keys
  - loops/*/frames/*.png and loops/*/legends/*.png: Frozen rendered radar assets
- logs/: Operational audit trail
  - audit_YYYYMMDD.jsonl: Structured action/error events (JSONL)
  - summary.json: Event counts by operation/status

Notes
-----
- Raw tweets contain all tweet records fetched from the API
- Filtered tweets have collection-time filters applied (min_likes, bounds, etc.)
- The JSONL files are the lossless tweet record. GeoJSON is a flattened GIS view and only contains tweets with coordinates.
- External tweet media files are not mirrored; their complete metadata and URLs are retained in JSONL.
- GeoJSON files can be opened in GIS software (QGIS, ArcGIS) or web viewers
- All DAT snapshots and rendered archived radar loops are exported as frozen snapshots when present
- Radar source S3 bucket keys are listed in each radar loop manifest for re-derivation
- Raw NEXRAD Level II objects are not mirrored; the project stores and exports the frozen rendered PNGs plus their source keys.
- Current weather tiles and active NWS warning overlays are contextual map layers and are not archived here
- DAT survey photo attachments are URL metadata by default. Use include_dat_attachment_binaries=true on the bundle export, or include_attachment_binaries=true on the DAT export, to include size-capped image binaries under damage/attachments/files/.
- DAT damage features are server-clipped to the executed project domain. User vector annotations are not clipped because they are deliberate analyst marks. Current weather tiles and NWS warning overlays are not clipped or archived because they are ephemeral context layers.
- Log files are metadata-only and omit raw payload bodies for safety

Generated by TweetMapper
"""
