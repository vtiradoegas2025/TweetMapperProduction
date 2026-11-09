"""
Tweet Storage Service
Manages immutable tweet collections with support for raw and filtered tweets.
Collections are stored per project and never deleted - only appended.
"""
import fcntl
import json
import logging
from backend_api.utils.artifact_retention import retention_guard
import os
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backend_api.utils.project_config import get_project_dir, validate_job_id

logger = logging.getLogger(__name__)

# Production limits to prevent memory overload
MAX_TWEETS_PER_COLLECTION = 10000  # Maximum tweets per collection
MAX_COLLECTIONS_PER_PROJECT = 50   # Maximum collections per project


def _utcnow() -> datetime:
    """Return current UTC time as timezone-aware datetime."""
    return datetime.now(timezone.utc)


def _utcnow_iso() -> str:
    """Return current UTC timestamp in ISO-8601 with Z suffix."""
    return _utcnow().isoformat().replace('+00:00', 'Z')


@contextmanager
def file_lock(lock_path: Path, timeout: float = 30.0):
    """
    Acquire an exclusive lock on a project directory to prevent concurrent writes.

    Uses fcntl.flock with non-blocking retries to enforce the timeout.

    Args:
        lock_path: Path to the directory to lock
        timeout: Maximum seconds to wait for the lock before raising TimeoutError

    Yields:
        None once lock is acquired

    Raises:
        TimeoutError: If the lock cannot be acquired within the timeout period
    """
    import time as _time

    lock_file_path = lock_path / '.lock'
    lock_file_path.touch(exist_ok=True)

    lock_file = None
    try:
        lock_file = open(lock_file_path, 'w')
        logger.debug(f"Acquiring lock on {lock_file_path} (timeout={timeout}s)")

        deadline = _time.monotonic() + timeout
        poll_interval = 0.1  # Start with 100ms between retries
        while True:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break  # Lock acquired
            except (OSError, BlockingIOError):
                remaining = deadline - _time.monotonic()
                if remaining <= 0:
                    lock_file.close()
                    lock_file = None
                    logger.error(f"Timed out waiting for lock on {lock_file_path} after {timeout}s")
                    raise TimeoutError(
                        f"Could not acquire file lock on {lock_file_path} within {timeout}s. "
                        f"Another process may be holding the lock. Try again shortly."
                    )
                _time.sleep(min(poll_interval, remaining))
                poll_interval = min(poll_interval * 1.5, 1.0)  # Back off up to 1s

        logger.debug(f"Lock acquired on {lock_file_path}")
        yield
    finally:
        if lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            lock_file.close()
            logger.debug(f"Lock released on {lock_file_path}")


@contextmanager
def timed_flock(lock_file_path: Path, timeout: float = 30.0):
    """Acquire an exclusive flock on an arbitrary lock file with a non-blocking
    deadline loop, so a wedged holder fails fast (TimeoutError) instead of
    hanging the calling thread forever. Shared by project_lock / map_state_lock
    / the audit logger, which previously used bare blocking flock(LOCK_EX).
    """
    import time as _time
    lock_file_path.parent.mkdir(parents=True, exist_ok=True)
    lock_file_path.touch(exist_ok=True)
    lock_file = open(lock_file_path, 'w')
    try:
        deadline = _time.monotonic() + timeout
        poll = 0.1
        while True:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except (OSError, BlockingIOError):
                remaining = deadline - _time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"Could not acquire lock {lock_file_path} within {timeout}s"
                    )
                _time.sleep(min(poll, remaining))
                poll = min(poll * 1.5, 1.0)
        yield
    finally:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        finally:
            lock_file.close()


def atomic_json_write(file_path: Path, data: Any) -> None:
    """
    Atomically write JSON data to a file using tempfile + fsync + os.replace.

    Ensures that concurrent readers never see a half-written file: either
    they read the old content or the new content, never a truncated mix.
    This is the required pattern for any JSON file that could be read
    concurrently (manifest.json, domain_selection.json, index.json, etc.).

    The caller is responsible for holding a file_lock() if multiple writers
    could race on the same file.
    """
    import tempfile
    payload = json.dumps(data, indent=2)
    fd, tmp_path = tempfile.mkstemp(
        prefix=f'.{file_path.stem}.', suffix='.tmp',
        dir=str(file_path.parent),
    )
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, str(file_path))
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


