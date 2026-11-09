"""
Map Service
Generates deployment maps as GeoJSON data.
Returns GeoJSON instead of Folium HTML for React frontend rendering.

Key behavior:
- If tweets are not passed, loads from TweetStorage (active collection)
- Display filters are applied at map generation time (not persisted)
- deployment_map_state.json stores view settings, NOT raw tweet data
"""
import json
import logging
import math
import os
import re
import uuid
from flask import has_request_context, request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Any

from backend_api.services.tweet_storage import atomic_json_write

# Import from utils
from backend_api.utils.project_config import get_project_dir

logger = logging.getLogger(__name__)

# Annotation upload safety limits.
MAX_ANNOTATION_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB
# Per-project caps on image annotations: a count cap plus a cumulative on-disk
# byte budget so one project can't append images without bound.
MAX_IMAGE_ANNOTATIONS_PER_PROJECT = 500
MAX_TOTAL_ANNOTATION_IMAGE_BYTES = 200 * 1024 * 1024  # 200 MB
ALLOWED_ANNOTATION_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp', '.gif'}
# Cap on user-drawn vector annotations per project (whole-set replace on save).
MAX_VECTOR_ANNOTATIONS = 2000
MAX_VECTOR_ANNOTATION_BYTES = 2 * 1024 * 1024
MAX_VECTOR_ANNOTATION_COORDINATES = 100000
# Per-string cap for scrubbed annotation property values.
MAX_ANNOTATION_PROPERTY_CHARS = 4096

# Control characters (except tab/newline/carriage-return) that have no place in
# an annotation label and can break rendering or logging.
_CONTROL_CHARS_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')


