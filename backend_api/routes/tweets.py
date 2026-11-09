"""
Tweets API routes
"""
from flask import Blueprint, request, jsonify
from backend_api.services import tweet_service
from backend_api.services.tweet_storage import TweetStorage
from backend_api.services.map_service import filter_tweets_to_domain
from backend_api.services.job_service import JobCapacityError, JobService, JobStatus, JobType
from backend_api.extensions import limiter
from backend_api.utils.domain_bounds import resolve_project_domain, resolve_project_domain_bounds, resolve_project_domain_geometry
from backend_api.utils.error_handler import handle_api_error, user_facing_tweet_error
from backend_api.config import Config
from datetime import datetime, timedelta, timezone
import logging

logger = logging.getLogger(__name__)

bp = Blueprint('tweets', __name__)


def _validate_collection_config(config: dict):
    """Validate collection config contract shared by sync/async routes."""
    if not isinstance(config, dict):
        return "Collection config must be an object", None
    config = {key: value for key, value in config.items() if not str(key).startswith('_')}

    query_mode = str(config.get('query_mode', 'guided') or 'guided').strip().lower()
    if query_mode not in ('guided', 'raw'):
        return "query_mode must be 'guided' or 'raw'", None

    if query_mode == 'raw':
        if not isinstance(config.get('raw_query'), str):
            return 'raw_query must be a string', None
        raw_query = str(config.get('raw_query') or '').strip()
        if not raw_query:
            return "raw_query is required when query_mode is 'raw'", None

    # Realtime collection is served here as a near-real-time polling job. The
    # frontend uses this as the AUTOMATIC fallback when the twitterapi.io
    # WebSocket can't connect — it retries with mode='realtime', which we route
    # to TweetService.collect_tweets_polling. This is invisible to the user.
    mode = str(config.get('mode', 'archive') or 'archive').strip().lower()
    if mode not in ('archive', 'realtime'):
        return "mode must be 'archive' or 'realtime'", None

    project_key = str(config.get('project_key') or '').strip()
    if not project_key:
        return "project_key is required in config", None

    canonical_bounds, domain_geometry = resolve_project_domain(project_key, require_executed=True)
    if not canonical_bounds:
        return "A valid executed domain with geospatial features is required for tweet collection", None

    normalized = dict(config)
    # The archive location is SERVER-derived, never client-controlled. Drop any
    # client-supplied values so a crafted collect request can't make the archive
    # writer create/append JSONL outside data/archive via path traversal
    # (archive_path / archive_root / domain_slug). collect() rebuilds and
    # confines the path itself. No legitimate caller sets these.
    for _archive_key in ('archive_path', 'archive_root', 'domain_slug', 'domain_geometry'):
        normalized.pop(_archive_key, None)
    normalized['project_key'] = project_key
    normalized['query_mode'] = query_mode
    normalized['mode'] = mode
    normalized['domain_bounds'] = canonical_bounds
    from backend_api.services.identity_service import current_actor
    actor = current_actor()
    normalized['_actor_id'] = actor['id']
    normalized['_actor_name'] = actor['name']

    # Resolve the actual domain polygon for precise point-in-polygon
    # filtering.  The bounding box above is kept as a fast pre-filter;
    # the geometry provides the authoritative containment test so tweets
    # at cities within the bbox but outside the polygon are rejected.
    if domain_geometry is not None:
        normalized['domain_geometry'] = domain_geometry

    # Guided preset mode always requires media (photos/videos) — text-only
    # tweets have no value for damage/tornado mapping.
    if config.get('guided_presets'):
        normalized['media_required'] = True

    # Tag the collection's source so the manifest entry's `source` field is
    # populated whether the route saves directly (sync path) or delegates to
    # TweetService (async path). Streaming gets its own tag in routes/streaming.py.
    if mode == 'realtime':
        normalized['collection_source'] = 'polling_realtime'
        # Inject near-real-time polling tunables (client may override per call).
        normalized.setdefault('poll_interval_seconds', getattr(Config, 'REALTIME_POLL_INTERVAL_SECONDS', 45))
        normalized.setdefault('poll_window_seconds', getattr(Config, 'REALTIME_POLL_WINDOW_SECONDS', 180))
        normalized.setdefault('poll_max_lifetime_seconds', getattr(Config, 'REALTIME_POLL_MAX_LIFETIME_SECONDS', 1800))
        normalized.setdefault('max_results_per_poll', getattr(Config, 'REALTIME_POLL_MAX_RESULTS_PER_POLL', 100))
    else:
        normalized['collection_source'] = 'archive'

    # Server-side safety caps. Clamp every knob that drives quota / thread /
    # memory cost regardless of what the client sent, and drop endpoint_path so
    # a crafted collect request can't redirect the outbound twitterapi.io call
    # to an arbitrary path. Ceilings live in Config.MAX_* (env-tunable). This is
    # the single choke point for both the sync and async collection routes.
    normalized.pop('endpoint_path', None)

    def _clamp(key: str, low: int, high: int):
        if key not in normalized:
            return
        try:
            if isinstance(normalized[key], bool):
                raise ValueError()
            value = int(normalized[key])
            if isinstance(normalized[key], float) and normalized[key] != value:
                raise ValueError()
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f'{key} must be an integer')
        normalized[key] = max(low, min(value, high))

    normalized.setdefault('max_results', 200)
    normalized.setdefault('searches_per_minute', 30)
    normalized.setdefault('archive_window_days', 30)
    try:
        for key, low, high in (
            ('max_results', 1, Config.MAX_TWEET_RESULTS),
            ('max_results_per_poll', 1, Config.MAX_TWEET_RESULTS),
            ('searches_per_minute', 1, Config.MAX_SEARCHES_PER_MINUTE),
            ('archive_window_days', 1, Config.MAX_ARCHIVE_WINDOW_DAYS),
            ('hours_back', 1, Config.MAX_HOURS_BACK),
            ('poll_interval_seconds', 10, 3600),
            ('poll_window_seconds', 30, 3600),
            ('poll_max_lifetime_seconds', 60, 86400),
            ('min_likes', 0, 2 ** 63 - 1),
        ):
            _clamp(key, low, high)
    except ValueError as exc:
        return str(exc), None

    for key in ('verified_only', 'media_required', 'severe_weather_only'):
        if key in normalized and not isinstance(normalized[key], bool):
            return f'{key} must be a boolean', None

    dates = {}
    for key in ('start_time', 'end_time'):
        value = normalized.get(key)
        if value in (None, ''):
            normalized.pop(key, None)
            continue
        if not isinstance(value, str):
            return f'{key} must be an ISO 8601 timestamp', None
        try:
            dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
            dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
        except ValueError:
            return f'{key} must be an ISO 8601 timestamp', None
        dates[key] = dt
        normalized[key] = dt.isoformat().replace('+00:00', 'Z')
    now = datetime.now(timezone.utc)
    if mode == 'realtime' and dates.get('start_time', now) > now:
        return 'Realtime start_time cannot be in the future', None
    if mode == 'archive':
        if 'end_time' in dates and 'start_time' not in dates:
            return 'start_time is required when end_time is provided', None
        if any(dt > now for dt in dates.values()):
            return 'Archive timestamps cannot be in the future', None
        if 'start_time' in dates and 'end_time' in dates:
            span = dates['end_time'] - dates['start_time']
            if span <= timedelta(0):
                return 'end_time must be after start_time', None
            if span > timedelta(days=Config.MAX_ARCHIVE_WINDOW_DAYS):
                return f'Archive window cannot exceed {Config.MAX_ARCHIVE_WINDOW_DAYS} days', None
    elif 'end_time' in dates and dates['end_time'] <= now:
        return 'Realtime end_time must be in the future', None

    if query_mode == 'raw':
        if len(normalized['raw_query']) > Config.MAX_RAW_QUERY_CHARS:
            return f'raw_query cannot exceed {Config.MAX_RAW_QUERY_CHARS} characters', None

    # Bound the count and length of query terms across every term list so a
    # pathological query can't blow up the compiled search string / URL.
    for _term_key in ('hashtags', 'extra_terms', 'location_keywords', 'severe_terms', 'blocked_users', 'guided_presets'):
        terms = normalized.get(_term_key)
        if terms is not None and (not isinstance(terms, list) or any(not isinstance(term, str) for term in terms)):
            return f'{_term_key} must be an array of strings', None
        if isinstance(terms, list):
            if len(terms) > Config.MAX_QUERY_TERMS:
                return f'{_term_key} cannot exceed {Config.MAX_QUERY_TERMS} terms', None
            if any(len(term) > Config.MAX_QUERY_TERM_CHARS for term in terms):
                return f'{_term_key} terms cannot exceed {Config.MAX_QUERY_TERM_CHARS} characters', None

    return None, normalized


