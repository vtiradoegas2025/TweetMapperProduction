"""
Domain-focused archive collector using twitterAPI.io client.

Consumes a config dict and returns summary + normalized tweets for a single
historical search. Real-time collection lives in `streaming_client.py` and is
exposed via the SSE endpoints in `backend_api/routes/streaming.py` — this
module no longer handles the realtime path.
"""
from __future__ import annotations

import json
import os
import fcntl
import logging
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from .client import TwitterApiIOClient, TweetSearchError
from .query_builder import build_query
from .text_geolocation import extract_location_from_text

logger = logging.getLogger(__name__)

# Baseline severe-weather terms used to keep collection focused when user
# query terms are too broad or missing.
DEFAULT_SEVERE_WEATHER_TERMS = [
    "#tornado",
    "#hail",
    "#severeweather",
    "#okwx",
    "#txwx",
    "#kswx",
    "#mowx",
    "tornado",
    "twister",
    "funnel cloud",
    "severe weather",
    "tornado warning",
    "thunderstorm warning",
    "hail",
    "wind damage",
    "storm damage",
]

DEFAULT_SEVERE_WEATHER_QUERY_GROUP = (
    '(#tornado OR #hail OR #severeweather OR "tornado warning" '
    'OR "thunderstorm warning" OR "severe weather")'
)
VALID_QUERY_MODES = {"guided", "raw"}


def _utcnow() -> datetime:
    """Return current UTC time as timezone-aware datetime."""
    return datetime.now(timezone.utc)


