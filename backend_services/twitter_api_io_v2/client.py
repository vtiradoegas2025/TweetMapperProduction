"""
twitterAPI.io v2 Client
Direct HTTP client that authenticates with X-API-Key and provides a minimal
search interface with normalized tweet output.
"""
from __future__ import annotations

import html
import math
import os
import time
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, Union
from urllib.parse import urlparse

import requests

from backend_services.twitter_api_io_v2.text_geolocation import extract_location_from_text


def _unix_ts(dt: Union[datetime, str]) -> Optional[int]:
    """Convert a datetime or ISO-8601 string to whole Unix seconds.

    twitterapi.io's advanced_search ignores start_time/end_time query params;
    date filtering must be expressed inside the query string as
    since_time:<unix> / until_time:<unix>. Returns None when the value is
    missing or unparseable so the caller can simply omit the operator.
    """
    if dt is None:
        return None
    if isinstance(dt, str):
        s = dt.strip()
        if not s:
            return None
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def _normalize_tweet(raw: Dict[str, Any]) -> Dict[str, Any]:
    """
    Normalize a twitterAPI.io tweet result to a common internal structure.
    This function is intentionally defensive to accommodate slight schema differences.
    """
    # Author/user
    user = raw.get("author") or raw.get("user") or {}
    if isinstance(user, dict):
        username = user.get("username") or user.get("userName") or user.get("screen_name")
        user_id = str(user.get("id") or user.get("userId") or user.get("author_id") or "")
        verified = any(
            value is True or value == 1 or (isinstance(value, str) and value.strip().lower() in ('true', '1'))
            for value in (user.get(key) for key in ('verified', 'isVerified', 'is_blue_verified', 'isBlueVerified'))
        )
        # Display name (e.g. "Storm Chaser") — distinct from @handle.
        # twitterapi.io uses "name", standard Twitter v2 also uses "name".
        display_name = (
            user.get("name")
            or user.get("displayName")
            or user.get("display_name")
            or None
        )
        # Profile picture URL — twitterapi.io commonly uses "profilePicture";
        # standard v2 uses "profile_image_url" / "profile_image_url_https".
        profile_image_url = (
            user.get("profilePicture")
            or user.get("profile_image_url_https")
            or user.get("profile_image_url")
            or user.get("profileImageUrl")
            or user.get("avatar")
            or None
        )
    else:
        username = None
        user_id = ""
        verified = False
        display_name = None
        profile_image_url = None

    # Public metrics
    metrics = raw.get("public_metrics") or raw.get("publicMetrics") or {}
    if not isinstance(metrics, dict):
        metrics = {}
    def _counter(*names: str) -> int:
        # twitterapi.io puts counters at the tweet root; v2-compatible
        # payloads put them in public_metrics. Preserve an explicit zero.
        for source in (metrics, raw):
            for name in names:
                value = source.get(name)
                if value is None or isinstance(value, bool):
                    continue
                try:
                    return max(0, int(value))
                except (TypeError, ValueError, OverflowError):
                    continue
        return 0

    like_count = _counter("like_count", "likeCount", "likes", "favorite_count")
    retweet_count = _counter("retweet_count", "retweetCount", "retweets")
    reply_count = _counter("reply_count", "replyCount")
    quote_count = _counter("quote_count", "quoteCount")
    normalized_metrics = {
        "like_count": int(like_count or 0),
        "retweet_count": int(retweet_count or 0),
        "reply_count": int(reply_count or 0),
        "quote_count": int(quote_count or 0),
    }

    def _media_url(value: Any) -> Optional[str]:
        """Return a browser-safe absolute HTTP(S) media URL, if present."""
        if not isinstance(value, str) or not value.strip():
            return None
        candidate = value.strip()
        if candidate.startswith("//"):
            candidate = f"https:{candidate}"
        try:
            if urlparse(candidate).scheme.lower() not in ("http", "https"):
                return None
        except Exception:
            return None
        return candidate

    def _looks_like_mp4(value: str) -> bool:
        try:
            return ".mp4" in urlparse(value).path.lower()
        except Exception:
            return False

    def _extract_best_video_url(media_obj: Dict[str, Any]) -> Optional[str]:
        """Pick the best likely-playable MP4 URL from common payload shapes."""
        # Explicit video fields are authoritative. Generic media_url fields on
        # X video objects are normally poster images, not playable video.
        direct_candidates = [
            media_obj.get("video_url"),
            media_obj.get("videoUrl"),
            media_obj.get("mp4_url"),
            media_obj.get("mp4Url"),
        ]
        for candidate in direct_candidates:
            cleaned = _media_url(candidate)
            if cleaned:
                return cleaned

        video_info = media_obj.get("video_info") or media_obj.get("videoInfo") or {}
        variants = media_obj.get("variants")
        if not isinstance(variants, list) and isinstance(video_info, dict):
            variants = video_info.get("variants")
        if isinstance(variants, list):
            mp4_variants = []
            for v in variants:
                if not isinstance(v, dict):
                    continue
                v_url = _media_url(v.get("url"))
                content_type = (v.get("content_type") or v.get("contentType") or "").lower()
                try:
                    bitrate = int(v.get("bitrate") or 0)
                except (TypeError, ValueError):
                    bitrate = 0
                if v_url and ("mp4" in content_type or _looks_like_mp4(v_url)):
                    mp4_variants.append((bitrate, v_url))
            if mp4_variants:
                mp4_variants.sort(key=lambda x: x[0], reverse=True)
                return mp4_variants[0][1]

        # Some normalized providers put the MP4 in `url`, but never treat a
        # status link or JPEG poster as video.
        generic_url = _media_url(media_obj.get("url"))
        if generic_url and _looks_like_mp4(generic_url):
            return generic_url
        return None

    def _normalize_media_item(media_obj: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Normalize one media item to the frontend TweetMedia shape."""
        if not isinstance(media_obj, dict):
            return None

        media_type = str(
            media_obj.get("type")
            or media_obj.get("media_type")
            or media_obj.get("mediaType")
            or ""
        ).strip().lower()
        if media_type in ("image", "photos"):
            media_type = "photo"
        elif media_type in ("gif", "animatedgif"):
            media_type = "animated_gif"
        elif media_type not in ("photo", "video", "animated_gif"):
            has_video_shape = any(
                media_obj.get(key)
                for key in ("video_url", "videoUrl", "mp4_url", "mp4Url", "variants", "video_info", "videoInfo")
            )
            media_type = "video" if has_video_shape else "photo"

        preview_image_url = _media_url(
            media_obj.get("preview_image_url")
            or media_obj.get("previewImageUrl")
            or media_obj.get("media_url_https")
            or media_obj.get("media_url")
            or media_obj.get("thumbnail_url")
            or media_obj.get("thumbnailUrl")
        )
        if media_type == "animated_gif":
            media_url = _extract_best_video_url(media_obj)
        elif media_type == "video":
            media_url = _extract_best_video_url(media_obj)
        else:
            media_url = _media_url(
                media_obj.get("url")
                or media_obj.get("media_url_https")
                or media_obj.get("media_url")
                or media_obj.get("preview_image_url")
                or media_obj.get("previewImageUrl")
            )

        if not media_url and not preview_image_url:
            return None

        normalized = {
            "type": media_type,
            # A video without an MP4 stays a video with no URL so the popup
            # immediately shows its poster + "Watch on Twitter" fallback.
            "url": media_url if media_type in ("video", "animated_gif") else (media_url or preview_image_url),
            "preview_image_url": preview_image_url,
            "width": media_obj.get("width"),
            "height": media_obj.get("height"),
            "duration_ms": media_obj.get("duration_ms") or media_obj.get("durationMs"),
            "alt_text": media_obj.get("alt_text") or media_obj.get("altText"),
        }
        return normalized

    # Media (best-effort)
    media_items: List[Dict[str, Any]] = []
    media = (
        raw.get("media")
        or raw.get("extended_entities")
        or raw.get("extendedEntities")
        or raw.get("entities")
        or raw.get("attachments")
        or {}
    )
    if isinstance(media, dict):
        if "media" in media and isinstance(media["media"], list):
            # Some payloads nest a list under media.media
            for m in media["media"]:
                normalized = _normalize_media_item(m)
                if normalized:
                    media_items.append(normalized)
        elif isinstance(media.get("media"), dict):
            m = media.get("media") or {}
            normalized = _normalize_media_item(m)
            if normalized:
                media_items.append(normalized)
    elif isinstance(media, list):
        for m in media:
            normalized = _normalize_media_item(m)
            if normalized:
                media_items.append(normalized)

    # Geo (best-effort; prefer coordinates; fallback to place bbox center if present)
    def _finite_point(lon_value: Any, lat_value: Any) -> Optional[Tuple[float, float]]:
        if isinstance(lon_value, bool) or isinstance(lat_value, bool):
            return None
        try:
            lon_value = float(lon_value)
            lat_value = float(lat_value)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(lon_value) or not math.isfinite(lat_value):
            return None
        if not (-180 <= lon_value <= 180 and -90 <= lat_value <= 90):
            return None
        return lon_value, lat_value

    def _bbox_point(value):
        if not isinstance(value, (list, tuple)) or len(value) != 4:
            return None
        southwest = _finite_point(value[0], value[1])
        northeast = _finite_point(value[2], value[3])
        if not southwest or not northeast:
            return None
        west, south = southwest
        east, north = northeast
        if west > east or south > north:
            return None
        return ((west + east) / 2.0, (south + north) / 2.0, [west, south, east, north])

    coordinates = None
    coordinate_source = None
    place_info = None
    geo = raw.get('geo') if isinstance(raw.get('geo'), dict) else {}
    if isinstance(geo, dict):
        # v2-style: {"coordinates": {"type":"Point","coordinates":[lon,lat]}}
        if isinstance(geo.get("coordinates"), dict):
            cc = geo["coordinates"].get("coordinates")
            if isinstance(cc, (list, tuple)) and len(cc) >= 2:
                point = _finite_point(cc[0], cc[1])
                if point:
                    coordinates = {"type": "Point", "coordinates": [point[0], point[1]]}
                    coordinate_source = "exact"
        # Twitter's root-level coordinates object uses GeoJSON lon/lat order.
        root_coordinates = raw.get('coordinates')
        if coordinates is None and isinstance(root_coordinates, dict):
            values = root_coordinates.get('coordinates')
            if isinstance(values, (list, tuple)) and len(values) >= 2:
                point = _finite_point(values[0], values[1])
                if point:
                    coordinates = {'type': 'Point', 'coordinates': [point[0], point[1]]}
                    coordinate_source = 'exact'
        # Some schemas provide place bbox nested under geo
        place = geo.get("place") or {}
        bbox = None
        place_name = None
        if isinstance(place, dict):
            place_geo = place.get('geo') if isinstance(place.get('geo'), dict) else {}
            bbox = place.get("bbox") or place_geo.get("bbox")
            place_name = place.get("name") or place.get("full_name") or place.get("place_name")
        if coordinates is None and isinstance(bbox, (list, tuple)) and len(bbox) == 4:
            point = _bbox_point(bbox)
            if point:
                coordinates = {"type": "Point", "coordinates": [point[0], point[1]]}
                coordinate_source = "bbox_center"
                place_info = {"name": place_name, "bbox": point[2]}

    # twitterapi.io also returns place at tweet root level (not nested under geo)
    if coordinates is None:
        root_place = raw.get("place") or {}
        if isinstance(root_place, dict):
            rp_name = root_place.get("full_name") or root_place.get("name") or root_place.get("place_name")
            # twitterapi.io uses bounding_box_polygon.coordinates (GeoJSON Polygon)
            bbox_poly = root_place.get("bounding_box_polygon") or root_place.get("bounding_box") or {}
            rp_bbox = root_place.get("bbox")
            if isinstance(bbox_poly, dict) and bbox_poly.get("coordinates"):
                ring = bbox_poly["coordinates"]
                # GeoJSON Polygon: coordinates is [[lon,lat], [lon,lat], ...]
                if isinstance(ring, list) and ring and isinstance(ring[0], list):
                    # May be wrapped: [[[lon,lat],...]] or [[lon,lat],...]
                    pts = ring[0] if ring[0] and isinstance(ring[0][0], list) else ring
                    valid_points = [
                        point for point in (
                            _finite_point(p[0], p[1])
                            for p in pts
                            if isinstance(p, (list, tuple)) and len(p) >= 2
                        ) if point
                    ]
                    if len(valid_points) != len(pts):
                        valid_points = []
                    lons = [p[0] for p in valid_points]
                    lats = [p[1] for p in valid_points]
                    if lons and lats:
                        west, east = min(lons), max(lons)
                        south, north = min(lats), max(lats)
                        lon = (west + east) / 2.0
                        lat = (south + north) / 2.0
                        coordinates = {"type": "Point", "coordinates": [lon, lat]}
                        coordinate_source = "bbox_center"
                        place_info = {
                            "name": rp_name,
                            "bbox": [west, south, east, north]
                        }
            elif isinstance(rp_bbox, (list, tuple)) and len(rp_bbox) == 4:
                point = _bbox_point(rp_bbox)
                if point:
                    coordinates = {"type": "Point", "coordinates": [point[0], point[1]]}
                    coordinate_source = "bbox_center"
                    place_info = {"name": rp_name, "bbox": point[2]}

    # Priority 3: extract location from tweet text as last resort
    if coordinates is None:
        raw_text_for_geo = raw.get("text") or raw.get("content") or ""
        if not isinstance(raw_text_for_geo, str):
            raw_text_for_geo = ''
        text_geo = extract_location_from_text(raw_text_for_geo)
        if text_geo:
            coordinates = text_geo["coordinates"]
            coordinate_source = text_geo["coordinate_source"]
            if "place" in text_geo:
                place_info = text_geo["place"]

    created_at = raw.get("created_at") or raw.get("createdAt") or raw.get("date") or None

    # Build geo object with coordinates, place info, and coordinate source
    geo_obj: Dict[str, Any] = {}
    if coordinates:
        geo_obj["coordinates"] = coordinates
    if place_info:
        geo_obj["place"] = place_info
    if coordinate_source:
        geo_obj["coordinate_source"] = coordinate_source

    # Decode HTML entities (twitterapi.io payloads often contain &amp;, &lt;,
    # &gt; for & < > — without unescape they render literally in the popup).
    raw_text = raw.get("text") or raw.get("content") or ""
    if not isinstance(raw_text, str):
        raw_text = ''
    text = html.unescape(raw_text) if raw_text else ""

    return {
        "id": str(raw.get("id") or raw.get("tweetId") or ""),
        "text": text,
        "created_at": created_at,
        "author": {
            "id": user_id,
            "username": username,
            "name": display_name,
            "profile_image_url": profile_image_url,
            "verified": verified,
        },
        "public_metrics": normalized_metrics,
        "geo": geo_obj,
        "media": media_items,
    }


class TweetSearchError(RuntimeError):
    """A failed search with recoverable rows from earlier successful pages."""

    def __init__(self, message: str, partial_tweets=None):
        super().__init__(message)
        self.partial_tweets = list(partial_tweets or [])


@dataclass
class TwitterApiIOClient:
    """
    Minimal client for twitterAPI.io using X-API-Key.
    """
    base_url: str = "https://api.twitterapi.io"
    timeout: int = 20
    max_retries: int = 5
    usage_context: Optional[Dict[str, Any]] = None

    def __post_init__(self):
        api_key = os.getenv("TWITTERAPIIO_KEY")
        if not api_key:
            raise RuntimeError("TWITTERAPIIO_KEY is required")
        self.session = requests.Session()
        self.session.headers.update({
            "X-API-Key": api_key,
            "Accept": "application/json",
        })

    def _request(self, method: str, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        url = f"{self.base_url}{path}"
        params = params or {}
        backoff = 1.0
        last_error = None
        for attempt in range(self.max_retries):
            from backend_api.services import usage_service as usage
            reservation = usage.reserve(self.usage_context) if self.usage_context is not None else None
            received = False

            def account_response(**values):
                if not reservation:
                    return
                try:
                    usage.complete(reservation, **values)
                except Exception as exc:
                    # A provider response must never be fetched again merely
                    # because committing its usage failed. Preserve/quarantine
                    # the reservation even if the ledger remains unavailable.
                    try:
                        usage.complete(reservation,state='uncertain',detail='Provider accounting could not be finalized')
                    except Exception:
                        pass
                    raise usage.ProviderAttemptUncertain(
                        'Provider response accounting is uncertain; automatic replay is disabled'
                    ) from exc

            try:
                resp = self.session.request(method, url, params=params, timeout=self.timeout)
                received = True
                if reservation:
                    account_response(state='response_received' if resp.status_code < 400 else 'provider_error', detail=f'HTTP {resp.status_code}')
                
                # Handle non-retryable errors immediately
                if resp.status_code == 401:
                    raise RuntimeError("Twitter API authentication failed (401 Unauthorized). Check TWITTERAPIIO_KEY.")
                if resp.status_code == 403:
                    raise RuntimeError("Twitter API access forbidden (403). Check API key permissions.")
                if resp.status_code == 404:
                    raise RuntimeError(f"Twitter API endpoint not found (404): {path}")
                
                # Retry on rate limit and server errors
                if resp.status_code == 429 or 500 <= resp.status_code < 600:
                    if attempt < self.max_retries - 1:  # Don't sleep on last attempt
                        time.sleep(backoff)
                        backoff = min(backoff * 2.0, 16.0)
                        continue
                    else:
                        # Last attempt failed - raise with status code info
                        raise RuntimeError(f"Twitter API request failed after {self.max_retries} retries. Status: {resp.status_code}")
                
                # Check status before parsing JSON
                resp.raise_for_status()
                
                # Handle empty responses
                if not resp.content:
                    account_response(rows=0)
                    return {}
                
                # Parse JSON with error handling
                try:
                    data = resp.json()
                    if reservation:
                        account_response(rows=usage.response_rows(data))
                    return data
                except ValueError as e:
                    if reservation:
                        account_response(state='uncertain', detail='Provider response could not be decoded')
                    raise RuntimeError(f"Twitter API returned invalid JSON: {e}. Response: {resp.text[:200]}")
                    
            except requests.exceptions.RequestException as e:
                if reservation and not received:
                    account_response(state='uncertain', detail=type(e).__name__)
                    if self.usage_context.get('policy_id'):
                        raise usage.ProviderAttemptUncertain('Provider response uncertain; automatic replay is disabled') from e
                last_error = e
                if attempt < self.max_retries - 1:
                    time.sleep(backoff)
                    backoff = min(backoff * 2.0, 16.0)
                else:
                    raise RuntimeError(f"Twitter API request failed after {self.max_retries} retries: {e}")
            except (RuntimeError, ValueError):
                # Don't retry on these - they're permanent errors
                raise
            except Exception as e:
                if reservation and not received:
                    account_response(state='uncertain', detail=type(e).__name__)
                    if self.usage_context.get('policy_id'):
                        raise usage.ProviderAttemptUncertain('Provider response uncertain; automatic replay is disabled') from e
                last_error = e
                if attempt < self.max_retries - 1:
                    time.sleep(backoff)
                    backoff = min(backoff * 2.0, 16.0)
                else:
                    raise RuntimeError(f"Twitter API request failed after {self.max_retries} retries: {e}")
        
        # Should not reach here, but handle edge case
        if last_error:
            raise last_error
        raise RuntimeError("Twitter API request failed: unknown error")

    def search_tweets(
        self,
        query: str,
        time_range: Tuple[Union[datetime, str], Union[datetime, str]],
        max_results: int = 100,
        endpoint_path: str = "/twitter/tweet/advanced_search",
        searches_per_minute: Optional[int] = None,
        on_batch: Optional[callable] = None,
        query_type: str = "Latest",
        cancel_check: Optional[callable] = None,
    ) -> List[Dict[str, Any]]:
        """
        Perform a search against twitterAPI.io. Pagination strategy is defensive:
        - Supports either meta.next_token or next_cursor or has_next_page flags.
        - Time window is applied via since_time:/until_time: operators in the
          query string (advanced_search ignores start_time/end_time params).
        - Applies optional simple rate limiting via searches_per_minute.
        
        Args:
            query: Search query string
            time_range: Tuple of (start_time, end_time)
            max_results: Maximum number of tweets to collect
            endpoint_path: API endpoint path
            searches_per_minute: Rate limit (searches per minute)
            on_batch: Optional callback function(batch_tweets, total_so_far) called after each batch
                     Use this for incremental saves. The callback receives:
                     - batch_tweets: List of tweets from this batch
                     - total_so_far: Total number of tweets collected so far
            query_type: advanced_search result ordering, "Latest" (default) or "Top".
        """
        start_time, end_time = time_range
        collected: List[Dict[str, Any]] = []
        seen_ids = set()
        seen_cursors = set()
        next_token = None
        next_cursor = None
        pages_without_progress = 0
        # Scope date operators over the complete expression, including raw OR
        # branches, rather than allowing a branch to escape the selected window.
        base_query = (query or '').strip()
        effective_query = f'({base_query})' if base_query else ''
        since_ts = _unix_ts(start_time)
        until_ts = _unix_ts(end_time)
        if since_ts is not None:
            effective_query = f"{effective_query} since_time:{since_ts}".strip()
        if until_ts is not None:
            effective_query = f"{effective_query} until_time:{until_ts}".strip()

        min_interval = 60.0 / searches_per_minute if searches_per_minute and searches_per_minute > 0 else 0.0
        last_request_ts = 0.0
        try:
            while len(collected) < max_results:
                if cancel_check and cancel_check():
                    break
                remaining = min_interval - (time.time() - last_request_ts)
                while remaining > 0:
                    if cancel_check and cancel_check():
                        return collected
                    step = min(remaining, 0.2)
                    time.sleep(step)
                    remaining -= step

                cursor = (next_token, next_cursor)
                if cursor in seen_cursors:
                    raise RuntimeError('Twitter API pagination repeated a cursor; search stopped to avoid duplicate requests')
                seen_cursors.add(cursor)
                params = {"query": effective_query, "queryType": query_type}
                if next_token:
                    params['next_token'] = next_token
                if next_cursor:
                    params['cursor'] = next_cursor
                data = self._request('GET', endpoint_path, params=params)
                last_request_ts = time.time()
                if not isinstance(data, dict):
                    raise RuntimeError('Twitter API returned an invalid search response')
                if data.get('error') or str(data.get('status', '')).lower() in ('error', 'failed'):
                    detail = data.get('message') or data.get('msg') or data.get('error')
                    raise RuntimeError(f'Twitter API search failed: {detail}')
                items = next((data[k] for k in ('data', 'tweets', 'items') if k in data), [])
                if not isinstance(items, list):
                    raise RuntimeError('Twitter API search result must contain a tweet list')

                batch = []
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    tweet = _normalize_tweet(item)
                    tid = tweet.get('id')
                    if not tid or tid in seen_ids:
                        continue
                    seen_ids.add(tid)
                    collected.append(tweet)
                    batch.append(tweet)
                    if len(collected) >= max_results:
                        break
                if on_batch and batch:
                    try:
                        on_batch(batch, len(collected))
                    except Exception as exc:
                        import logging
                        logging.getLogger(__name__).warning('on_batch callback failed: %s', exc)
                if len(collected) >= max_results:
                    break

                meta = data.get('meta') if isinstance(data.get('meta'), dict) else {}
                has_next = None
                for container in (data, meta):
                    for key in ('has_next_page', 'hasNextPage'):
                        if key in container:
                            value = container[key]
                            if not isinstance(value, bool):
                                raise RuntimeError('Twitter API returned an invalid pagination flag')
                            has_next = value
                            break
                    if has_next is not None:
                        break
                # Some providers return a nonempty terminal cursor. The explicit
                # flag is authoritative and prevents a redundant/billable call.
                if has_next is False:
                    break
                next_token = meta.get('next_token') or meta.get('nextToken')
                next_cursor = data.get('next_cursor') or data.get('nextCursor')
                if any(value is not None and not isinstance(value, str) for value in (next_token, next_cursor)):
                    raise RuntimeError('Twitter API returned an invalid pagination cursor')
                if not next_token and not next_cursor:
                    if has_next:
                        raise RuntimeError('Twitter API advertised more results without a pagination cursor')
                    break
                pages_without_progress = 0 if batch else pages_without_progress + 1
                if pages_without_progress >= 3:
                    raise RuntimeError('Twitter API pagination returned no new tweets for three pages')
        except Exception as exc:
            raise TweetSearchError(str(exc), collected) from exc
        return collected