def _background_collect(project_key: str, job_id: str, config: dict):
    """
    Background worker function for tweet collection.
    This runs in a separate thread and updates job status.
    Uses incremental saves to prevent data loss.
    """
    try:
        # Update progress: starting
        JobService.update_job_status(
            project_key, job_id, JobStatus.RUNNING,
            progress={'current': 0, 'total': config.get('max_results', 0), 'message': 'Starting collection with incremental saves...'}
        )
        
        # Check for cancellation before starting
        if JobService.is_cancelled(job_id, project_key=project_key):
            return {'cancelled': True}
        
        # Ensure project_key is in config for incremental saves
        config['project_key'] = project_key

        mode = str(config.get('mode', 'archive') or 'archive').strip().lower()
        if mode == 'realtime':
            # Near-real-time polling: the worker loops until the job is cancelled
            # (the user's "stop") or the max lifetime elapses, finalizing its own
            # collection. Cancellation is the expected stop path here, so we do
            # NOT early-return on it — that would discard the finalized result.
            result = tweet_service.TweetService.collect_tweets_polling(config, job_id=job_id)
        else:
            # Archive (single-pass) collection with incremental saves.
            result = tweet_service.TweetService.collect_tweets(config, job_id=job_id)

        
        # The tweet service now handles saving (including partial saves)
        # Just return the result which includes collection_id if saved
        
        raw_tweets = result.get('raw_tweets', [])
        filtered_tweets = result.get('tweets', [])
        collection_id = result.get('collection_id')
        
        # Preserve detailed counters from collector while ensuring raw/filtered totals.
        result['counts'] = dict(result.get('counts') or {})
        result['counts'].setdefault('raw', len(raw_tweets))
        result['counts'].setdefault('filtered', len(filtered_tweets))
        if collection_id:
            metadata = TweetStorage.get_collection_metadata(project_key, collection_id)
            if metadata:
                result['counts'].update(metadata.get('counts') or {})

        # Keep persisted job results lightweight: job files are read frequently
        # by polling/status APIs and should not store large raw payloads.
        result.pop('raw_tweets', None)
        if collection_id:
            # Frontend can load full tweets by collection_id.
            result['tweets'] = []
        elif len(filtered_tweets) > 500:
            result['tweets'] = filtered_tweets[:500]
            result['tweets_truncated_for_job'] = True
        
        logger.info(f"Background collection complete: {len(filtered_tweets)} tweets, collection_id={collection_id}")

        if JobService.is_cancelled(job_id, project_key=project_key):
            JobService.update_job_status(project_key, job_id, JobStatus.CANCELLED, result=result,
                                         progress={'message': 'Collection stopped; partial results finalized'})
        
        return result
        
    except Exception as e:
        logger.error(f"Background collection failed: {e}")
        user_error = user_facing_tweet_error(str(e))
        return {
            'success': False,
            'error': user_error,
            'tweets': [],
            'raw_tweets': [],
            'counts': {'raw': 0, 'filtered': 0}
        }


