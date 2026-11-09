"""
Tweet Service
Wraps archive tweet collection logic from domain_collector_v2.py.

Includes:
- 5-minute timeout protection for long-running collections
- Incremental saves to prevent data loss on crashes
- Graceful degradation for partial failures
- Error recovery with partial results
- Thread-safe operation for background jobs

Real-time tweet collection is NOT handled here — it lives in
`backend_api/routes/streaming.py` and connects to twitterapi.io's
WebSocket via `backend_services/twitter_api_io_v2/streaming_client.py`.
"""
import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional

from backend_api.services.tweet_storage import TweetStorage, MAX_TWEETS_PER_COLLECTION
from backend_api.utils.error_handler import user_facing_tweet_error
from backend_api.config import Config
from backend_api.utils.tweet_time_window import parse_tweet_time, tweet_in_time_window

# Import from backend_services
_collect_import_error = None
try:
    from backend_services.twitter_api_io_v2.domain_collector_v2 import collect
except ImportError as e:
    _collect_import_error = e
    logger = logging.getLogger(__name__)
    logger.error(f"CRITICAL: Could not import domain_collector_v2: {e}")

    def collect(config: Dict[str, Any], on_batch=None) -> Dict[str, Any]:
        raise RuntimeError(
            f"Tweet collection is unavailable: failed to import domain_collector_v2 ({_collect_import_error}). "
            f"Check that all backend dependencies are installed."
        )

logger = logging.getLogger(__name__)

# Hard cap on a single archive collection so a runaway request can't tie up
# a worker thread forever. Recovery still returns whatever was incrementally
# saved before the cutoff.
COLLECTION_TIMEOUT_SECONDS = 300


def _make_cancel_check(job_id: Optional[str], project_key: Optional[str]):
    """Build a predicate that search/collect can poll between pages so a
    cancelled job stops promptly instead of running to completion or timeout."""
    if not job_id or not project_key:
        return None

    def _check() -> bool:
        try:
            from backend_api.services.job_service import JobService
            return JobService.is_cancelled(job_id, project_key=project_key)
        except Exception:
            return False

    return _check