def _ensure_utc(dt: datetime) -> datetime:
    """Normalize datetime to timezone-aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _iso_utc_z(dt: datetime) -> str:
    """Serialize datetime to second precision ISO-8601 with Z suffix."""
    return _ensure_utc(dt).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _within_bounds(lat: float, lon: float, bounds: Dict[str, float]) -> bool:
    """Quick rectangular bounding-box check (pre-filter)."""
    try:
        # Fail closed: bounds are mandatory for coordinate-bearing tweets.
        if not bounds or any(bounds.get(k) is None for k in ("south", "north", "west", "east")):
            return False
        south = float(bounds.get("south"))
        north = float(bounds.get("north"))
        west = float(bounds.get("west"))
        east = float(bounds.get("east"))
        # Bounds must be plausible WGS84 lat/lon.
        if (
            south < -90 or south > 90 or
            north < -90 or north > 90 or
            west < -180 or west > 180 or
            east < -180 or east > 180
        ):
            logger.warning(
                f"Out-of-range bounds detected (south={south}, north={north}, west={west}, east={east}); "
                "treating all coordinates as out-of-bounds"
            )
            return False
        if south > north or west > east:
            logger.warning(
                f"Invalid bounds detected (south={south}, north={north}, west={west}, east={east}); "
                "treating all coordinates as out-of-bounds"
            )
            return False
        return (south <= lat <= north) and (west <= lon <= east)
    except Exception:
        return False


def _within_domain(lat: float, lon: float, bounds: Dict[str, float],
                   domain_geometry: Optional[Any] = None) -> bool:
    """
    Check if a point is within the project domain.

    Uses a two-stage approach for speed + precision:
    1. Bounding-box pre-filter (fast reject for points clearly outside)
    2. Shapely point-in-polygon test against the actual domain geometry

    Falls back to bounding-box-only when no polygon geometry is available
    (e.g. domain is point/line features only).
    """
    if not _within_bounds(lat, lon, bounds):
        return False

    if domain_geometry is None:
        # No polygon geometry available — bounding box is all we have.
        return True

    try:
        from shapely.geometry import Point
        # ``covers`` is intentionally inclusive of the polygon boundary.
        # A tweet whose coordinate is exactly on an executed-domain edge is
        # still physically in the selected area; ``contains`` would reject it.
        return domain_geometry.covers(Point(lon, lat))
    except Exception:
        # Fail CLOSED. We were handed a geometry but could not evaluate
        # containment (e.g. it arrived as a serialized WKT string instead of a
        # Shapely object, or Shapely raised on an invalid polygon). The bbox
        # pre-filter already passed, but the bounding box is not the domain —
        # admitting a point we could not verify is inside the polygon would let
        # out-of-domain tweets plot. Dropping is the safe choice and matches the
        # rest of the pipeline, which fails closed on bad spatial input.
        return False


def _extract_coordinates_from_text(text: str) -> Optional[Tuple[float, float]]:
    """
    Extract geographic coordinates from tweet text.
    Handles various formats:
    - Decimal degrees: "35.1234, -97.5678" or "35.1234,-97.5678"
    - With labels: "lat: 35.1234 lon: -97.5678" or "latitude: 35.1234 longitude: -97.5678"
    - Degree notation: "35.1234°N, 97.5678°W" (converts to decimal)
    - Common patterns: "35.1234, -97.5678" (assumes lat, lon order)
    
    Args:
        text: Tweet text to search for coordinates
        
    Returns:
        Tuple of (lat, lon) if found and valid, None otherwise
    """
    if not text:
        return None
    
    # Pattern 1: Decimal degrees with comma separator (lat, lon)
    # Requires decimal precision to avoid false positives like "10,000 people".
    # Matches: "35.1234, -97.5678" or "35.1234,-97.5678".
    pattern1 = r'(?<!\d)(-?\d{1,3}\.\d{2,})\s*,\s*(-?\d{1,3}\.\d{2,})(?!\d)'
    matches = re.findall(pattern1, text)
    
    for match in matches:
        try:
            val1 = float(match[0])
            val2 = float(match[1])
            
            # Determine which is lat and which is lon based on valid ranges
            # Latitude: -90 to 90, Longitude: -180 to 180
            # If both are in lat range, assume first is lat, second is lon
            if -90 <= val1 <= 90 and -180 <= val2 <= 180:
                lat, lon = val1, val2
            elif -90 <= val2 <= 90 and -180 <= val1 <= 180:
                lat, lon = val2, val1
            else:
                continue
            
            # Validate final coordinates
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                return (lat, lon)
        except (ValueError, TypeError):
            continue
    
    # Pattern 2: Degree notation with N/S/E/W (e.g., "35.1234°N, 97.5678°W")
    pattern2 = r'(-?\d+\.?\d*)\s*°?\s*([NS])\s*,?\s*(-?\d+\.?\d*)\s*°?\s*([EW])'
    matches = re.findall(pattern2, text, re.IGNORECASE)
    
    for match in matches:
        try:
            val1 = float(match[0])
            dir1 = match[1].upper()
            val2 = float(match[2])
            dir2 = match[3].upper()
            
            # Convert to decimal degrees
            lat = val1 if dir1 == 'N' else -val1
            lon = val2 if dir2 == 'E' else -val2
            
            # Validate
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                return (lat, lon)
        except (ValueError, TypeError):
            continue
    
    # Pattern 3: Labeled coordinates (e.g., "lat: 35.1234 lon: -97.5678")
    pattern3 = r'(?:lat|latitude)[:\s]+(-?\d+\.?\d*).*?(?:lon|lng|longitude)[:\s]+(-?\d+\.?\d*)'
    match = re.search(pattern3, text, re.IGNORECASE)
    if match:
        try:
            lat = float(match.group(1))
            lon = float(match.group(2))
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                return (lat, lon)
        except (ValueError, TypeError):
            pass
    
    # Pattern 4: Labeled coordinates reversed (e.g., "lon: -97.5678 lat: 35.1234")
    pattern4 = r'(?:lon|lng|longitude)[:\s]+(-?\d+\.?\d*).*?(?:lat|latitude)[:\s]+(-?\d+\.?\d*)'
    match = re.search(pattern4, text, re.IGNORECASE)
    if match:
        try:
            lon = float(match.group(1))
            lat = float(match.group(2))
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                return (lat, lon)
        except (ValueError, TypeError):
            pass
    
    return None


def _classify_location(tweet: Dict[str, Any]) -> str:
    """
    Assign a location class for map pin color logic:
    - exact: explicit coordinates (coordinate_source == "exact" or "text_coords")
    - approximate: derived from place bbox or city name (coordinate_source == "bbox_center" or "text_city")
    - unknown: no location information available
    """
    geo = tweet.get('geo') if isinstance(tweet.get('geo'), dict) else {}
    coordinate_source = geo.get("coordinate_source")
    coords = geo.get("coordinates")

    # Check coordinate source first (most reliable)
    if coordinate_source in ("exact", "text_coords", "text_extracted"):
        return "exact"
    elif coordinate_source in ("bbox_center", "text_city"):
        return "approximate"

    # Fallback: check if coordinates exist (legacy support)
    if isinstance(coords, dict) and isinstance(coords.get("coordinates"), list):
        # If we have coordinates but no source, check if place info exists
        if geo.get("place"):
            return "approximate"
        return "exact"

    return "unknown"


def _normalize_terms(terms: List[Any]) -> List[str]:
    """Normalize, de-duplicate, and preserve order for keyword terms."""
    out: List[str] = []
    seen = set()
    for raw in terms or []:
        term = str(raw or "").strip().lower()
        if not term or term in seen:
            continue
        seen.add(term)
        out.append(term)
    return out


def _is_severe_weather_relevant(tweet: Dict[str, Any], severe_terms: List[str]) -> bool:
    """
    Check whether tweet text appears relevant to severe weather.
    Used as an extra quality filter to reduce unrelated pulls.
    """
    text = tweet.get('text') if isinstance(tweet.get('text'), str) else ''
    text = text.lower()
    if not text:
        return False

    for term in severe_terms:
        if not term:
            continue

        # Hashtags and multi-word phrases are matched by substring.
        if term.startswith("#") or " " in term:
            if term in text:
                return True
            continue

        # Single tokens are matched on word boundaries.
        if re.search(rf'(?<![a-z0-9_]){re.escape(term)}(?![a-z0-9_])', text):
            return True

    return False


def _resolve_query_mode(config: Dict[str, Any]) -> str:
    """Resolve and normalize query mode with safe fallback to guided."""
    query_mode = str(config.get("query_mode", "guided") or "guided").strip().lower()
    if query_mode not in VALID_QUERY_MODES:
        logger.warning(f"Invalid query_mode '{query_mode}' received; defaulting to guided")
        return "guided"
    return query_mode


def _compile_query(config: Dict[str, Any]) -> Tuple[str, str]:
    """
    Compile search query from config.

    Modes:
      - guided: build query from hashtags/terms/location keywords (existing behavior)
      - raw: pass raw_query directly (no auto fallback/injection)

    Returns:
      tuple(query, query_mode)
    """
    query_mode = _resolve_query_mode(config)

    hashtags = list(config.get("hashtags") or [])
    extra_terms = list(config.get("extra_terms") or [])
    location_keywords = list(config.get("location_keywords") or [])

    if query_mode == "raw":
        raw_query = str(config.get("raw_query") or "").strip()
        if not raw_query:
            raise ValueError("raw_query is required when query_mode is 'raw'")
        return raw_query, query_mode

    query = build_query(hashtags=hashtags, extra_terms=extra_terms, location_keywords=location_keywords) or ""

    # If no weather terms were provided but location keywords were, prepend a
    # default severe-weather group to keep results relevant.
    if location_keywords and not hashtags and not extra_terms:
        query = f"{DEFAULT_SEVERE_WEATHER_QUERY_GROUP} {query}".strip()

    # Guided mode fallback baseline when no query terms are provided.
    if not query:
        query = DEFAULT_SEVERE_WEATHER_QUERY_GROUP
        logger.info("No guided query terms provided; using default severe-weather query baseline")

    if not query:
        logger.warning("Empty query string - API may return unexpected results or reject the request")

    # When media is required (always true for guided presets), append the
    # has:media operator so the API filters at the source — avoids fetching
    # hundreds of text-only tweets that would be dropped post-collection.
    if bool(config.get("media_required", False)):
        query = f"{query} has:media"

    return query, query_mode


def _ensure_tweet_coordinates(tweet: Dict[str, Any]) -> None:
    """Populate coordinates from text when geo data is absent."""
    geo = tweet.get('geo') if isinstance(tweet.get('geo'), dict) else {}
    coords = geo.get("coordinates")
    if coords and isinstance(coords, dict) and coords.get("coordinates"):
        return

    extracted = extract_location_from_text(tweet.get('text', ''))
    if not extracted:
        return

    tweet['geo'] = {**geo, **extracted}


def apply_collection_filters(
    tweets: List[Dict[str, Any]],
    config: Dict[str, Any],
    *,
    dedupe: bool = True,
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """
    Apply shared collection filters and return filtered tweets + detailed counters.

    Shared between archive collection (collect()), streaming sessions
    (routes/streaming.py), and the in-progress job preview endpoint
    (routes/jobs.py) so every path applies the same bounds, blocked-user,
    min-likes, verified-only, media-required, and severe-weather filters.
    """
    domain_bounds = config.get("domain_bounds") or {}
    domain_geometry = config.get("domain_geometry")  # Shapely prepared geometry or None
    blocked_users = {str(u).strip().lstrip('@').lower() for u in (config.get('blocked_users') or [])}
    min_likes = int(config.get("min_likes", 0))
    verified_only = bool(config.get("verified_only", False))
    media_required = bool(config.get("media_required", False))
    severe_weather_only = bool(config.get("severe_weather_only", False))
    severe_terms = _normalize_terms(DEFAULT_SEVERE_WEATHER_TERMS + list(config.get("severe_terms") or []))
    if config.get('_automation_hazard') == 'tornado':
        severe_terms = ['tornado', 'tornadoes', 'tornadic', 'funnel cloud']

    filtered: List[Dict[str, Any]] = []
    counts: Dict[str, int] = {
        "fetched": len(tweets or []),
        "dropped_blocked_users": 0,
        "dropped_non_relevant": 0,
        "dropped_likes": 0,
        "dropped_unverified": 0,
        "dropped_without_media": 0,
        "dropped_out_of_bounds": 0,
        "dropped_invalid_coordinates": 0,
        "dropped_no_coordinates": 0,
        "dropped_invalid_tweets": 0,
        "after_filters": 0,
        "dropped_duplicates": 0,
        "raw": len(tweets or []),
        "filtered": 0,
        "unique_written": 0,
    }

    for tweet in tweets or []:
        if not isinstance(tweet, dict):
            counts['dropped_invalid_tweets'] += 1
            continue
        _ensure_tweet_coordinates(tweet)

        user_obj = tweet.get('author') if isinstance(tweet.get('author'), dict) else {}
        username = str(user_obj.get('username') or '').strip().lstrip('@').lower()
        if username and username in blocked_users:
            counts["dropped_blocked_users"] += 1
            continue

        if severe_weather_only and not _is_severe_weather_relevant(tweet, severe_terms):
            counts["dropped_non_relevant"] += 1
            continue

        metrics = tweet.get('public_metrics') if isinstance(tweet.get('public_metrics'), dict) else {}
        try:
            likes = max(0, int(metrics.get('like_count') or 0))
        except (TypeError, ValueError, OverflowError):
            likes = 0
        if likes < min_likes:
            counts["dropped_likes"] += 1
            continue

        if verified_only:
            is_verified = any(
                value is True or value == 1 or (isinstance(value, str) and value.strip().lower() in ('true', '1'))
                for value in (user_obj.get('verified'), user_obj.get('is_blue_verified'))
            )
            if not is_verified:
                counts["dropped_unverified"] += 1
                continue

        if media_required:
            entities = tweet.get('entities') if isinstance(tweet.get('entities'), dict) else {}
            media = tweet.get('media') or entities.get('media') or []
            if not isinstance(media, list) or not any(
                isinstance(item, dict) and item.get('type') in ('photo', 'video', 'animated_gif')
                for item in media
            ):
                counts["dropped_without_media"] += 1
                continue

        geo = tweet.get('geo') if isinstance(tweet.get('geo'), dict) else {}
        coords = geo.get('coordinates', {})
        lonlat = coords.get("coordinates") if isinstance(coords, dict) else None
        if isinstance(lonlat, list) and len(lonlat) == 2:
            try:
                lat_val = float(lonlat[1])
                lon_val = float(lonlat[0])
                if (isinstance(lonlat[0], bool) or isinstance(lonlat[1], bool)
                        or not math.isfinite(lat_val) or not math.isfinite(lon_val)
                        or not -90 <= lat_val <= 90 or not -180 <= lon_val <= 180):
                    counts['dropped_invalid_coordinates'] += 1
                    continue
                # Domain bounds are mandatory — only keep tweets within domain.
                # Uses precise point-in-polygon when geometry is available;
                # falls back to bounding-box when it is not.
                if not _within_domain(lat=lat_val, lon=lon_val, bounds=domain_bounds,
                                      domain_geometry=domain_geometry):
                    counts["dropped_out_of_bounds"] += 1
                    continue
            except (ValueError, TypeError, IndexError) as e:
                logger.debug(f"Skipping tweet {tweet.get('id')} due to invalid coordinates: {e}")
                counts["dropped_invalid_coordinates"] += 1
                continue
        else:
            # No usable coordinates — cannot verify location is within domain.
            # Drop the tweet; it cannot be plotted on the map.
            counts["dropped_no_coordinates"] += 1
            continue

        tweet["location_class"] = _classify_location(tweet)
        filtered.append(tweet)

    counts["after_filters"] = len(filtered)

    if dedupe:
        unique = _dedupe(set(), filtered)
        counts["dropped_duplicates"] = len(filtered) - len(unique)
    else:
        unique = filtered

    counts["filtered"] = len(unique)
    counts["unique_written"] = len(unique)

    return unique, counts


def _dedupe(existing_ids: set, tweets: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for t in tweets:
        tid = t.get("id")
        if not tid or tid in existing_ids:
            continue
        existing_ids.add(tid)
        out.append(t)
    return out


def _append_to_archive(archive_path: str, tweets: List[Dict[str, Any]]) -> Optional[str]:
    """
    Append tweets to a JSON Lines archive; create file if missing.
    Each line is a normalized tweet dict with potential derived fields.

    Returns:
        None on success, or a warning string describing the failure.
    """
    if not archive_path or not tweets:
        return None
    try:
        os.makedirs(os.path.dirname(archive_path), exist_ok=True)
    except (OSError, PermissionError) as e:
        msg = f"Failed to create archive directory: {e}. Archive was not written."
        logger.warning(msg)
        return msg

    try:
        with open(archive_path, "a", encoding="utf-8") as f:
            # Serialize concurrent appends (multiple collection runs can target
            # the same per-day archive file) and fsync so a crash can't leave a
            # torn line. flock auto-releases on close; the explicit unlock keeps
            # the critical section tight. fcntl is available on the supported
            # Linux production and macOS development platforms.
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                for t in tweets:
                    f.write(json.dumps(t, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except (OSError, PermissionError, IOError) as e:
        msg = f"Failed to write to archive file {archive_path}: {e}. Archive was not written."
        logger.warning(msg)
        return msg

    return None


def _slugify(value: str) -> str:
    """
    Simple slugify to create filesystem-safe identifiers.
    Lowercase, replace non-alphanumerics with '-', collapse dashes, trim.
    """
    value = (value or "").strip().lower()
    out: List[str] = []
    last_dash = False
    for ch in value:
        if ch.isalnum():
            out.append(ch)
            last_dash = False
        else:
            if not last_dash:
                out.append("-")
                last_dash = True
    slug = "".join(out).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug or "domain"


def _build_archive_path(config: Dict[str, Any], end_time: datetime) -> str:
    """
    Build the JSONL archive path SERVER-SIDE and confine it to the archive root.

    Security: never trusts a caller-supplied absolute ``archive_path``, and
    always slugifies the domain component so it cannot contain path separators
    or ``..`` traversal. Returns "" (skip archiving) if the computed path would
    resolve outside the archive root — so a crafted request can never make the
    archive writer create or append JSONL outside data/archive.
    """
    # Container deployments set this to /data/archive so the append-only
    # archive mirror lives on the persistent volume, not the image's writable
    # layer. Internal callers may still provide archive_root in non-Docker
    # environments; public routes strip that client-controlled field.
    archive_root = (
        os.getenv("TWEETMAPPER_ARCHIVE_DIR")
        or config.get("archive_root")
        or "data/archive"
    )
    domain_slug = _slugify(config.get("domain_slug") or config.get("domain_name") or "")
    yyyy = f"{end_time.year:04d}"
    mm = f"{end_time.month:02d}"
    ymd = end_time.strftime("%Y-%m-%d")
    archive_path = os.path.join(archive_root, domain_slug, yyyy, mm, f"{ymd}.jsonl")

    # Backstop: refuse any path that escapes the archive root, even if inputs
    # are odd. realpath() collapses symlinks and '..'.
    try:
        archive_base = os.path.realpath(archive_root)
        resolved = os.path.realpath(archive_path)
    except OSError as e:
        logger.warning(f"Could not resolve archive path; skipping archive write: {e}")
        return ""
    if resolved != archive_base and not resolved.startswith(archive_base + os.sep):
        logger.warning("Computed archive path escapes archive root; skipping archive write.")
        return ""
    return archive_path


def collect(config: Dict[str, Any], on_batch: Optional[callable] = None,
            cancel_check: Optional[callable] = None) -> Dict[str, Any]:
    """
    Execute a single-pass historical (archive) search against twitterapi.io.

    Real-time tweet collection no longer lives here — use the streaming API
    (`POST /api/streaming/<project_key>/start`) which connects to the
    twitterapi.io WebSocket. This function is archive-only.

    Required config keys:
      - max_results: int
      - searches_per_minute: int

    Time window (one of the following):
      - start_time: ISO 8601 Z-time string (required)
      - end_time: ISO 8601 Z-time string (optional; defaults to
        start_time + archive_window_days, capped at "now")
      OR (backward compatibility):
      - hours_back: int (if start_time/end_time not provided)

    Optional:
      - domain_bounds: {west, south, east, north} (required spatial filter)
      - hashtags: List[str] (weather-related hashtags, OR'd together)
      - extra_terms: List[str] (weather-related terms, OR'd with hashtags)
      - location_keywords: List[str] (location terms, AND'd with weather terms)
      - blocked_users: List[str]
      - min_likes: int
      - domain_slug: str
      - archive_root: str (default 'data/archive')
      - archive_path: str (if omitted, will be auto-generated)
      - endpoint_path: str (override, default /twitter/tweet/advanced_search)
      - archive_window_days: int (default 30)
      - verified_only: bool (filter to only verified accounts)
      - media_required: bool (filter to only tweets with media attachments)
      - on_batch: callable(batch_tweets, total_so_far) - callback for incremental saves
    """
    max_results = int(config.get("max_results", 200))
    endpoint_path = config.get("endpoint_path") or "/twitter/tweet/advanced_search"
    archive_window_days = int(config.get("archive_window_days", 30))
    severe_weather_only = bool(config.get("severe_weather_only", False))
    searches_per_minute = int(config.get("searches_per_minute", 30))

    query, query_mode = _compile_query(config)
    logger.info(
        "Archive collection starting: query_mode=%s, severe_weather_only=%s, "
        "rate limit=%s/min, query=%s",
        query_mode,
        severe_weather_only,
        searches_per_minute,
        query,
    )

    # Determine time window
    start_time_str = config.get("start_time")
    end_time_str = config.get("end_time")

    try:
        if start_time_str:
            # New format: explicit start_time/end_time
            # Parse ISO 8601 Z-time string (e.g., "2025-11-21T12:00:00Z")
            start_time_str_parsed = start_time_str.replace('Z', '+00:00') if start_time_str.endswith('Z') else start_time_str
            start_time = datetime.fromisoformat(start_time_str_parsed)
            start_time = _ensure_utc(start_time)

            if end_time_str:
                end_time_str_parsed = end_time_str.replace('Z', '+00:00') if end_time_str.endswith('Z') else end_time_str
                end_time = datetime.fromisoformat(end_time_str_parsed)
                end_time = _ensure_utc(end_time)
            else:
                archive_window_days = max(1, int(config.get("archive_window_days", archive_window_days)))
                default_archive_end = start_time + timedelta(days=archive_window_days)
                end_time = min(default_archive_end, _utcnow())
                logger.info(
                    f"end_time not provided. Using archive window of {archive_window_days} days: "
                    f"{start_time} -> {end_time}"
                )
        else:
            # Backward compatibility: use hours_back
            hours_back = int(config.get("hours_back", 6))
            end_time = _utcnow()
            start_time = end_time - timedelta(hours=hours_back)
    except ValueError as e:
        raise ValueError(f"Invalid time format in config: {e}. Expected ISO 8601 format (e.g., '2025-11-21T12:00:00Z')")

    # Validate time window
    if end_time < start_time:
        raise ValueError(f"end_time ({end_time}) must be >= start_time ({start_time})")

    # Determine archive path. Built server-side and confined to the archive
    # root; a client-supplied absolute archive_path is intentionally ignored
    # (see _build_archive_path) to prevent writing JSONL outside data/archive.
    archive_path = _build_archive_path(config, end_time)

    try:
        client = TwitterApiIOClient()
        from backend_api.services.usage_service import context_from_config
        client.usage_context = context_from_config(config)
    except RuntimeError as e:
        raise RuntimeError(f"Failed to initialize Twitter API client: {e}. Check TWITTERAPIIO_KEY environment variable.")

    # Single-pass historical search.
    try:
        tweets: List[Dict[str, Any]] = client.search_tweets(
            query=query or "",
            time_range=(start_time, end_time),
            max_results=max_results,
            endpoint_path=endpoint_path,
            searches_per_minute=searches_per_minute,
            on_batch=on_batch,
            cancel_check=cancel_check,
        )
    except Exception as e:
        logger.error(f"Twitter API search failed: {e}")
        raise TweetSearchError(f"Failed to search tweets: {e}", getattr(e, "partial_tweets", [])) from e

    # Shared post-filters: blocked users, min likes, verified_only, media_required,
    # optional severe-weather relevance, and mandatory domain bounds for geotagged tweets.
    unique, filter_counts = apply_collection_filters(tweets, config, dedupe=True)

    # Append filtered/unique tweets to archive.
    warnings: List[str] = []
    if archive_path:
        archive_warning = _append_to_archive(archive_path, unique)
        if archive_warning:
            warnings.append(archive_warning)

    result: Dict[str, Any] = {
        "success": True,
        "query_mode": query_mode,
        "query_used": query,
        "counts": filter_counts,
        # Return both raw and filtered tweets for storage layer
        "raw_tweets": tweets,  # All fetched tweets before filtering
        "tweets": unique,      # Filtered and deduped tweets (existing behavior)
        "time_window": {
            "start_time": _iso_utc_z(start_time),
            "end_time": _iso_utc_z(end_time)
        },
    }
    if warnings:
        result["warnings"] = warnings
    return result