@bp.route('/collect', methods=['POST'])
@limiter.limit("10 per minute")  # Protect Twitter API quota
def collect_tweets():
    """
    Collect tweets and save to project storage.

    Request body:
        config: dict with collection parameters including:
            - project_key: str (required)
            - query_mode: 'guided' | 'raw' (default: guided)
            - raw_query: str (required when query_mode='raw')
            - hashtags / extra_terms / location_keywords (guided mode inputs)
            - domain_bounds: accepted for backward compatibility, but ignored
              in favor of canonical bounds derived from the stored executed domain
            - standard filter and paging options (min_likes, max_results, etc.)

    Returns:
        - success: bool
        - collection_id: str (if saved to project)
        - tweets: list (filtered tweets)
        - counts: dict (raw and filtered counts)
    """
    try:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({
                'success': False,
                'error': 'Invalid JSON payload'
            }), 400

        config = data.get('config', {})
        
        if not config:
            return jsonify({
                'success': False,
                'error': 'Collection config is required'
            }), 400

        config_error, normalized_config = _validate_collection_config(config)
        if config_error:
            return jsonify({
                'success': False,
                'error': config_error
            }), 400
        config = normalized_config

        # Runtime domain geometry is useful to the collector but cannot be
        # serialized into JSON responses or collection metadata.
        storage_config = {
            key: value for key, value in config.items()
            if key != 'domain_geometry' and not callable(value)
        }

        # Realtime is served only via the async polling job — a synchronous
        # request can't hold a long-lived near-real-time session. Point the
        # caller at the async route instead of silently running a one-shot
        # archive collection.
        if str(config.get('mode', '') or '').strip().lower() == 'realtime':
            return jsonify({
                'success': False,
                'error': 'Realtime collection must use POST /api/tweets/collect/async, not the synchronous /collect route.'
            }), 400

        from backend_api.utils.execution_pause import execution_paused
        if execution_paused():
            return jsonify(success=False,error='Provider execution is paused for storage reconciliation'),503
        project_key = config['project_key']
        job, active_job = JobService.create_job_if_none_active(project_key, JobType.TWEET_COLLECTION, config)
        if active_job:
            return jsonify({'success': False, 'error': 'A collection is already running for this project',
                            'active_job_id': active_job['job_id']}), 409
        job_id = job['job_id']
        with JobService.inline_job(project_key, job_id):
            # Collect tweets using the tweet service (with timeout protection)
            result = tweet_service.TweetService.collect_tweets(config, job_id=job_id)
            service_collection_id = result.get('collection_id')

            # Get project_key for storage
            project_key = config.get('project_key')

            # Handle failed collection
            if not result.get('success'):
                JobService.update_job_status(project_key, job_id, JobStatus.FAILED,
                                             error=result.get('error', 'Collection failed'))
                error_response = {
                    'success': False,
                    'error': result.get('error', 'Collection failed'),
                    'partial': result.get('partial', False),
                    'tweets': result.get('tweets', []),
                    'counts': result.get('counts', {'raw': 0, 'filtered': 0})
                }

                # If service already persisted partial data, do not save again.
                if service_collection_id:
                    error_response['collection_id'] = service_collection_id
                    error_response['partial_saved'] = True

                # Even on failure, save partial results if we have them
                if (not service_collection_id) and result.get('partial') and len(result.get('tweets', [])) > 0:
                    try:
                        collection_id = TweetStorage.save_collection(
                            project_key=project_key,
                            raw_tweets=result.get('raw_tweets', []),
                            filtered_tweets=result.get('tweets', []),
                            config=storage_config
                        )
                        error_response['collection_id'] = collection_id
                        error_response['partial_saved'] = True
                        logger.info(f"Saved partial collection {collection_id} with {len(result.get('tweets', []))} tweets")
                    except Exception as e:
                        logger.warning(f"Failed to save partial collection: {e}")

                return jsonify(error_response), 500 if not result.get('partial') else 206  # 206 = Partial Content

            response = {
                'success': True,
                'tweets': result.get('tweets', []),
                'summary': result.get('summary', {}),
                'config': storage_config,
                'counts': result.get(
                    'counts',
                    {
                        'raw': len(result.get('raw_tweets', result.get('tweets', []))),
                        'filtered': len(result.get('tweets', []))
                    }
                ),
                'partial': result.get('partial', False)
            }

            try:
                if service_collection_id:
                    # TweetService already persisted the collection; avoid duplicate saves.
                    response['collection_id'] = service_collection_id
                else:
                    raw_tweets = result.get('raw_tweets', result.get('tweets', []))
                    filtered_tweets = result.get('tweets', [])

                    collection_id = TweetStorage.save_collection(
                        project_key=project_key,
                        raw_tweets=raw_tweets,
                        filtered_tweets=filtered_tweets,
                        config=storage_config
                    )

                    response['collection_id'] = collection_id
                    response['counts'] = {
                        'raw': len(raw_tweets),
                        'filtered': len(filtered_tweets)
                    }

                    logger.info(f"Saved collection {collection_id} with {len(raw_tweets)} raw, "
                               f"{len(filtered_tweets)} filtered tweets")

            except Exception as e:
                logger.warning(f"Failed to save collection to storage: {e}")
                response['storage_warning'] = 'Failed to persist collection to project storage'

            return jsonify(response)

    except JobCapacityError as e:
        return jsonify({"success": False, "error": str(e)}), 503
    except Exception as e:
        response, status = handle_api_error(e, "collect tweets")
        return jsonify(response), status