class TweetService:
    """Service for collecting tweets with timeout, incremental saves, and error handling."""

    @staticmethod
    def collect_tweets(
        config: Dict[str, Any],
        job_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Collect tweets via the archive (single-pass historical) path.

        Realtime collection is no longer routed through this service — see
        `backend_api/routes/streaming.py` for the WebSocket-backed realtime
        path. This function only handles archive (historical) collection.

        Features:
        - 5 minute timeout to prevent indefinite hangs
        - Incremental saves every batch (~100 tweets) to prevent data loss
        - Thread-safe: works in both main thread and background threads
        - Graceful degradation: returns partial results on failure
        - Detailed error messages for debugging

        Args:
            config: Collection configuration dict
            job_id: Optional job ID for incremental save tracking

        Returns:
            dict with:
            - success: bool
            - tweets: list (filtered tweets)
            - raw_tweets: list (all fetched tweets before filtering)
            - counts: dict with raw/filtered counts
            - summary: dict
            - config: dict
            - partial: bool (True if collection was interrupted)
            - error: str (if partial or failed)
            - collection_id: str (if saved successfully)
        """
        project_key = config.get('project_key')

        # Generate job_id if not provided
        if not job_id:
            job_id = f"collect_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"

        # Create a clean config copy for storage (no functions, no Shapely objects)
        _NON_SERIALIZABLE_KEYS = {'domain_geometry'}
        storage_config = {
            k: v for k, v in config.items()
            if not callable(v) and k not in _NON_SERIALIZABLE_KEYS
        }

        # Tag the storage config so the manifest entry can distinguish
        # archive runs from streaming sessions. Mirrors what
        # routes/streaming.py does for `collection_source: "streaming"`.
        # Both fields are read by TweetStorage._build_collection_entry.
        storage_config.setdefault('collection_source', 'archive')
        storage_config.setdefault('mode', 'archive')

        # Start incremental collection if we have a project
        incremental_enabled = bool(project_key)
        if incremental_enabled:
            try:
                TweetStorage.start_incremental_collection(project_key, job_id, storage_config)
                logger.info(f"Started incremental collection for job {job_id}")
            except Exception as e:
                logger.warning(f"Failed to start incremental collection: {e}")
                return {'success': False, 'error': f'Cannot initialize collection storage: {e}',
                        'tweets': [], 'raw_tweets': [], 'counts': {'raw': 0, 'filtered': 0}}
        
        # Cooperative cancellation for the worker. future.cancel() cannot stop a
        # future that is already running (it's blocked in HTTP I/O), so on
        # timeout we set this event instead: the worker observes it via
        # cancel_check at the next page boundary and stops paginating (no more
        # API calls => no quota burn), and on_batch_save observes it and stops
        # writing (so a late append can't resurrect the in_progress dir that
        # finalize removes).
        worker_cancelled = threading.Event()

        # Create on_batch callback for incremental saves AND job progress updates
        def on_batch_save(batch_tweets: List[Dict[str, Any]], total_so_far: int):
            """Save each batch of tweets incrementally and update job progress."""
            if worker_cancelled.is_set():
                return
            if incremental_enabled and project_key:
                try:
                    saved = TweetStorage.append_tweets_incremental(project_key, job_id, batch_tweets)
                    logger.debug(f"Incremental save: {len(batch_tweets)} tweets, {saved} total")
                except Exception as e:
                    logger.warning(f"Incremental save failed: {e}")
            
            # Update job progress
            if job_id and project_key:
                try:
                    from backend_api.services.job_service import JobService, JobStatus
                    JobService.update_job_status(
                        project_key, job_id, JobStatus.RUNNING,
                        progress={
                            'current': total_so_far,
                            'total': config.get('max_results', 0),
                            'message': f'Collected {total_so_far} tweets...'
                        }
                    )
                except Exception as e:
                    logger.debug(f"Job progress update failed: {e}")
        
        collection_id = None
        _base_cancel_check = _make_cancel_check(job_id, project_key)

        def cancel_check() -> bool:
            # Stop promptly on either a timeout (worker_cancelled) or an explicit
            # user cancellation (the job's persisted/in-memory cancel flag).
            if worker_cancelled.is_set():
                return True
            return bool(_base_cancel_check and _base_cancel_check())

        try:
            # Archive collection: run in a worker so we can enforce a hard timeout.
            # Avoid context-manager shutdown semantics, which wait for worker completion
            # and can block the request far beyond the configured timeout.
            executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="archive_collect")
            timed_out = False
            try:
                future = executor.submit(collect, config, on_batch_save if incremental_enabled else None, cancel_check)

                try:
                    result = future.result(timeout=COLLECTION_TIMEOUT_SECONDS)
                except FuturesTimeoutError:
                    timed_out = True
                    logger.error(f"Tweet collection timed out after {COLLECTION_TIMEOUT_SECONDS} seconds")

                    # Stop waiting immediately. Signal the worker to stop at the
                    # next page boundary so it stops making API calls (no quota
                    # burn) and stops writing to in_progress. future.cancel()
                    # can't stop an already-running future, so worker_cancelled
                    # is what actually halts it; we still return the partial
                    # recovery response now without waiting for it to unwind.
                    worker_cancelled.set()
                    future.cancel()
                    executor.shutdown(wait=False, cancel_futures=True)

                    # Try to recover any saved tweets. These were saved
                    # incrementally BEFORE filtering (on_batch_save persists raw
                    # pages), so they MUST be run through apply_collection_filters
                    # before being finalized as the filtered set — otherwise
                    # out-of-domain tweets would be written to filtered.jsonl and
                    # plotted on the map. Use `config` (carries domain_bounds and
                    # the live domain_geometry), not storage_config (which strips
                    # geometry for serialization).
                    recovered_tweets = []
                    filtered_recovered = []
                    recovery_counts = None
                    if incremental_enabled and project_key:
                        try:
                            from backend_services.twitter_api_io_v2.domain_collector_v2 import apply_collection_filters
                            recovered_tweets = TweetStorage.get_in_progress_tweets(project_key, job_id)
                            if recovered_tweets:
                                filtered_recovered, recovery_counts = apply_collection_filters(
                                    recovered_tweets, config, dedupe=True
                                )
                                logger.info(
                                    f"Recovered {len(recovered_tweets)} raw tweets after timeout "
                                    f"({len(filtered_recovered)} passed domain/relevance filters)"
                                )
                                collection_id = TweetStorage.finalize_incremental_collection(
                                    project_key, job_id, filtered_recovered, storage_config,
                                    filter_counts=recovery_counts,
                                )
                            else:
                                # Nothing was saved before the timeout fired — drop
                                # the empty in-progress dir so it doesn't leak.
                                TweetStorage.cleanup_in_progress(project_key, job_id)
                        except Exception as e:
                            logger.warning(f"Failed to recover tweets after timeout: {e}")

                    return {
                        'success': len(filtered_recovered) > 0,
                        'tweets': filtered_recovered,
                        'raw_tweets': recovered_tweets,
                        'counts': recovery_counts or {'raw': len(recovered_tweets), 'filtered': len(filtered_recovered)},
                        'summary': {},
                        'time_window': {},
                        'config': storage_config,
                        'partial': True,
                        'collection_id': collection_id,
                        'error': f'Collection timed out after {COLLECTION_TIMEOUT_SECONDS // 60} minutes. '
                                 f'Recovered {len(filtered_recovered)} tweets. '
                                 f'Try reducing the time window or narrowing search terms.'
                    }
            finally:
                if not timed_out:
                    executor.shutdown(wait=True, cancel_futures=False)
            
            # Process successful result
            raw_tweets = result.get('raw_tweets', result.get('tweets', []))
            filtered_tweets = result.get('tweets', [])
            
            # If we had incremental saves, recover all saved tweets
            if incremental_enabled and project_key:
                try:
                    saved_tweets = TweetStorage.get_in_progress_tweets(project_key, job_id)
                    saved_ids = {tweet.get('id') for tweet in saved_tweets if tweet.get('id')}
                    missing = [tweet for tweet in raw_tweets if not tweet.get('id') or tweet.get('id') not in saved_ids]
                    if missing:
                        TweetStorage.append_tweets_incremental(project_key, job_id, missing)
                        saved_tweets += missing
                    if saved_tweets:
                        # Use saved tweets as they're more complete, deduplicate by tweet ID
                        seen_ids = set()
                        deduped = []
                        for tweet in saved_tweets:
                            tid = tweet.get('id')
                            if tid and tid not in seen_ids:
                                seen_ids.add(tid)
                                deduped.append(tweet)
                            elif not tid:
                                deduped.append(tweet)
                        raw_tweets = deduped
                        logger.info(f"Recovered {len(saved_tweets)} tweets from incremental save ({len(deduped)} after dedup)")
                except Exception as e:
                    logger.warning(f"Failed to recover incremental tweets: {e}")
            
            # Finalize the collection. Forward the rich filter counters from
            # apply_collection_filters so metadata.json records *why* tweets
            # were dropped (dropped_likes, dropped_unverified, etc.) — without
            # this the user sees a bare "200 raw / 0 filtered" with no
            # indication of which knob to loosen.
            filter_counts_for_save = result.get('counts') if isinstance(result, dict) else None
            storage_error = None
            if incremental_enabled and project_key:
                try:
                    collection_id = TweetStorage.finalize_incremental_collection(
                        project_key, job_id, filtered_tweets, storage_config,
                        filter_counts=filter_counts_for_save,
                    )
                    logger.info(f"Finalized collection {collection_id} with {len(raw_tweets)} tweets")
                except Exception as e:
                    logger.error(f"Failed to finalize collection: {e}")
                    # Try direct save as fallback
                    try:
                        collection_id = TweetStorage.save_collection(
                            project_key, raw_tweets, filtered_tweets, storage_config,
                            filter_counts=filter_counts_for_save,
                        )
                    except Exception as e2:
                        logger.error(f"Fallback save also failed: {e2}")
                        storage_error = str(e2)
            
            has_tweets = len(filtered_tweets) > 0
            # Surface storage truncation: save_collection caps raw/filtered at
            # MAX_TWEETS_PER_COLLECTION, so a very high-volume day silently stores
            # fewer tweets than were fetched. Tell the caller instead of dropping
            # it silently in a metadata flag only.
            truncated = (
                len(raw_tweets) > MAX_TWEETS_PER_COLLECTION
                or len(filtered_tweets) > MAX_TWEETS_PER_COLLECTION
            )
            counts = dict(result.get('counts') or {})
            if collection_id:
                metadata = TweetStorage.get_collection_metadata(project_key, collection_id) or {}
                counts.update(metadata.get('counts') or {})
                raw_tweets = TweetStorage.get_collection_tweets(project_key, collection_id, 'raw')
                filtered_tweets = TweetStorage.get_collection_tweets(project_key, collection_id, 'filtered')
            counts.update(raw=len(raw_tweets), filtered=len(filtered_tweets))
            response = {
                'success': storage_error is None,
                'tweets': filtered_tweets,
                'raw_tweets': raw_tweets,
                'counts': counts,
                'summary': result.get('summary', {}),
                'time_window': result.get('time_window', {}),
                'config': storage_config,
                'partial': False,
                'truncated': truncated,
                'collection_id': collection_id
            }
            if result.get('warnings'):
                response['warnings'] = result['warnings']
            if storage_error:
                response['error'] = f'Failed to persist collection: {storage_error}'
                response['partial'] = True
            elif not has_tweets:
                response['message'] = (
                    'Collection completed but returned 0 tweets. '
                    'Try broadening your search terms, expanding the time window, or adjusting filters.'
                )
            elif truncated:
                response['warning'] = (
                    f'Collection exceeded the {MAX_TWEETS_PER_COLLECTION}-tweet storage cap; '
                    f'only the first {MAX_TWEETS_PER_COLLECTION} were stored.'
                )
            return response
            
        except Exception as e:
            logger.error(f"Error collecting tweets: {e}")
            
            # Try to recover any saved tweets. Like the timeout path, these are
            # RAW (saved before filtering) and MUST go through
            # apply_collection_filters before being finalized as filtered, so
            # out-of-domain tweets are never persisted or plotted. Use `config`
            # (carries domain_bounds + live domain_geometry), not storage_config.
            recovered_tweets = []
            filtered_recovered = []
            recovery_counts = None
            if incremental_enabled and project_key:
                try:
                    from backend_services.twitter_api_io_v2.domain_collector_v2 import apply_collection_filters
                    recovered_tweets = TweetStorage.get_in_progress_tweets(project_key, job_id)
                    partial_rows = getattr(e, 'partial_tweets', None) or []
                    if partial_rows:
                        seen = {tweet.get('id') for tweet in recovered_tweets if tweet.get('id') is not None}
                        recovered_tweets.extend(tweet for tweet in partial_rows
                                                if tweet.get('id') is None or tweet.get('id') not in seen)
                    if recovered_tweets:
                        filtered_recovered, recovery_counts = apply_collection_filters(
                            recovered_tweets, config, dedupe=True
                        )
                        logger.info(
                            f"Recovered {len(recovered_tweets)} raw tweets after error "
                            f"({len(filtered_recovered)} passed domain/relevance filters)"
                        )
                        # Save what we have (filtered)
                        if partial_rows:
                            collection_id = TweetStorage.save_collection(
                                project_key, recovered_tweets, filtered_recovered, storage_config,
                                filter_counts=recovery_counts)
                            TweetStorage.cleanup_in_progress(project_key, job_id)
                        else:
                            collection_id = TweetStorage.finalize_incremental_collection(
                                project_key, job_id, filtered_recovered, storage_config,
                                filter_counts=recovery_counts,
                            )
                    else:
                        # Nothing was saved before the error — drop the empty
                        # in-progress dir so it doesn't leak.
                        TweetStorage.cleanup_in_progress(project_key, job_id)
                except Exception as recovery_error:
                    logger.warning(f"Failed to recover tweets after error: {recovery_error}")
            
            user_error = user_facing_tweet_error(str(e))

            return {
                'success': len(filtered_recovered) > 0,
                'tweets': filtered_recovered,
                'raw_tweets': recovered_tweets,
                'counts': recovery_counts or {'raw': len(recovered_tweets), 'filtered': len(filtered_recovered)},
                'summary': {},
                'time_window': {},
                'config': storage_config,
                'partial': len(recovered_tweets) > 0,
                'collection_id': collection_id,
                'error': user_error
            }
    
    @staticmethod
    def collect_tweets_polling(config: Dict[str, Any], job_id: Optional[str] = None) -> Dict[str, Any]:
        """Poll overlapping windows, retry failed windows, and persist one session.

        The success watermark advances only after fetched evidence is saved.
        Overlap catches tweets indexed late; IDs deduplicate retry/overlap pages.
        """
        from backend_api.services.job_service import JobService, JobStatus
        from backend_services.twitter_api_io_v2.domain_collector_v2 import apply_collection_filters

        project_key = config.get('project_key')
        if not project_key:
            return {'success': False, 'error': 'project_key is required for near-real-time polling collection',
                    'tweets': [], 'raw_tweets': [], 'counts': {'raw': 0, 'filtered': 0}}
        job_id = job_id or f"poll_{uuid.uuid4().hex}"

        def integer(key, default):
            try:
                return int(config.get(key, default))
            except (TypeError, ValueError, OverflowError):
                return default

        interval = min(3600, max(10, integer('poll_interval_seconds', 45)))
        window = min(3600, max(30, integer('poll_window_seconds', 180)))
        lifetime = min(86400, max(60, integer('poll_max_lifetime_seconds', 1800)))
        limit = min(MAX_TWEETS_PER_COLLECTION, max(1, integer('max_results', MAX_TWEETS_PER_COLLECTION)))
        per_poll = min(Config.MAX_TWEET_RESULTS, max(1, integer('max_results_per_poll', 100)))
        storage_config = {key: value for key, value in config.items()
                          if key != 'domain_geometry' and not callable(value)}
        storage_config.update(collection_source='polling_realtime', mode='realtime')
        try:
            TweetStorage.start_incremental_collection(project_key, job_id, storage_config)
        except Exception as exc:
            return {'success': False, 'error': f'Cannot start polling storage: {exc}',
                    'tweets': [], 'raw_tweets': [], 'counts': {'raw': 0, 'filtered': 0}}

        def cancelled():
            return JobService.is_cancelled(job_id, project_key=project_key)

        deadline = None
        if config.get('end_time'):
            try:
                deadline = datetime.fromisoformat(config['end_time'].replace('Z', '+00:00'))
                deadline = deadline.replace(tzinfo=timezone.utc) if deadline.tzinfo is None else deadline.astimezone(timezone.utc)
            except (ValueError, TypeError, AttributeError):
                TweetStorage.cleanup_in_progress(project_key, job_id)
                return {'success': False, 'error': 'Invalid realtime end_time', 'counts': {'raw': 0, 'filtered': 0}}
        seen_ids = set()
        total = polls = errors = 0
        dropped_outside_time = 0
        started = time.monotonic()
        watermark = datetime.now(timezone.utc) - timedelta(seconds=window)
        selected_start = parse_tweet_time(config.get('start_time'))
        if selected_start is not None:
            watermark = max(watermark, selected_start)
        first_since = watermark
        last_until = watermark
        outstanding_error = None
        stop_reason = 'lifetime'

        def should_stop():
            nonlocal deadline, stop_reason
            from backend_api.services.streaming_lifecycle import shutting_down
            if shutting_down():
                stop_reason = 'application_stopping'
                return True
            if config.get('_automation_run_id'):
                from backend_api.services.activity_automation import execution_state
                state = execution_state(config['_automation_run_id'])
                if state.get('effective_stop'):
                    deadline = datetime.fromisoformat(state['effective_stop'].replace('Z', '+00:00'))
                if state['stop']:
                    stop_reason = state['reason']
                    return True
            if deadline is not None and datetime.now(timezone.utc) >= deadline:
                stop_reason = 'end_time'
                return True
            return cancelled() or time.monotonic() - started >= lifetime

        while not cancelled() and time.monotonic() - started < lifetime and total < limit:
            if should_stop():
                break
            now = datetime.now(timezone.utc)
            if deadline is not None and now >= deadline:
                stop_reason = 'end_time'
                break
            since = min(watermark, now - timedelta(seconds=window))
            if selected_start is not None:
                since = max(since, selected_start)
            iteration = dict(config, start_time=since.isoformat().replace('+00:00', 'Z'),
                             end_time=now.isoformat().replace('+00:00', 'Z'),
                             max_results=min(per_poll, limit - total))
            complete = False
            try:
                result = collect(iteration, cancel_check=should_stop)
                if result.get('success') is False:
                    raise RuntimeError(result.get('error') or 'Polling search failed')
                fetched = result.get('raw_tweets') or result.get('tweets') or []
                complete = True
            except Exception as exc:
                errors += 1
                outstanding_error = user_facing_tweet_error(str(exc))
                fetched = getattr(exc, 'partial_tweets', None) or []
                logger.warning('Polling iteration failed for %s: %s', job_id, exc)

            batch = []
            batch_ids = set()
            for tweet in fetched:
                if not tweet_in_time_window(tweet, selected_start, deadline):
                    dropped_outside_time += 1
                    continue
                tid = tweet.get('id')
                if tid is None or (tid not in seen_ids and tid not in batch_ids):
                    batch.append(tweet)
                    if tid is not None:
                        batch_ids.add(tid)
            batch = batch[:limit - total]
            try:
                if batch:
                    saved_total = TweetStorage.append_tweets_incremental(project_key, job_id, batch)
                    accepted = max(0, min(len(batch), saved_total - total))
                    seen_ids.update(tweet['id'] for tweet in batch[:accepted] if tweet.get('id') is not None)
                    total = saved_total
                    if accepted != len(batch):
                        raise RuntimeError('Polling storage did not accept the complete batch')
                if complete:
                    watermark = last_until = now
                    outstanding_error = None
            except Exception as exc:
                errors += 1
                outstanding_error = f'Polling storage failed: {exc}'
                logger.error('%s', outstanding_error)
                # Keep the watermark so unsaved rows remain eligible on retry.

            polls += 1
            try:
                JobService.update_job_status(project_key, job_id, JobStatus.RUNNING,
                                             progress={'current': total, 'total': limit,
                                                       'message': f'Near-real-time: {total} tweets over {polls} poll(s)'})
            except Exception as exc:
                logger.warning('Polling progress update failed: %s', exc)
            if total >= limit:
                stop_reason = 'result_limit'
                break
            if config.get('_automation_run_id') and outstanding_error:
                # Preserve any partial evidence, but never replay an ambiguous
                # paid window automatically. Manual polling retains its retry
                # behavior; Autopilot requires a new explicit owner decision.
                stop_reason = 'automation_error'
                break
            slept = 0.0
            while slept < interval and not cancelled():
                if should_stop():
                    break
                if deadline is not None and datetime.now(timezone.utc) >= deadline:
                    break
                step = min(1.0, interval - slept)
                time.sleep(step)
                slept += step

        filtered = []
        deduped = []
        counts = {}
        collection_id = None
        finalize_error = None
        try:
            raw = TweetStorage.get_in_progress_tweets(project_key, job_id) or []
            final_ids = set()
            for tweet in raw:
                tid = tweet.get('id')
                if tid is None or tid not in final_ids:
                    deduped.append(tweet)
                    if tid is not None:
                        final_ids.add(tid)
            filtered, counts = apply_collection_filters(deduped, config, dedupe=True)
            if deduped:
                collection_id = TweetStorage.finalize_incremental_collection(
                    project_key, job_id, filtered, storage_config, filter_counts=counts)
            else:
                TweetStorage.cleanup_in_progress(project_key, job_id)
        except Exception as exc:
            finalize_error = f'Failed to save polling collection: {exc}'
            logger.error('%s', finalize_error)
        counts = dict(counts or {})
        counts.update(raw=len(deduped), filtered=len(filtered), polls=polls, poll_errors=errors)
        counts['dropped_outside_time_window'] = dropped_outside_time
        if cancelled():
            stop_reason = 'cancelled'
        payload = {
            'success': finalize_error is None and (collection_id is not None or outstanding_error is None),
            'tweets': [] if collection_id else filtered,
            'raw_tweets': [], 'counts': counts,
            'summary': {'polls': polls, 'mode': 'realtime', 'backend': 'polling', 'stop_reason': stop_reason},
            'time_window': {'start_time': first_since.isoformat().replace('+00:00', 'Z'),
                            'end_time': last_until.isoformat().replace('+00:00', 'Z')},
            'config': storage_config, 'partial': bool(outstanding_error or finalize_error),
            'collection_id': collection_id,
        }
        if outstanding_error or finalize_error:
            payload['error'] = finalize_error or outstanding_error
        if cancelled():
            JobService.update_job_status(project_key, job_id, JobStatus.CANCELLED,
                                         progress={'message': f'Near-real-time stopped: {len(filtered)} tweets saved'}, result=payload)
        return payload