def _scrub_annotation_value(value: Any, depth: int = 0) -> Any:
    """Defense-in-depth scrub of client-supplied annotation property values:
    strip control characters and length-bound every string, recursing through
    nested dicts/lists up to a shallow depth. The frontend already renders
    labels as text (never HTML), so this deliberately does NOT HTML-escape —
    that would corrupt legitimate display; it only keeps stored values bounded
    and free of control characters."""
    if isinstance(value, str):
        return _CONTROL_CHARS_RE.sub('', value)[:MAX_ANNOTATION_PROPERTY_CHARS]
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return value
    if depth < 4:
        if isinstance(value, dict):
            return {
                str(k)[:MAX_ANNOTATION_PROPERTY_CHARS]: _scrub_annotation_value(v, depth + 1)
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [_scrub_annotation_value(v, depth + 1) for v in value]
    # Unknown or over-deep types collapse to a bounded string.
    return str(value)[:MAX_ANNOTATION_PROPERTY_CHARS]


def _count_geojson_coordinates(value: Any) -> int:
    if isinstance(value, list):
        if len(value) >= 2 and all(isinstance(v, (int, float)) for v in value[:2]):
            return 1
        return sum(_count_geojson_coordinates(v) for v in value)
    return 0


@contextmanager
def map_state_lock(project_dir: Path):
    """
    Acquire an exclusive lock for map state writes.
    
    Args:
        project_dir: Path to the project directory
        
    Yields:
        None once lock is acquired
    """
    # Ensure project directory exists
    project_dir.mkdir(parents=True, exist_ok=True)
    # Keep the separate '.map_lock' file (so map-state writes don't contend with
    # collection writes), but acquire it via timed_flock's non-blocking 30s
    # deadline instead of a bare blocking flock that could hang a thread.
    from backend_api.services.tweet_storage import timed_flock
    with timed_flock(project_dir / '.map_lock'):
        yield


def normalize_display_filters(display_filters: Dict[str, Any]) -> Dict[str, Any]:
    """Validate the saved map-view contract shared with the frontend."""
    if not isinstance(display_filters, dict):
        raise ValueError('display_filters must be an object')
    clean = {}
    if 'min_likes' in display_filters:
        value = display_filters['min_likes']
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError('display_filters.min_likes must be a non-negative number')
        clean['min_likes'] = value
    if 'location_class' in display_filters:
        classes = display_filters['location_class']
        if not isinstance(classes, list) or any(
            value not in ('exact', 'approximate', 'unknown') for value in classes
        ):
            raise ValueError('display_filters.location_class must list exact, approximate, or unknown')
        clean['location_class'] = list(dict.fromkeys(classes))
    for key in ('show_media_only', 'photos_only', 'videos_only', 'verified_only'):
        if key in display_filters:
            if not isinstance(display_filters[key], bool):
                raise ValueError(f'display_filters.{key} must be a boolean')
            clean[key] = display_filters[key]
    if 'keyword' in display_filters:
        keyword = display_filters['keyword']
        if not isinstance(keyword, str) or len(keyword) > 4096:
            raise ValueError('display_filters.keyword must be a string of at most 4096 characters')
        clean['keyword'] = keyword
    if 'sort_by' in display_filters:
        sort_by = display_filters['sort_by']
        if sort_by not in ('none', 'likes_desc', 'likes_asc', 'date_desc', 'date_asc'):
            raise ValueError('display_filters.sort_by is invalid')
        clean['sort_by'] = sort_by
    return clean


def _apply_display_filters(tweets: List[Dict[str, Any]],
                           display_filters: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    Apply display-time filters to tweets.
    These filters only affect what is shown, not what is stored.
    
    Supported filters:
        - min_likes: int
        - location_class: list of ['exact', 'approximate', 'unknown']
        - show_media_only: bool
    """
    if not display_filters:
        return tweets
    
    display_filters = normalize_display_filters(display_filters)
    filtered = tweets
    
    # Filter by min_likes
    min_likes = display_filters.get('min_likes')
    if min_likes is not None and min_likes > 0:
        filtered = [
            t for t in filtered
            if ((t.get('public_metrics', {}) or {}).get('like_count', 0) or 0) >= min_likes
        ]
    
    # Filter by location class
    location_classes = display_filters.get('location_class')
    if location_classes is not None:
        location_classes = [lc.lower() for lc in location_classes]
        filtered = [
            t for t in filtered
            if (t.get('location_class') or 'unknown').lower() in location_classes
        ]
    
    # Filter by media presence
    if display_filters.get('show_media_only'):
        filtered = [
            t for t in filtered
            if t.get('media') or t.get('entities', {}).get('media')
        ]

    # Each granular media switch is independent, matching the map controls.
    for key, types in (('photos_only', {'photo'}), ('videos_only', {'video', 'animated_gif'})):
        if display_filters.get(key):
            filtered = [
                tweet for tweet in filtered
                if any(
                    isinstance(media, dict) and media.get('type') in types
                    for media in (tweet.get('media') or [])
                )
            ]
    if display_filters.get('verified_only'):
        filtered = [tweet for tweet in filtered if (tweet.get('author') or {}).get('verified')]
    keyword = display_filters.get('keyword', '').strip().lower()
    if keyword:
        filtered = [
            tweet for tweet in filtered
            if keyword in str(tweet.get('text') or '').lower()
            or keyword in str((tweet.get('author') or {}).get('username') or '').lower()
        ]
    
    return filtered


def filter_tweets_to_domain(tweets: List[Dict[str, Any]], project_key: str) -> List[Dict[str, Any]]:
    """Drop any tweet whose point is not inside the project's authoritative
    domain (bounding box + polygon).

    Defense-in-depth for the core invariant "a tweet outside the selected
    domain must never plot": the collection pipeline already filters by domain,
    but this guarantees the *map* can't regress that — no matter where the
    tweets came from (a raw collection, a client-supplied payload to
    POST /maps/generate, or a stale 'filtered' set). It is a no-op when the
    project has no executed domain (nothing to be outside of), so ad-hoc
    renders that pass tweets directly still work.
    """
    if not tweets:
        return tweets
    try:
        from backend_api.utils.domain_bounds import resolve_project_domain
        from backend_services.twitter_api_io_v2.domain_collector_v2 import _within_domain
    except Exception as e:  # pragma: no cover - import guard
        logger.error(f"Domain containment check unavailable; hiding unverified tweets: {e}")
        return []

    # Single read+parse of the stored domain for both bounds and geometry
    # (this runs on every map render).
    bounds, geometry = resolve_project_domain(project_key)
    if not bounds:
        # No executed domain to enforce — render as-is.
        return tweets

    kept: List[Dict[str, Any]] = []
    dropped = 0
    for tweet in tweets:
        coords = (tweet.get("geo") or {}).get("coordinates") or {}
        lonlat = coords.get("coordinates") if isinstance(coords, dict) else None
        if not (isinstance(lonlat, list) and len(lonlat) == 2):
            dropped += 1
            continue  # no usable coordinates -> not plottable anyway
        try:
            lon, lat = float(lonlat[0]), float(lonlat[1])
        except (ValueError, TypeError, IndexError):
            dropped += 1
            continue
        if _within_domain(lat=lat, lon=lon, bounds=bounds, domain_geometry=geometry):
            kept.append(tweet)
        else:
            dropped += 1
    if dropped:
        logger.info(
            f"Map geo-filter dropped {dropped} out-of-domain tweet(s) for project {project_key}"
        )
    return kept


class MapService:
    """Service for managing deployment maps"""
    
    @staticmethod
    def generate_map(project_key: str, domain_geojson: Optional[Dict[str, Any]] = None,
                    tweets: Optional[List[Dict[str, Any]]] = None,
                    layer_config: Optional[Dict[str, Any]] = None,
                    display_filters: Optional[Dict[str, Any]] = None,
                    basemap: str = 'OpenStreetMap',
                    center: Optional[List[float]] = None,
                    zoom: int = 8,
                    collection_id: Optional[str] = None,
                    tweet_type: str = 'filtered') -> Dict[str, Any]:
        """
        Generate deployment map data as GeoJSON.
        
        Args:
            project_key: Project identifier
            domain_geojson: Domain layer GeoJSON (optional)
            tweets: List of tweets (if None, loads from storage)
            layer_config: Layer configuration (legacy, use display_filters)
            display_filters: Filters to apply at display time
            basemap: Base map tile provider
            center: Map center [lat, lon]
            zoom: Initial zoom level
            collection_id: Specific collection to use (optional)
            tweet_type: 'raw' or 'filtered' tweets from collection
        
        Returns:
            Map data with GeoJSON and metadata
        """
        try:
            if display_filters is not None:
                display_filters = normalize_display_filters(display_filters)
            # Default center (Oklahoma City)
            if not center:
                center = [35.5653, -97.9289]
            
            # If tweets not passed, load from storage
            active_collection_id = collection_id
            if tweets is None:
                try:
                    from backend_api.services.tweet_storage import TweetStorage
                    
                    if not collection_id:
                        active_collection_id = TweetStorage.get_active_collection(project_key)
                    
                    if active_collection_id:
                        tweets = TweetStorage.get_collection_tweets(
                            project_key, active_collection_id, tweet_type
                        )
                        logger.info(f"Loaded {len(tweets)} tweets from collection {active_collection_id}")
                    else:
                        tweets = []
                        logger.info(f"No active collection for project {project_key}")
                except Exception as e:
                    logger.warning(f"Failed to load tweets from storage: {e}")
                    tweets = []
            
            # Apply display filters (these don't affect stored data)
            if display_filters:
                tweets = _apply_display_filters(tweets, display_filters)
            
            # Legacy support: layer_config.min_likes
            if layer_config and not display_filters:
                min_likes = layer_config.get('min_likes')
                if min_likes:
                    display_filters = {'min_likes': min_likes}
                    tweets = _apply_display_filters(tweets, display_filters)
            
            # Defense-in-depth: never plot a tweet outside the project's
            # authoritative domain, whatever the source of `tweets` (storage,
            # raw, or a client-supplied payload). No-op without an executed domain.
            tweets = filter_tweets_to_domain(tweets, project_key)

            # Build GeoJSON FeatureCollection
            features = []
            
            # Add domain layers if provided
            if domain_geojson and domain_geojson.get('features'):
                for feature in domain_geojson['features']:
                    # Add layer metadata
                    feature_props = feature.get('properties', {})
                    feature_props['layer_type'] = 'domain'
                    features.append(feature)
            
            # Add tweet markers as Point features
            if tweets:
                for tweet in tweets:
                    # Extract coordinates
                    coords = (tweet.get("geo") or {}).get("coordinates") or {}
                    lonlat = coords.get("coordinates") if isinstance(coords, dict) else None
                    
                    if not (isinstance(lonlat, list) and len(lonlat) == 2):
                        continue
                    
                    try:
                        lon, lat = float(lonlat[0]), float(lonlat[1])
                        # Validate coordinates
                        if not (-180 <= lon <= 180 and -90 <= lat <= 90):
                            continue
                    except (ValueError, TypeError, IndexError):
                        continue
                    
                    # Determine color based on location class
                    loc_class = (tweet.get("location_class") or "unknown").lower()
                    if loc_class == "exact":
                        color = "green"
                    elif loc_class == "approximate":
                        color = "orange"
                    else:
                        color = "red"
                    
                    # Create Point feature for tweet
                    tweet_feature = {
                        "type": "Feature",
                        "geometry": {
                            "type": "Point",
                            "coordinates": [lon, lat]
                        },
                        "properties": {
                            "layer_type": "tweet",
                            "tweet_id": tweet.get("id"),
                            "text": tweet.get("text", ""),
                            "likes": int((tweet.get("public_metrics") or {}).get("like_count") or 0),
                            "location_class": loc_class,
                            "color": color,
                            "username": (tweet.get("author") or {}).get("username", ""),
                            "created_at": tweet.get("created_at", "")
                        }
                    }
                    features.append(tweet_feature)
            
            # Create GeoJSON FeatureCollection
            geojson = {
                "type": "FeatureCollection",
                "features": features
            }
            
            tweet_count = len([f for f in features if f.get('properties', {}).get('layer_type') == 'tweet'])
            domain_feature_count = len([f for f in features if f.get('properties', {}).get('layer_type') == 'domain'])
            
            # Build map data response
            map_data = {
                "id": f"map_{project_key}_{int(datetime.now().timestamp())}",
                "project_key": project_key,
                "geojson": geojson,
                "center": center,
                "zoom": zoom,
                "basemap": basemap,
                "tweet_count": tweet_count,
                "domain_feature_count": domain_feature_count,
                "collection_id": active_collection_id,
                "tweet_type": tweet_type,
                "created_at": datetime.now().isoformat()
            }
            
            # Save map VIEW state to project directory
            # Note: We no longer store tweets here - they live in TweetStorage
            project_dir = get_project_dir(project_key)
            map_state_path = project_dir / 'deployment_map_state.json'
            
            map_state = {
                "center": center,
                "zoom": zoom,
                "basemap": basemap,
                "collection_id": active_collection_id,
                "tweet_type": tweet_type,
                "display_filters": display_filters,
                "tweet_count": tweet_count,
                "domain_feature_count": domain_feature_count,
                "created_at": map_data["created_at"]
            }
            
            # Use file lock for concurrent write protection
            if not has_request_context():
                with map_state_lock(project_dir):
                    atomic_json_write(map_state_path, map_state)
            
            logger.info(f"Generated map for project {project_key} with {len(features)} features "
                       f"(collection: {active_collection_id})")
            
            return map_data
            
        except ValueError:
            raise
        except Exception as e:
            logger.error(f"Error generating map: {e}")
            raise Exception(f"Failed to generate map: {e}")
    
    @staticmethod
    def get_map(map_id: str, project_key: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """
        Get map data by ID or project key.
        
        Loads view settings from deployment_map_state.json and tweets from TweetStorage.
        """
        try:
            if project_key:
                project_dir = get_project_dir(project_key)
                map_state_path = project_dir / 'deployment_map_state.json'
                
                map_state = MapService.get_saved_state(project_key)
                if map_state:
                    
                    # Load tweets from storage using saved collection reference
                    collection_id = map_state.get('collection_id')
                    tweet_type = map_state.get('tweet_type', 'filtered')
                    display_filters = map_state.get('display_filters')
                    tweets = []
                    
                    if collection_id:
                        try:
                            from backend_api.services.tweet_storage import TweetStorage
                            tweets = TweetStorage.get_collection_tweets(
                                project_key, collection_id, tweet_type
                            )
                            
                            # Apply display filters
                            if display_filters:
                                tweets = _apply_display_filters(tweets, display_filters)
                        except Exception as e:
                            logger.warning(f"Failed to load tweets from storage: {e}")
                    
                    # Defense-in-depth: drop any tweet outside the project's
                    # authoritative domain before plotting (no-op without a domain).
                    tweets = filter_tweets_to_domain(tweets, project_key)

                    # Generate GeoJSON from tweets
                    features = []
                    for tweet in tweets:
                        coords = (tweet.get("geo") or {}).get("coordinates") or {}
                        lonlat = coords.get("coordinates") if isinstance(coords, dict) else None
                        
                        if isinstance(lonlat, list) and len(lonlat) == 2:
                            try:
                                lon, lat = float(lonlat[0]), float(lonlat[1])
                                if -180 <= lon <= 180 and -90 <= lat <= 90:
                                    loc_class = (tweet.get("location_class") or "unknown").lower()
                                    color = "green" if loc_class == "exact" else "orange" if loc_class == "approximate" else "red"
                                    
                                    features.append({
                                        "type": "Feature",
                                        "geometry": {"type": "Point", "coordinates": [lon, lat]},
                                        "properties": {
                                            "layer_type": "tweet",
                                            "tweet_id": tweet.get("id"),
                                            "text": tweet.get("text", ""),
                                            "likes": int((tweet.get("public_metrics") or {}).get("like_count") or 0),
                                            "location_class": loc_class,
                                            "color": color,
                                            "username": (tweet.get("author") or {}).get("username", ""),
                                            "created_at": tweet.get("created_at", "")
                                        }
                                    })
                            except (ValueError, TypeError):
                                continue
                    
                    return {
                        "id": map_id or f"map_{project_key}",
                        "project_key": project_key,
                        "geojson": {"type": "FeatureCollection", "features": features},
                        "center": map_state.get("center", [35.5653, -97.9289]),
                        "zoom": map_state.get("zoom", 8),
                        "basemap": map_state.get("basemap", "OpenStreetMap"),
                        "tweet_count": len(features),
                        "collection_id": collection_id,
                        "tweet_type": tweet_type,
                        "display_filters": display_filters,
                        "created_at": map_state.get("created_at")
                    }
            
            return None
            
        except Exception as e:
            logger.error(f"Error getting map: {e}")
            return None
    
    @staticmethod
    def save_state(project_key: str, 
                   center: Optional[List[float]] = None,
                   zoom: Optional[int] = None,
                   basemap: Optional[str] = None,
                   display_filters: Optional[Dict[str, Any]] = None,
                   collection_id: Optional[str] = None,
                   tweet_type: Optional[str] = None,
                   domain_visible: Optional[bool] = None,
                   tweets_visible: Optional[bool] = None) -> Dict[str, Any]:
        """
        Save current map state (view settings, filters) without regenerating.
        This is the state that will be used for exports.
        
        Args:
            project_key: Project identifier
            center: Map center [lat, lon]
            zoom: Zoom level
            basemap: Basemap type
            display_filters: Display filters (location_class, min_likes, etc.)
            collection_id: Active tweet collection ID
            tweet_type: 'raw' or 'filtered'
            domain_visible: Whether domain layers are visible
            tweets_visible: Whether tweet layers are visible
        
        Returns:
            Success response with saved state
        """
        try:
            if display_filters is not None:
                display_filters = normalize_display_filters(display_filters)
            project_dir = get_project_dir(project_key)
            map_state_path = project_dir / 'deployment_map_state.json'

            if has_request_context():
                from backend_api.services.control_store import personal_view
                existing = MapService.get_saved_state(project_key) or {}
                changes = {'center': center, 'zoom': zoom, 'basemap': basemap, 'display_filters': display_filters,
                           'collection_id': collection_id, 'tweet_type': tweet_type,
                           'domain_visible': domain_visible, 'tweets_visible': tweets_visible}
                existing.update({key: value for key, value in changes.items() if value is not None})
                existing['saved_at'] = datetime.now(timezone.utc).isoformat()
                saved = personal_view(project_key, existing)
                return {'success': True, 'message': 'Personal map view saved', 'state': saved['view'], 'revision': saved['revision']}
            
            # Read-modify-write the whole map state under the lock so two
            # concurrent save_state calls can't clobber each other — the read of
            # existing state must happen inside the lock, not before it.
            with map_state_lock(project_dir):
                existing_state = {}
                if map_state_path.exists():
                    try:
                        with open(map_state_path, 'r') as f:
                            existing_state = json.load(f)
                    except (json.JSONDecodeError, IOError):
                        existing_state = {}

                # Update with new values (only if provided)
                map_state = {
                    "center": center if center is not None else existing_state.get("center", [35.5653, -97.9289]),
                    "zoom": zoom if zoom is not None else existing_state.get("zoom", 8),
                    "basemap": basemap if basemap is not None else existing_state.get("basemap", "OpenStreetMap"),
                    "collection_id": collection_id if collection_id is not None else existing_state.get("collection_id"),
                    "tweet_type": tweet_type if tweet_type is not None else existing_state.get("tweet_type", "filtered"),
                    "display_filters": display_filters if display_filters is not None else existing_state.get("display_filters"),
                    "domain_visible": (
                        domain_visible
                        if domain_visible is not None
                        else existing_state.get("domain_visible", True)
                    ),
                    "tweets_visible": (
                        tweets_visible
                        if tweets_visible is not None
                        else existing_state.get("tweets_visible", True)
                    ),
                    # UTC + offset suffix so the React frontend's
                    # `new Date(...).toLocaleString()` converts to the user's
                    # local timezone instead of mis-parsing it as local time.
                    "saved_at": datetime.now(timezone.utc).isoformat(),
                    # Preserve counts from previous generation
                    "tweet_count": existing_state.get("tweet_count", 0),
                    "domain_feature_count": existing_state.get("domain_feature_count", 0),
                }
                atomic_json_write(map_state_path, map_state)
            
            logger.info(f"Saved map state for project {project_key}")
            
            return {
                'success': True,
                'message': 'Map state saved successfully',
                'state': map_state
            }
            
        except ValueError:
            raise
        except Exception as e:
            logger.error(f"Error saving map state: {e}")
            raise Exception(f"Failed to save map state: {e}")
    
    @staticmethod
    def get_saved_state(project_key: str) -> Optional[Dict[str, Any]]:
        """
        Get the saved map state for a project.
        Used to check current saved state vs. live state.
        
        Returns:
            Saved map state dict or None if no state saved
        """
        try:
            if has_request_context():
                from backend_api.services.control_store import personal_view, project_state
                own = personal_view(project_key)['view']
                if own:
                    return own
                published = project_state(project_key)['published_view']
                if published:
                    return published
            project_dir = get_project_dir(project_key)
            map_state_path = project_dir / 'deployment_map_state.json'
            
            if not map_state_path.exists():
                return None
            
            with open(map_state_path, 'r') as f:
                return json.load(f)
                
        except Exception as e:
            logger.error(f"Error getting saved map state: {e}")
            return None
    
    @staticmethod
    def add_annotation(project_key: str, annotation_data: Dict[str, Any]) -> Dict[str, Any]:
        """Add image annotation to map"""
        try:
            project_dir = get_project_dir(project_key)
            images_dir = project_dir / 'map_images'
            images_dir.mkdir(parents=True, exist_ok=True)
            
            # Save annotation metadata
            annotation_id = f"annotation_{uuid.uuid4().hex}"
            # Tracks the written image (if any) so a later cap rejection can roll
            # it back instead of orphaning the file.
            image_path = None
            image_bytes = None
            ext = None
            annotation_data = dict(annotation_data)

            # Save image if provided
            if 'image_data' in annotation_data:
                import base64
                image_data = annotation_data['image_data']
                if not isinstance(image_data, str) or not image_data.strip():
                    raise ValueError("image_data must be a non-empty base64 string")

                if image_data.startswith('data:'):
                    # Extract base64 data
                    header, encoded = image_data.split(',', 1)
                    if ';base64' not in header.lower():
                        raise ValueError("Only base64-encoded data URIs are supported")
                    image_bytes = base64.b64decode(encoded, validate=True)
                else:
                    image_bytes = base64.b64decode(image_data, validate=True)

                if len(image_bytes) > MAX_ANNOTATION_IMAGE_BYTES:
                    raise ValueError(
                        f"Annotation image exceeds maximum size of {MAX_ANNOTATION_IMAGE_BYTES // (1024 * 1024)} MB"
                    )
                
                image_filename = annotation_data.get('image_filename', 'annotation.jpg')
                ext = (os.path.splitext(image_filename)[1] or '.jpg').lower()
                if ext not in ALLOWED_ANNOTATION_EXTENSIONS:
                    raise ValueError(
                        f"Unsupported annotation image extension: {ext}. "
                        f"Allowed: {', '.join(sorted(ALLOWED_ANNOTATION_EXTENSIONS))}"
                    )
                # Only expose the relative path — never the absolute server path,
                # which would leak the filesystem layout to every client.
                annotation_data['relative_path'] = f"map_images/{annotation_id}{ext}"
            
            annotation_data['id'] = annotation_id
            annotation_data['created_at'] = datetime.now().isoformat()
            
            # Save to annotations file under the project map-state lock so two
            # concurrent adds can't lose each other's update, and write
            # atomically so a reader never sees a half-written file.
            annotations_file = project_dir / 'annotations.json'
            with map_state_lock(project_dir):
                annotations = []
                if annotations_file.exists():
                    try:
                        with open(annotations_file, 'r') as f:
                            annotations = json.load(f)
                    except (json.JSONDecodeError, IOError):
                        annotations = []
                if not isinstance(annotations, list):
                    annotations = []
                if len(annotations) >= MAX_IMAGE_ANNOTATIONS_PER_PROJECT:
                    raise ValueError(
                        f"Too many image annotations for this project "
                        f"(max {MAX_IMAGE_ANNOTATIONS_PER_PROJECT})"
                    )
                # Check both budgets and write the image under the same lock
                # as the metadata. Concurrent additions cannot exceed a budget
                # or overwrite another annotation's evidence.
                if image_bytes is not None:
                    existing_bytes = sum(
                        p.stat().st_size for p in images_dir.iterdir() if p.is_file()
                    )
                    if existing_bytes + len(image_bytes) > MAX_TOTAL_ANNOTATION_IMAGE_BYTES:
                        raise ValueError(
                            "Annotation image storage limit reached for this project "
                            f"(max {MAX_TOTAL_ANNOTATION_IMAGE_BYTES // (1024 * 1024)} MB)"
                        )
                    image_path = images_dir / f"{annotation_id}{ext}"
                    with open(image_path, 'xb') as f:
                        f.write(image_bytes)
                try:
                    annotations.append(annotation_data)
                    atomic_json_write(annotations_file, annotations)
                except Exception:
                    if image_path is not None:
                        image_path.unlink(missing_ok=True)
                    raise

            return {
                'success': True,
                'annotation': annotation_data
            }
            
        except Exception as e:
            logger.error(f"Error adding annotation: {e}")
            raise Exception(f"Failed to add annotation: {e}")

    # --- Vector (drawn) map annotations -------------------------------------
    @staticmethod
    def get_vector_annotations(project_key: str) -> Dict[str, Any]:
        """Return the project's user-drawn vector annotations as a GeoJSON
        FeatureCollection (empty when none). Stored separately from the image
        annotations.json so the two don't collide."""
        if has_request_context():
            from backend_api.services.control_store import list_layers
            features = []
            for layer in list_layers(project_key):
                features.extend(layer['features']['features'])
            return {'type': 'FeatureCollection', 'features': features}
        project_dir = get_project_dir(project_key)
        path = project_dir / 'map_annotations.geojson'
        if not path.exists():
            return {'type': 'FeatureCollection', 'features': []}
        try:
            with open(path, 'r') as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get('features'), list):
                return data
        except (json.JSONDecodeError, IOError) as e:
            logger.warning("Corrupt map_annotations.geojson for %s: %s", project_key, e)
        return {'type': 'FeatureCollection', 'features': []}

    @staticmethod
    def save_vector_annotations(project_key: str, feature_collection: Dict[str, Any]) -> Dict[str, Any]:
        """Replace the project's vector annotations with the given FeatureCollection
        (the client sends the full set). Validates shape, caps the feature count,
        and writes atomically under the map-state lock."""
        if not isinstance(feature_collection, dict) or feature_collection.get('type') != 'FeatureCollection':
            raise ValueError("annotations must be a GeoJSON FeatureCollection")
        features = feature_collection.get('features')
        if not isinstance(features, list):
            raise ValueError("FeatureCollection.features must be a list")
        if len(features) > MAX_VECTOR_ANNOTATIONS:
            raise ValueError(f"Too many annotations (max {MAX_VECTOR_ANNOTATIONS})")
        clean_features = []
        for feat in features:
            if isinstance(feat, dict) and isinstance(feat.get('geometry'), dict):
                props = feat.get('properties')
                clean_features.append({
                    'type': 'Feature',
                    'geometry': feat.get('geometry'),
                    'properties': _scrub_annotation_value(props) if isinstance(props, dict) else {},
                })
        fc = {'type': 'FeatureCollection', 'features': clean_features}
        coord_count = sum(
            _count_geojson_coordinates((feat.get('geometry') or {}).get('coordinates'))
            for feat in clean_features
        )
        if coord_count > MAX_VECTOR_ANNOTATION_COORDINATES:
            raise ValueError(f"Annotation geometry is too large (max {MAX_VECTOR_ANNOTATION_COORDINATES} coordinates)")
        payload_size = len(json.dumps(fc, separators=(',', ':')).encode('utf-8'))
        if payload_size > MAX_VECTOR_ANNOTATION_BYTES:
            raise ValueError(f"Annotation payload is too large (max {MAX_VECTOR_ANNOTATION_BYTES} bytes)")
        project_dir = get_project_dir(project_key)
        with map_state_lock(project_dir):
            atomic_json_write(project_dir / 'map_annotations.geojson', fc)
        return fc