@bp.route('/collect/async', methods=['POST'])
@limiter.limit("10 per minute")  # Protect Twitter API quota
def collect_tweets_async():
    """
    Start tweet collection as a background job.
    Returns immediately with job_id for polling.

    Request body:
        config: dict with collection parameters including:
            - project_key: str (required)
            - query_mode: 'guided' | 'raw' (default: guided)
            - raw_query: str (required when query_mode='raw')
            - hashtags / extra_terms / location_keywords (guided mode inputs)
            - domain_bounds: accepted for backward compatibility, but ignored
              in favor of canonical bounds derived from the stored executed domain
            - standard filter and paging options (min_likes, max_results, etc.)

    Returns:
        - success: bool
        - job_id: str (for status polling)
        - message: str
    """
    try:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({
                'success': False,
                'error': 'Invalid JSON payload'
            }), 400

        config = data.get('config', {})
        
        if not config:
            return jsonify({
                'success': False,
                'error': 'Collection config is required'
            }), 400

        config_error, normalized_config = _validate_collection_config(config)
        if config_error:
            return jsonify({
                'success': False,
                'error': config_error
            }), 400
        config = normalized_config

        # Guaranteed by _validate_collection_config.
        project_key = config['project_key']

        # Atomically guard "one collection per project": the active-job check
        # and the job creation happen under a single lock, so two concurrent
        # requests (double-click, two tabs) can't both pass the check and start
        # duplicate collections.
        job, active_job = JobService.create_job_if_none_active(
            project_key, JobType.TWEET_COLLECTION, config
        )
        if active_job:
            return jsonify({
                'success': False,
                'error': 'A collection is already running for this project',
                'active_job_id': active_job['job_id']
            }), 409  # Conflict

        job_id = job['job_id']

        # Start background collection
        JobService.run_in_background(
            project_key=project_key,
            job_id=job_id,
            target=_background_collect,
            args=(project_key, job_id, config)
        )

        return jsonify({
            'success': True,
            'job_id': job_id,
            'message': 'Tweet collection started. Poll /jobs/{project_key}/{job_id} for status.'
        })

    except JobCapacityError as e:
        return jsonify({'success': False, 'error': str(e)}), 503
    except Exception as e:
        response, status = handle_api_error(e, "start async tweet collection")
        return jsonify(response), status