class TweetStorage:
    """
    Service for managing tweet collections.
    
    Storage structure per project:
        {project_dir}/
        ├── tweets/
        │   ├── collections/
        │   │   ├── col_{timestamp}/
        │   │   │   ├── raw.jsonl
        │   │   │   ├── filtered.jsonl
        │   │   │   └── metadata.json
        │   └── index.json
    """
    
    @staticmethod
    def _get_tweets_dir(project_key: str) -> Path:
        """Get the tweets directory for a project."""
        project_dir = get_project_dir(project_key)
        tweets_dir = project_dir / 'tweets'
        tweets_dir.mkdir(parents=True, exist_ok=True)
        return tweets_dir
    
    @staticmethod
    def _get_collections_dir(project_key: str) -> Path:
        """Get the collections directory for a project."""
        tweets_dir = TweetStorage._get_tweets_dir(project_key)
        collections_dir = tweets_dir / 'collections'
        collections_dir.mkdir(parents=True, exist_ok=True)
        return collections_dir

    @staticmethod
    def _validate_collection_id(collection_id: str) -> str:
        """Validate and sanitize a collection_id to prevent path traversal.

        Collection IDs are generated as ``col_{YYYYMMDDTHHMMSS}_{6hex}`` by
        ``save_collection``.  This guard rejects anything that does not match
        that pattern — in particular ``..``, ``/``, and null bytes.

        Returns the validated collection_id or raises ValueError.
        """
        if not collection_id or not re.fullmatch(r'col_\d{8}T\d{6}_[a-f0-9]{6}', collection_id):
            raise ValueError(f"Invalid collection_id: {collection_id!r}")
        return collection_id
    
    @staticmethod
    def _get_index_path(project_key: str) -> Path:
        """Get the path to the collections index file."""
        tweets_dir = TweetStorage._get_tweets_dir(project_key)
        return tweets_dir / 'index.json'
    
    @staticmethod
    def _load_index(project_key: str) -> Dict[str, Any]:
        """Load the collections index.

        If the index is missing or corrupt — or present but empty while
        collections exist on disk — rebuild it from the on-disk
        collections/col_*/metadata.json rather than silently returning an empty
        registry (which the next save would persist, orphaning real data).
        """
        index_path = TweetStorage._get_index_path(project_key)
        if index_path.exists():
            try:
                with open(index_path, 'r') as f:
                    index = json.load(f)
                if not index.get('collections') and TweetStorage._has_disk_collections(project_key):
                    logger.warning(
                        f"index.json for {project_key} is empty but collections exist on disk; "
                        f"rebuilding from disk"
                    )
                    return TweetStorage._rebuild_index_from_disk(project_key)
                return index
            except (json.JSONDecodeError, IOError) as e:
                logger.warning(f"Failed to load index for {project_key}: {e}; rebuilding from disk")
                return TweetStorage._rebuild_index_from_disk(project_key)

        # No index file yet — rebuild in case collections exist without one.
        return TweetStorage._rebuild_index_from_disk(project_key)
    
    @staticmethod
    def _save_index(project_key: str, index: Dict[str, Any]):
        """Save the collections index atomically to prevent corruption on crash."""
        import tempfile
        index_path = TweetStorage._get_index_path(project_key)
        payload = json.dumps(index, indent=2)
        fd, tmp_path = tempfile.mkstemp(
            prefix=".index.", suffix=".tmp", dir=str(index_path.parent)
        )
        try:
            with os.fdopen(fd, 'w') as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, index_path)
        finally:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
    
    @staticmethod
    def _has_disk_collections(project_key: str) -> bool:
        """True if any collections/col_* directory exists on disk (cheap scan)."""
        collections_dir = TweetStorage._get_collections_dir(project_key)
        try:
            return any(
                p.is_dir() and p.name.startswith('col_')
                for p in collections_dir.iterdir()
            )
        except (OSError, FileNotFoundError):
            return False

    @staticmethod
    def _rebuild_index_from_disk(project_key: str) -> Dict[str, Any]:
        """Rebuild the collections index by scanning collections/col_*/metadata.json.

        Disk is the source of truth here (a pruned/deleted collection has no
        dir, so it is not resurrected). The most-recently-created collection
        becomes active. Used when index.json is missing or corrupt.
        """
        collections_dir = TweetStorage._get_collections_dir(project_key)
        rebuilt: Dict[str, Any] = {'collections': [], 'active_collection_id': None}
        try:
            col_dirs = [p for p in collections_dir.iterdir() if p.is_dir() and p.name.startswith('col_')]
        except (OSError, FileNotFoundError):
            return rebuilt

        for col_dir in col_dirs:
            cid = col_dir.name
            try:
                TweetStorage._validate_collection_id(cid)
            except ValueError:
                continue
            meta = TweetStorage.get_collection_metadata(project_key, cid) or {}
            rebuilt['collections'].append({
                'id': cid,
                'created_at': meta.get('created_at', ''),
                'counts': meta.get('counts', {}),
                'config_summary': meta.get('config_summary', ''),
            })

        if rebuilt['collections']:
            rebuilt['collections'].sort(key=lambda c: (c.get('created_at') or '', c['id']))
            rebuilt['active_collection_id'] = rebuilt['collections'][-1]['id']
            logger.info(
                f"Rebuilt index for {project_key} from disk: "
                f"{len(rebuilt['collections'])} collection(s)"
            )
        return rebuilt

    @staticmethod
    def _remove_collections_from_manifest(project_key: str, collection_ids: List[str]) -> None:
        """Remove collection entries from manifest.tweet_collections. Caller holds file_lock."""
        if not collection_ids:
            return
        try:
            project_dir = get_project_dir(project_key)
            manifest_path = project_dir / 'manifest.json'
            if not manifest_path.exists():
                return
            with open(manifest_path, 'r') as f:
                manifest = json.load(f)
            ids = set(collection_ids)
            manifest['tweet_collections'] = [
                c for c in (manifest.get('tweet_collections') or []) if c.get('id') not in ids
            ]
            if manifest.get('active_collection_id') in ids:
                manifest['active_collection_id'] = None
            manifest['updated_at'] = datetime.now(timezone.utc).isoformat()
            atomic_json_write(manifest_path, manifest)
        except Exception as e:
            logger.warning(f"Failed to prune collections from manifest: {e}")

    @staticmethod
    def _prune_oldest_collections(project_key: str, index: Dict[str, Any], protected_ids=None) -> List[str]:
        """Select FIFO removals so a new collection fits under the cap.

        Mutates the in-memory registry only. The caller must commit the new
        registry before removing old evidence from disk or the manifest.
        """
        collections = index.get('collections') or []
        if len(collections) < MAX_COLLECTIONS_PER_PROJECT:
            return []
        pruned_ids: List[str] = []
        protected=set(protected_ids or ())
        if index.get('active_collection_id'):
            protected.add(index['active_collection_id'])
        # Keep room for the incoming collection (so result stays <= cap).
        while len(index['collections']) >= MAX_COLLECTIONS_PER_PROJECT:
            oldest = next((entry for entry in index['collections'] if entry.get('id') not in protected),None)
            if oldest is None:
                break
            index['collections'].remove(oldest)
            oid = oldest.get('id')
            if not oid:
                continue
            TweetStorage._validate_collection_id(oid)
            pruned_ids.append(oid)
            if index.get('active_collection_id') == oid:
                index['active_collection_id'] = None
        if pruned_ids:
            logger.info(
                f"FIFO prune: removed {len(pruned_ids)} oldest collection(s) for {project_key} "
                f"to stay under the {MAX_COLLECTIONS_PER_PROJECT} cap: {pruned_ids}"
            )
        return pruned_ids

    @staticmethod
    def _delete_pruned_collections(project_key: str, collection_ids: List[str]) -> None:
        import shutil
        collections_dir = TweetStorage._get_collections_dir(project_key)
        for collection_id in collection_ids:
            try:
                old_dir = collections_dir / TweetStorage._validate_collection_id(collection_id)
                if old_dir.exists():
                    shutil.rmtree(old_dir)
            except Exception as exc:
                logger.warning(f'FIFO prune: failed to remove {collection_id}: {exc}')
        TweetStorage._remove_collections_from_manifest(project_key, collection_ids)

    @staticmethod
    def _write_jsonl(file_path: Path, tweets: List[Dict[str, Any]]):
        """Write tweets to a JSONL file."""
        with open(file_path, 'w', encoding='utf-8') as f:
            for tweet in tweets:
                f.write(json.dumps(tweet, ensure_ascii=False) + '\n')
    
    @staticmethod
    def _read_jsonl(file_path: Path) -> List[Dict[str, Any]]:
        """Read tweets from a JSONL file."""
        tweets = []
        if not file_path.exists():
            return tweets
        
        with open(file_path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        tweets.append(json.loads(line))
                    except json.JSONDecodeError as e:
                        logger.warning(f"Failed to parse line in {file_path}: {e}")
        return tweets
    
    @staticmethod
    def _read_jsonl_paginated(file_path: Path, skip: int = 0, limit: int = 100) -> Tuple[List[Dict[str, Any]], int]:
        """
        Read tweets from a JSONL file with pagination.
        
        Streams through file to avoid loading everything into memory.
        
        Args:
            file_path: Path to the JSONL file
            skip: Number of lines to skip (for pagination offset)
            limit: Maximum number of tweets to return
            
        Returns:
            Tuple of (tweets list, total count in file)
        """
        tweets = []
        total = 0

        if not file_path.exists():
            return tweets, total

        # Count and paginate by successfully-parsed records only — blank or
        # garbage physical lines must not inflate `total` or shift the offset
        # (which would yield phantom empty pages / off-by-N windows).
        with open(file_path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError as e:
                    logger.warning(f"Failed to parse line in {file_path}: {e}")
                    continue
                if total >= skip and len(tweets) < limit:
                    tweets.append(record)
                total += 1

        return tweets, total
    
    @staticmethod
    def _count_jsonl_lines(file_path: Path) -> int:
        """Count lines in a JSONL file without loading all data."""
        if not file_path.exists():
            return 0
        
        count = 0
        with open(file_path, 'r', encoding='utf-8') as f:
            for _ in f:
                count += 1
        return count
    
    @staticmethod
    def _derive_collection_source(config: Dict[str, Any]) -> str:
        """
        Derive 'streaming' | 'archive' | 'polling_realtime' for a collection.
        Explicit collection_source wins; otherwise inferred from mode.
        Used both when writing new manifest entries and as a defensive
        fallback when reading old entries.
        """
        explicit = str(config.get('collection_source', '') or '').strip().lower()
        if explicit in ('streaming', 'archive', 'polling_realtime'):
            return explicit
        mode = str(config.get('mode', '') or '').strip().lower()
        if mode == 'realtime':
            return 'streaming'
        return 'archive'

    @staticmethod
    def _build_collection_entry(collection_id: str, counts: Dict[str, int],
                                config_summary: str, created_at: str,
                                config: Dict[str, Any]) -> Dict[str, Any]:
        """
        Build the structured collection entry stored in manifest.tweet_collections[].
        Lifted out of _update_manifest so the same shape is reused if we ever
        need to backfill or rewrite entries from on-disk metadata.
        """
        source = TweetStorage._derive_collection_source(config)
        # mode is what the user *configured*; source is how it was actually
        # collected. They line up today (realtime↔streaming, archive↔archive)
        # but we record both so future changes can introduce new modes
        # without losing the historical distinction.
        mode = str(config.get('mode', '') or '').strip().lower() or (
            'realtime' if source in ('streaming', 'polling_realtime') else 'archive'
        )

        time_range = None
        start_time = config.get('start_time')
        end_time = config.get('end_time')
        if start_time or end_time:
            time_range = {
                'start': start_time or None,
                'end': end_time or None,
            }

        return {
            'id': collection_id,
            'created_at': created_at,
            'counts': counts,
            'config_summary': config_summary,
            # New structured fields — let the UI render badges and per-collection
            # info without re-reading metadata.json from disk for every entry.
            'source': source,
            'mode': mode,
            'query_used': config.get('query_used') or None,
            'time_range': time_range,
            # Populated by record_geoserver_publication() once the user
            # publishes this collection. None means "lives only on local disk".
            'geoserver': None,
        }

    @staticmethod
    def _update_manifest(project_key: str, collection_id: str, counts: Dict[str, int],
                        config_summary: str, created_at: str,
                        config: Optional[Dict[str, Any]] = None,
                        active_collection_id: Optional[str] = None):
        """
        Update the project manifest with collection info.

        IMPORTANT: The caller must hold file_lock(project_dir) to prevent
        concurrent manifest reads/writes from racing. save_collection()
        already does this.
        """
        try:
            project_dir = get_project_dir(project_key)
            manifest_path = project_dir / 'manifest.json'

            if not manifest_path.exists():
                logger.warning(f"Manifest not found for project {project_key}")
                return

            with open(manifest_path, 'r') as f:
                manifest = json.load(f)

            # Initialize tweet_collections array if not present
            if 'tweet_collections' not in manifest:
                manifest['tweet_collections'] = []

            collection_entry = TweetStorage._build_collection_entry(
                collection_id=collection_id,
                counts=counts,
                config_summary=config_summary,
                created_at=created_at,
                config=config or {},
            )

            # Check if collection already exists (shouldn't happen, but be safe)
            existing_ids = [c.get('id') for c in manifest['tweet_collections']]
            if collection_id not in existing_ids:
                manifest['tweet_collections'].append(collection_entry)

            # Update active collection
            manifest['active_collection_id'] = active_collection_id or collection_id

            # Update timestamp
            manifest['updated_at'] = datetime.now(timezone.utc).isoformat()

            # Atomic write — prevents half-written manifest on crash
            atomic_json_write(manifest_path, manifest)

        except Exception as e:
            # Log at ERROR: a missing manifest entry means the collection
            # exists on disk but won't appear in the UI or exports.
            # We don't re-raise because the tweet files are already saved
            # and we don't want save_collection's cleanup to delete them.
            logger.error(f"Failed to update manifest with collection info: {e}")
    
    @staticmethod
    def record_geoserver_publication(
        project_key: str,
        collection_id: str,
        layer_name: str,
        layer_url: str,
    ) -> bool:
        """
        Record a successful GeoServer publication for a tweet collection.

        Updates the matching `tweet_collections[]` entry's `geoserver` block
        in manifest.json AND appends a structured record to `manifest.exports[]`
        so the project carries an auditable history of what's been published.

        Idempotent on republish: republishing overwrites the entry's
        geoserver block (so layer_url and published_at refresh) and appends
        a new entry to manifest.exports[] (so the audit trail keeps every
        publish event, not just the most recent one).

        Returns True on success, False if the collection isn't in the
        manifest (shouldn't happen in practice — the route validates the
        collection exists before calling this — but better than silently
        no-oping if a manifest is corrupted).
        """
        TweetStorage._validate_collection_id(collection_id)
        project_dir = get_project_dir(project_key)
        manifest_path = project_dir / 'manifest.json'

        if not manifest_path.exists():
            logger.warning(
                f"Cannot record GeoServer publication: manifest not found for {project_key}"
            )
            return False

        published_at = _utcnow_iso()
        publication_record = {
            'type': 'tweets',
            'collection_id': collection_id,
            'layer_name': layer_name,
            'layer_url': layer_url,
            'published_at': published_at,
        }

        with file_lock(project_dir):
            try:
                with open(manifest_path, 'r') as f:
                    manifest = json.load(f)
            except (json.JSONDecodeError, IOError) as exc:
                logger.error(
                    f"Failed to read manifest for GeoServer publication record: {exc}"
                )
                return False

            collections = manifest.get('tweet_collections') or []
            target = None
            for entry in collections:
                if entry.get('id') == collection_id:
                    target = entry
                    break

            if target is None:
                logger.warning(
                    f"Cannot record GeoServer publication: collection {collection_id} "
                    f"not in manifest for {project_key}"
                )
                return False

            target['geoserver'] = {
                'published': True,
                'layer_name': layer_name,
                'layer_url': layer_url,
                'published_at': published_at,
            }

            exports = manifest.setdefault('exports', [])
            if not isinstance(exports, list):
                # Defensive against a manifest that somehow stored a non-list
                # in this slot. Don't blow up — reset to a list and continue.
                exports = []
                manifest['exports'] = exports
            exports.append(publication_record)

            manifest['updated_at'] = datetime.now(timezone.utc).isoformat()

            # Atomic write — manifest.json is read by other endpoints (project
            # list, get_project) so a half-written file would corrupt the UI.
            atomic_json_write(manifest_path, manifest)

        logger.info(
            f"Recorded GeoServer publication: {project_key}/{collection_id} -> {layer_name}"
        )
        return True

    @staticmethod
    def _build_config_summary(config: Dict[str, Any]) -> str:
        """Build a human-readable summary of the collection config."""
        parts = []

        hashtags = config.get('hashtags', [])
        if hashtags:
            parts.append(f"hashtags: {','.join(hashtags[:3])}")
            if len(hashtags) > 3:
                parts[-1] += f"+{len(hashtags)-3}"

        extra_terms = config.get('extra_terms', [])
        if extra_terms:
            parts.append(f"terms: {','.join(extra_terms[:2])}")
            if len(extra_terms) > 2:
                parts[-1] += f"+{len(extra_terms)-2}"

        min_likes = config.get('min_likes', 0)
        if min_likes > 0:
            parts.append(f"min_likes: {min_likes}")

        if config.get('verified_only'):
            parts.append("verified_only")

        if config.get('media_required'):
            parts.append("media_required")

        # Don't default mode to 'realtime' — that hid streaming-vs-archive
        # provenance for archive runs that didn't explicitly set mode. Use
        # the derived source instead, which infers from mode but distinguishes
        # streaming from polling.
        source = TweetStorage._derive_collection_source(config)
        mode = str(config.get('mode', '') or '').strip().lower()
        if mode:
            parts.append(f"mode: {mode}")
        parts.append(f"source: {source}")

        return ' | '.join(parts) if parts else 'default config'
    
    @staticmethod
    @retention_guard
    def save_collection(project_key: str, raw_tweets: List[Dict[str, Any]],
                       filtered_tweets: List[Dict[str, Any]],
                       config: Dict[str, Any],
                       filter_counts: Optional[Dict[str, int]] = None,
                       set_active: bool = True,
                       was_truncated: bool = False) -> str:
        """
        Save a new tweet collection.

        This is an atomic operation - if any step fails, no partial data is saved.
        Enforces production limits on collection count and tweet count.

        Args:
            project_key: The project identifier
            raw_tweets: All tweets before filtering
            filtered_tweets: Tweets after filtering (deduped, within bounds, etc.)
            config: The collection configuration used
            filter_counts: Optional rich counters from apply_collection_filters
                (dropped_likes, dropped_unverified, dropped_out_of_bounds, etc).
                When provided, these are merged into the saved counts so the
                user can see *which* filter dropped each tweet — without this,
                a 200 raw / 0 filtered run is indistinguishable from "the
                bounds box rejected everything" vs "min_likes was too high".
            set_active: When True (default) this collection becomes the active
                one. When False it is made active only if no collection is
                currently active, so a background finalize (e.g. a streaming
                session ending while the user is viewing another collection)
                doesn't silently switch what the user is looking at.

        Returns:
            The collection_id for the saved collection

        Raises:
            Exception: If collection limits are exceeded
        """
        # Collection-count cap is enforced inside the file_lock below via FIFO
        # prune (see _prune_oldest_collections), so the check + prune + save are
        # atomic and a busy project never dead-ends at the cap.

        # Enforce tweet count limits (truncate if necessary)
        truncated = was_truncated
        if len(raw_tweets) > MAX_TWEETS_PER_COLLECTION:
            logger.warning(
                f"Raw tweets ({len(raw_tweets)}) exceed limit ({MAX_TWEETS_PER_COLLECTION}), truncating"
            )
            raw_tweets = raw_tweets[:MAX_TWEETS_PER_COLLECTION]
            truncated = True
        
        if len(filtered_tweets) > MAX_TWEETS_PER_COLLECTION:
            logger.warning(
                f"Filtered tweets ({len(filtered_tweets)}) exceed limit ({MAX_TWEETS_PER_COLLECTION}), truncating"
            )
            filtered_tweets = filtered_tweets[:MAX_TWEETS_PER_COLLECTION]
            truncated = True

        # Every filtered record must have raw evidence in this same collection.
        # Independently capping both lists could save a later passing tweet even
        # after its raw provider record had already been discarded by the cap.
        def evidence_key(tweet):
            if isinstance(tweet, dict) and tweet.get('id') is not None:
                return ('id', str(tweet['id']))
            return ('record', json.dumps(tweet, sort_keys=True, ensure_ascii=False))
        raw_keys = {evidence_key(tweet) for tweet in raw_tweets}
        backed = [tweet for tweet in filtered_tweets if evidence_key(tweet) in raw_keys]
        if len(backed) != len(filtered_tweets):
            truncated = True
            filtered_tweets = backed
        
        # Generate collection ID with timestamp + random suffix to avoid collisions
        # when multiple collections are created in the same second.
        now = _utcnow()
        timestamp_str = now.strftime('%Y%m%dT%H%M%S')
        collection_id = f"col_{timestamp_str}_{uuid.uuid4().hex[:6]}"
        created_at = now.isoformat().replace('+00:00', 'Z')
        
        # Get project directory for locking
        project_dir = get_project_dir(project_key)
        from backend_api.utils.artifact_retention import protected_artifact_ids
        existing_ids=[entry['id'] for entry in TweetStorage._load_index(project_key).get('collections',[]) if entry.get('id')]
        protected_ids=protected_artifact_ids(project_key,'tweet_collection',existing_ids)
        
        # Use file lock to prevent concurrent writes
        with file_lock(project_dir):
            try:
                # Load/rebuild the registry before creating the new collection
                # directory. If this happened afterward on a brand-new project,
                # the rebuild would discover the just-written collection and we
                # would append the same ID a second time below.
                index = TweetStorage._load_index(project_key)

                # Create collection directory
                collections_dir = TweetStorage._get_collections_dir(project_key)
                collection_dir = collections_dir / collection_id
                collection_dir.mkdir(parents=True, exist_ok=True)
                
                # Write raw tweets
                raw_path = collection_dir / 'raw.jsonl'
                TweetStorage._write_jsonl(raw_path, raw_tweets)
                
                # Write filtered tweets
                filtered_path = collection_dir / 'filtered.jsonl'
                TweetStorage._write_jsonl(filtered_path, filtered_tweets)
                
                # Build counts and config summary. When the caller passed in
                # the rich filter_counts from apply_collection_filters, merge
                # them in so the metadata records *why* tweets were dropped.
                # We always overwrite raw/filtered with the actual stored
                # lengths (post-truncation) so those numbers stay authoritative
                # even if the upstream counters drift.
                counts: Dict[str, Any] = dict(filter_counts) if filter_counts else {}
                counts['raw'] = len(raw_tweets)
                counts['filtered'] = len(filtered_tweets)
                config_summary = TweetStorage._build_config_summary(config)
                
                # Write metadata
                metadata = {
                    'id': collection_id,
                    'created_at': created_at,
                    'config': config,
                    'counts': counts,
                    'config_summary': config_summary,
                    'truncated': truncated,  # Flag if tweets were truncated due to limits
                    'limits': {
                        'max_tweets_per_collection': MAX_TWEETS_PER_COLLECTION,
                        'max_collections_per_project': MAX_COLLECTIONS_PER_PROJECT
                    }
                }
                metadata_path = collection_dir / 'metadata.json'
                atomic_json_write(metadata_path, metadata)
                
                # Update index. FIFO-prune oldest collections first so we stay
                # under the cap (done here, inside the lock, so check+prune+save
                # are atomic — no TOCTOU). A busy project never dead-ends.
                pruned_ids = TweetStorage._prune_oldest_collections(project_key, index, protected_ids)
                index['collections'].append({
                    'id': collection_id,
                    'created_at': created_at,
                    'counts': counts,
                    'config_summary': config_summary
                })
                # Only promote this collection to "active" when asked to.
                # Background finalizes (e.g. a streaming session ending while the
                # user is viewing another collection) pass set_active=False so
                # they don't silently switch what the user sees. We still
                # activate when nothing is active yet, so a project's first
                # collection always shows up.
                if set_active or not index.get('active_collection_id'):
                    index['active_collection_id'] = collection_id
                TweetStorage._save_index(project_key, index)
                # Failure before this durable registry write leaves all prior
                # collections intact. Only a committed replacement may prune.
                TweetStorage._delete_pruned_collections(project_key, pruned_ids)
                
                # Update manifest
                TweetStorage._update_manifest(project_key, collection_id, counts,
                                             config_summary, created_at, config,
                                             active_collection_id=index['active_collection_id'])
                
                logger.info(f"Saved collection {collection_id} for project {project_key}: "
                           f"{counts['raw']} raw, {counts['filtered']} filtered tweets")
                
                return collection_id
                
            except Exception as e:
                logger.error(f"Failed to save collection: {e}")
                # Clean up partial data if any
                try:
                    collection_dir = collections_dir / collection_id
                    if collection_dir.exists():
                        import shutil
                        shutil.rmtree(collection_dir)
                except Exception:
                    pass
                raise Exception(f"Failed to save tweet collection: {e}")
    
    @staticmethod
    @retention_guard(read_kind='tweet_collection',artifact_arg='collection_id')
    def get_collection_tweets(project_key: str, collection_id: str, 
                             tweet_type: str = 'filtered') -> List[Dict[str, Any]]:
        """
        Load all tweets from a specific collection.
        
        For large collections, consider using get_collection_tweets_paginated instead.
        
        Args:
            project_key: The project identifier
            collection_id: The collection to load from
            tweet_type: 'raw' or 'filtered' (default: 'filtered')
            
        Returns:
            List of tweet dictionaries
        """
        if tweet_type not in ('raw', 'filtered'):
            tweet_type = 'filtered'

        TweetStorage._validate_collection_id(collection_id)
        if not (get_project_dir(project_key)/'manifest.json').is_file():
            return []
        collections_dir = TweetStorage._get_collections_dir(project_key)
        collection_dir = collections_dir / collection_id

        if not collection_dir.exists():
            logger.warning(f"Collection {collection_id} not found for project {project_key}")
            return []

        file_path = collection_dir / f'{tweet_type}.jsonl'
        return TweetStorage._read_jsonl(file_path)
    
    @staticmethod
    @retention_guard(read_kind='tweet_collection',artifact_arg='collection_id')
    def get_collection_tweets_paginated(project_key: str, collection_id: str,
                                        tweet_type: str = 'filtered',
                                        page: int = 1, per_page: int = 100) -> Dict[str, Any]:
        """
        Load tweets from a specific collection with pagination.
        
        Memory efficient for large collections.
        
        Args:
            project_key: The project identifier
            collection_id: The collection to load from
            tweet_type: 'raw' or 'filtered' (default: 'filtered')
            page: Page number (1-indexed)
            per_page: Number of tweets per page (max 500)
            
        Returns:
            Dictionary with tweets and pagination info
        """
        if tweet_type not in ('raw', 'filtered'):
            tweet_type = 'filtered'

        TweetStorage._validate_collection_id(collection_id)

        # Enforce maximum per_page
        per_page = min(per_page, 500)
        page = max(page, 1)

        collections_dir = get_project_dir(project_key)/'tweets'/'collections'
        collection_dir = collections_dir / collection_id

        if not collection_dir.exists():
            logger.warning(f"Collection {collection_id} not found for project {project_key}")
            return {
                'tweets': [],
                'pagination': {
                    'page': page,
                    'per_page': per_page,
                    'total': 0,
                    'total_pages': 0,
                    'has_next': False,
                    'has_prev': False
                }
            }
        
        file_path = collection_dir / f'{tweet_type}.jsonl'
        skip = (page - 1) * per_page
        tweets, total = TweetStorage._read_jsonl_paginated(file_path, skip, per_page)
        
        import math
        total_pages = math.ceil(total / per_page) if total > 0 else 0
        
        return {
            'tweets': tweets,
            'pagination': {
                'page': page,
                'per_page': per_page,
                'total': total,
                'total_pages': total_pages,
                'has_next': page < total_pages,
                'has_prev': page > 1
            }
        }
    
    @staticmethod
    def get_active_collection(project_key: str) -> Optional[str]:
        """
        Get the currently active collection ID.
        
        Returns:
            The active collection_id, or None if no collections exist
        """
        # Don't materialize storage dirs for a nonexistent/typo'd project on a
        # read (the index helpers mkdir as a side effect).
        if not (get_project_dir(project_key) / 'tweets').exists():
            return None
        index = TweetStorage._load_index(project_key)
        return index.get('active_collection_id')
    
    @staticmethod
    @retention_guard
    def set_active_collection(project_key: str, collection_id: str) -> bool:
        """
        Set which collection is active for display.
        
        Args:
            project_key: The project identifier
            collection_id: The collection to make active
            
        Returns:
            True if successful, False if collection doesn't exist
        """
        TweetStorage._validate_collection_id(collection_id)
        project_dir = get_project_dir(project_key)

        # Use file lock for concurrent write protection
        with file_lock(project_dir):
            index = TweetStorage._load_index(project_key)

            # Verify collection exists
            collection_ids = [c.get('id') for c in index.get('collections', [])]
            if collection_id not in collection_ids:
                logger.warning(f"Collection {collection_id} not found in project {project_key}")
                return False
            
            index['active_collection_id'] = collection_id
            TweetStorage._save_index(project_key, index)
            
            # Also update manifest (atomic write to prevent corruption)
            try:
                manifest_path = project_dir / 'manifest.json'
                if manifest_path.exists():
                    with open(manifest_path, 'r') as f:
                        manifest = json.load(f)
                    manifest['active_collection_id'] = collection_id
                    manifest['updated_at'] = datetime.now(timezone.utc).isoformat()
                    atomic_json_write(manifest_path, manifest)
            except Exception as e:
                logger.error(f"Failed to update manifest active collection: {e}")
        
        logger.info(f"Set active collection to {collection_id} for project {project_key}")
        return True
    
    @staticmethod
    def list_collections(project_key: str) -> List[Dict[str, Any]]:
        """
        List all collections for a project with metadata.
        
        Returns:
            List of collection metadata dictionaries, newest first
        """
        # Don't materialize storage dirs for a nonexistent/typo'd project on a
        # read (the index helpers mkdir as a side effect).
        if not (get_project_dir(project_key) / 'tweets').exists():
            return []
        index = TweetStorage._load_index(project_key)
        collections = index.get('collections', [])
        
        # Sort by created_at descending (newest first)
        collections.sort(key=lambda c: c.get('created_at', ''), reverse=True)
        
        # Add is_active flag
        active_id = index.get('active_collection_id')
        for collection in collections:
            collection['is_active'] = collection.get('id') == active_id
        
        return collections
    
    @staticmethod
    @retention_guard(read_kind='tweet_collection',artifact_arg='collection_id',result_key='id')
    def get_collection_metadata(project_key: str, collection_id: str) -> Optional[Dict[str, Any]]:
        """
        Get detailed metadata for a specific collection.
        
        Returns:
            The metadata dictionary, or None if not found
        """
        TweetStorage._validate_collection_id(collection_id)
        if not (get_project_dir(project_key)/'manifest.json').is_file():
            return None
        collections_dir = TweetStorage._get_collections_dir(project_key)
        metadata_path = collections_dir / collection_id / 'metadata.json'

        if not metadata_path.exists():
            return None

        try:
            with open(metadata_path, 'r') as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError) as e:
            logger.warning(f"Failed to read metadata for {collection_id}: {e}")
            return None
    
    # ==================== INCREMENTAL SAVE METHODS ====================
    # These methods support saving tweets during collection to prevent data loss
    
    @staticmethod
    def _get_in_progress_dir(project_key: str, job_id: str, create: bool = False) -> Path:
        """Get the in-progress collection directory path for a job."""
        validate_job_id(job_id)
        tweets_dir = get_project_dir(project_key) / 'tweets'
        in_progress_dir = tweets_dir / 'in_progress' / job_id
        if create:
            in_progress_dir.mkdir(parents=True, exist_ok=True)
        return in_progress_dir
    
    @staticmethod
    def start_incremental_collection(project_key: str, job_id: str, config: Dict[str, Any]) -> str:
        """
        Start an incremental collection session.
        Creates the in-progress directory and saves initial metadata.
        
        Args:
            project_key: The project identifier
            job_id: The job ID for this collection
            config: The collection configuration
            
        Returns:
            The in-progress directory path as string
        """
        project_dir = get_project_dir(project_key)
        if not (project_dir / 'manifest.json').is_file():
            raise FileNotFoundError('Project not found')
        with file_lock(project_dir):
            if not (project_dir / 'manifest.json').is_file():
                raise FileNotFoundError('Project not found')
            in_progress_dir = TweetStorage._get_in_progress_dir(project_key, job_id)
            if in_progress_dir.exists():
                raise ValueError(f'Incremental collection {job_id} already exists')
            in_progress_dir.mkdir(parents=True)
            (in_progress_dir / 'raw.jsonl').touch()
            metadata = {
                'job_id': job_id,
                'project_key': project_key,
                'config': config,
                'started_at': _utcnow_iso(),
                'status': 'in_progress',
                'tweets_saved': 0,
            }
            atomic_json_write(in_progress_dir / 'metadata.json', metadata)
        
        logger.info(f"Started incremental collection {job_id} for project {project_key}")
        return str(in_progress_dir)
    
    @staticmethod
    def append_tweets_incremental(project_key: str, job_id: str, tweets: List[Dict[str, Any]]) -> int:
        """
        Append tweets to an in-progress collection.
        Thread-safe with file locking.
        
        Args:
            project_key: The project identifier
            job_id: The job ID for this collection
            tweets: List of tweets to append
            
        Returns:
            Total number of tweets saved so far
        """
        if not tweets:
            return 0
        
        in_progress_dir = TweetStorage._get_in_progress_dir(project_key, job_id)
        raw_path = in_progress_dir / 'raw.jsonl'
        metadata_path = in_progress_dir / 'metadata.json'
        
        project_dir = get_project_dir(project_key)
        if not project_dir.exists():
            return 0
        with file_lock(project_dir):
            if not in_progress_dir.is_dir():
                return 0
            # Cap in-progress growth: enforce the per-collection tweet cap here so
            # a long stream / high-volume run can't grow raw.jsonl unboundedly
            # (finalize truncates to the same cap anyway). Uses the cached counter;
            # only rescans the file when metadata is missing/corrupt.
            _meta = {}
            if metadata_path.exists():
                try:
                    with open(metadata_path, 'r') as _mf:
                        _meta = json.load(_mf)
                except (json.JSONDecodeError, IOError):
                    _meta = {}
            _existing = _meta.get('tweets_saved')
            if not (isinstance(_existing, int) and _existing >= 0):
                _existing = TweetStorage._count_jsonl_lines(raw_path)
            if _meta.get('status', 'in_progress') != 'in_progress':
                return _existing
            if _existing >= MAX_TWEETS_PER_COLLECTION:
                _meta['truncated'] = True
                atomic_json_write(metadata_path, _meta)
                logger.warning(
                    f"In-progress collection {job_id} reached the "
                    f"{MAX_TWEETS_PER_COLLECTION}-tweet cap; dropping {len(tweets)} further tweet(s)."
                )
                return _existing
            clipped = len(tweets) > MAX_TWEETS_PER_COLLECTION - _existing
            tweets = tweets[:MAX_TWEETS_PER_COLLECTION - _existing]

            # Append tweets to JSONL
            with open(raw_path, 'a', encoding='utf-8') as f:
                for tweet in tweets:
                    f.write(json.dumps(tweet, ensure_ascii=False) + '\n')
            
            # Update metadata without rescanning the full JSONL each batch.
            metadata = {}
            if metadata_path.exists():
                try:
                    with open(metadata_path, 'r') as f:
                        metadata = json.load(f)
                except (json.JSONDecodeError, IOError):
                    metadata = {}

            previous_saved = metadata.get('tweets_saved')
            if isinstance(previous_saved, int) and previous_saved >= 0:
                total_saved = previous_saved + len(tweets)
            else:
                # Fallback for missing/corrupt metadata.
                total_saved = TweetStorage._count_jsonl_lines(raw_path)
            
            metadata['tweets_saved'] = total_saved
            if clipped:
                metadata['truncated'] = True
            metadata['last_updated'] = _utcnow_iso()

            atomic_json_write(metadata_path, metadata)
        
        logger.debug(f"Incremental save: {len(tweets)} tweets appended, {total_saved} total for job {job_id}")
        return total_saved
    
    @staticmethod
    def finalize_incremental_collection(project_key: str, job_id: str,
                                        filtered_tweets: List[Dict[str, Any]],
                                        config: Dict[str, Any],
                                        filter_counts: Optional[Dict[str, int]] = None,
                                        set_active: bool = True) -> str:
        """
        Finalize an in-progress collection into a permanent collection.
        Moves data from in_progress to collections directory.

        Args:
            project_key: The project identifier
            job_id: The job ID for this collection
            filtered_tweets: The filtered tweets (post-processed)
            config: The collection configuration
            filter_counts: Optional rich filter counters from
                apply_collection_filters; forwarded to save_collection so the
                metadata records which filter dropped each tweet.

        Returns:
            The final collection_id
        """
        import shutil

        in_progress_dir = TweetStorage._get_in_progress_dir(project_key, job_id)

        project_dir = get_project_dir(project_key)
        with file_lock(project_dir):
            if not in_progress_dir.exists():
                raise ValueError(f"No in-progress collection found for job {job_id}")
            metadata_path = in_progress_dir / 'metadata.json'
            metadata = json.loads(metadata_path.read_text())
            if metadata.get('status', 'in_progress') != 'in_progress':
                raise ValueError(f'Collection {job_id} is already finalizing')
            # Freeze the authoritative raw snapshot before releasing the lock.
            # Late callbacks must not append records that will then be deleted.
            raw_tweets = TweetStorage._read_jsonl(in_progress_dir / 'raw.jsonl')
            metadata['status'] = 'finalizing'
            atomic_json_write(metadata_path, metadata)
        try:
            collection_id = TweetStorage.save_collection(
                project_key, raw_tweets, filtered_tweets, config,
                filter_counts=filter_counts, set_active=set_active,
                was_truncated=bool(metadata.get('truncated')),
            )
        except Exception:
            with file_lock(project_dir):
                if in_progress_dir.exists():
                    metadata['status'] = 'in_progress'
                    atomic_json_write(metadata_path, metadata)
            raise
        
        # Clean up in-progress directory under the project lock so a stray late
        # append (append_tweets_incremental holds file_lock) can't race the
        # rmtree and resurrect the dir. save_collection above already released
        # its own file_lock, so this is a fresh, non-nested acquisition.
        try:
            project_dir = get_project_dir(project_key)
            with file_lock(project_dir):
                if in_progress_dir.exists():
                    shutil.rmtree(in_progress_dir)
            logger.info(f"Finalized incremental collection {job_id} -> {collection_id}")
        except Exception as e:
            logger.warning(f"Failed to clean up in-progress directory: {e}")
        
        return collection_id
    
    @staticmethod
    def get_in_progress_tweets(project_key: str, job_id: str) -> List[Dict[str, Any]]:
        """
        Get tweets from an in-progress collection (for recovery).
        
        Args:
            project_key: The project identifier
            job_id: The job ID for this collection
            
        Returns:
            List of tweets saved so far, or empty list if not found
        """
        in_progress_dir = TweetStorage._get_in_progress_dir(project_key, job_id)
        raw_path = in_progress_dir / 'raw.jsonl'

        if not raw_path.exists():
            return []

        # Read under the same project lock append_tweets_incremental holds while
        # writing raw.jsonl, so a concurrent incremental write can't expose a
        # torn final line to this recovery read.
        project_dir = get_project_dir(project_key)
        with file_lock(project_dir):
            return TweetStorage._read_jsonl(raw_path)
    
    @staticmethod
    def cleanup_in_progress(project_key: str, job_id: str):
        """
        Clean up an in-progress collection (e.g., after failed/cancelled job).
        
        Args:
            project_key: The project identifier
            job_id: The job ID to clean up
        """
        import shutil
        
        in_progress_dir = TweetStorage._get_in_progress_dir(project_key, job_id)

        project_dir = get_project_dir(project_key)
        if project_dir.exists():
            try:
                with file_lock(project_dir):
                    if not in_progress_dir.exists():
                        return
                    shutil.rmtree(in_progress_dir)
                logger.info(f"Cleaned up in-progress collection for job {job_id}")
            except Exception as e:
                logger.warning(f"Failed to clean up in-progress collection: {e}")

    @staticmethod
    def reap_in_progress(project_key: str) -> int:
        """Mark interrupted sessions for explicit recovery; never discard evidence."""
        project_dir=get_project_dir(project_key)
        base=project_dir/'tweets'/'in_progress'
        if not base.is_dir():
            return 0
        marked=0
        with file_lock(project_dir):
            for job_dir in base.iterdir():
                if not job_dir.is_dir() or not (job_dir/'raw.jsonl').is_file():
                    continue
                metadata_path=job_dir/'metadata.json'
                try:
                    metadata=json.loads(metadata_path.read_text()) if metadata_path.is_file() else {}
                except (OSError,json.JSONDecodeError):
                    metadata={}
                if metadata.get('status')=='interrupted':
                    continue
                metadata.update(job_id=job_dir.name,status='interrupted',interrupted_at=_utcnow_iso(),
                                recovery_message='Raw evidence preserved after a process interruption')
                atomic_json_write(metadata_path,metadata)
                marked+=1
        return marked

    @staticmethod
    def reap_stale_temp_files(project_key: str) -> int:
        """Remove leftover atomic-write temp files ('.*.tmp' from
        tempfile.mkstemp) orphaned when a process was killed between mkstemp and
        os.replace. Safe: real data files never start with '.' and end in
        '.tmp'. Returns the number removed."""
        project_dir = get_project_dir(project_key)
        removed = 0
        try:
            for tmp in project_dir.glob('**/.*.tmp'):
                try:
                    tmp.unlink()
                    removed += 1
                except OSError:
                    pass
        except OSError:
            pass
        if removed:
            logger.info(f"Reaped {removed} stale temp file(s) for project {project_key}")
        return removed