@bp.route('/<project_key>', methods=['GET'])
@limiter.limit("60 per minute")  # Normal read operations
def get_tweets(project_key: str):
    """
    Get tweets from active or specified collection.
    
    Query params:
        - collection_id: str (optional, defaults to active collection)
        - type: 'raw' or 'filtered' (default: 'filtered')
        - page: int (default: 1)
        - per_page: int (default: 100, max: 500)
        - all: 'true' to load all tweets without pagination (use with caution)
    
    Returns:
        - success: bool
        - tweets: list
        - collection_id: str
        - tweet_type: str
        - pagination: dict (if paginated)
    """
    try:
        collection_id = request.args.get('collection_id')
        tweet_type = request.args.get('type', 'filtered')

        try:
            page = max(int(request.args.get('page', 1)), 1)
        except (TypeError, ValueError):
            return jsonify({'success': False, 'error': 'page must be a positive integer'}), 400

        try:
            per_page = max(1, min(int(request.args.get('per_page', 100)), 500))  # 1..500
        except (TypeError, ValueError):
            return jsonify({'success': False, 'error': 'per_page must be an integer between 1 and 500'}), 400

        load_all = request.args.get('all', 'false').lower() == 'true'
        
        # Validate tweet_type
        if tweet_type not in ('raw', 'filtered'):
            tweet_type = 'filtered'
        
        # Get collection_id if not specified
        if not collection_id:
            collection_id = TweetStorage.get_active_collection(project_key)
        
        if not collection_id:
            return jsonify({
                'success': True,
                'tweets': [],
                'collection_id': None,
                'tweet_type': tweet_type,
                'message': 'No collections found for this project'
            })
        
        # Filtered collections are immutable historical artifacts, but the
        # project's executed domain may have changed since they were created.
        # Re-clip display reads against the current authoritative domain. Raw
        # reads remain untouched so the original evidence is always available.
        if load_all:
            tweets = TweetStorage.get_collection_tweets(project_key, collection_id, tweet_type)
            if tweet_type == 'filtered':
                tweets = filter_tweets_to_domain(tweets, project_key)
            return jsonify({
                'success': True,
                'tweets': tweets,
                'collection_id': collection_id,
                'tweet_type': tweet_type,
                'count': len(tweets)
            })
        else:
            if tweet_type == 'filtered':
                # Apply domain clipping before slicing so pagination totals and
                # page boundaries describe only tweets the UI can display.
                tweets = filter_tweets_to_domain(
                    TweetStorage.get_collection_tweets(project_key, collection_id, tweet_type),
                    project_key,
                )
                total = len(tweets)
                total_pages = (total + per_page - 1) // per_page if total else 0
                start = (page - 1) * per_page
                result = {
                    'tweets': tweets[start:start + per_page],
                    'pagination': {
                        'page': page,
                        'per_page': per_page,
                        'total': total,
                        'total_pages': total_pages,
                        'has_next': page < total_pages,
                        'has_prev': page > 1,
                    },
                }
            else:
                result = TweetStorage.get_collection_tweets_paginated(
                    project_key, collection_id, tweet_type, page, per_page
                )
            return jsonify({
                'success': True,
                'tweets': result['tweets'],
                'collection_id': collection_id,
                'tweet_type': tweet_type,
                'pagination': result['pagination']
            })
        
    except Exception as e:
        response, status = handle_api_error(e, "get tweets")
        return jsonify(response), status


@bp.route('/<project_key>/collections', methods=['GET'])
def list_collections(project_key: str):
    """
    List all collections for a project.
    
    Returns:
        - success: bool
        - collections: list of collection metadata
        - active_collection_id: str
    """
    try:
        collections = TweetStorage.list_collections(project_key)
        active_id = TweetStorage.get_active_collection(project_key)
        
        return jsonify({
            'success': True,
            'collections': collections,
            'active_collection_id': active_id,
            'count': len(collections)
        })
        
    except Exception as e:
        response, status = handle_api_error(e, "list collections")
        return jsonify(response), status


@bp.route('/<project_key>/collections/<collection_id>', methods=['GET'])
def get_collection(project_key: str, collection_id: str):
    """
    Get detailed metadata for a specific collection.
    
    Returns:
        - success: bool
        - collection: dict with full metadata including config
    """
    try:
        metadata = TweetStorage.get_collection_metadata(project_key, collection_id)
        
        if not metadata:
            return jsonify({
                'success': False,
                'error': f'Collection {collection_id} not found'
            }), 404
        
        return jsonify({
            'success': True,
            'collection': metadata
        })
        
    except Exception as e:
        response, status = handle_api_error(e, "get collection")
        return jsonify(response), status


@bp.route('/<project_key>/collections/<collection_id>/activate', methods=['POST'])
def activate_collection(project_key: str, collection_id: str):
    """
    Set which collection is active for display.
    
    Returns:
        - success: bool
    """
    try:
        from backend_api.services.control_store import require_project_write
        with require_project_write(project_key, resource='active_collection', payload={'collection_id': collection_id}):
            success = TweetStorage.set_active_collection(project_key, collection_id)
        
        if not success:
            return jsonify({
                'success': False,
                'error': f'Collection {collection_id} not found'
            }), 404
        
        return jsonify({
            'success': True,
            'active_collection_id': collection_id,
            'message': f'Collection {collection_id} is now active'
        })
        
    except Exception as e:
        response, status = handle_api_error(e, "activate collection")
        return jsonify(response), status
