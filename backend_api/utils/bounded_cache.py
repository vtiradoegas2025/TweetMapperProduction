"""
Bounded helper for the in-process TTL caches used by the damage, radar, and
warning services.

Those caches check their TTL only on READ, so entries are never freed on their
own. The radar and warning caches are keyed per (project, window), so a user
scrubbing across many time windows accumulates entries for the whole lifetime
of the long-lived single worker. bounded_cache_put() sweeps expired entries and
enforces a hard max-entry cap (oldest-first eviction) on every write, keeping
memory bounded. Reads keep their existing TTL check unchanged.
"""
import time
from typing import Any, Dict, Optional, Tuple

__all__ = ["bounded_cache_put"]

DEFAULT_MAX_ENTRIES = 256


def bounded_cache_put(
    cache: Dict[str, Tuple[float, Any]],
    key: str,
    value: Any,
    *,
    ttl_seconds: float,
    max_entries: int = DEFAULT_MAX_ENTRIES,
    now: Optional[float] = None,
) -> None:
    """Insert (timestamp, value) for key, then keep the cache bounded.

    1. Sweep entries older than ttl_seconds (read-time TTL alone never frees
       memory).
    2. Insert the new entry stamped with a monotonic timestamp.
    3. If still over max_entries, evict oldest-first until within the cap.

    Safe to call from multiple request threads: individual dict ops are atomic
    under the GIL and every removal uses pop(..., None), so an interleaving at
    worst leaves the cache transiently a couple entries over the cap.
    """
    ts = time.monotonic() if now is None else now
    for expired_key in [
        k for k, (entry_ts, _) in list(cache.items()) if (ts - entry_ts) >= ttl_seconds
    ]:
        cache.pop(expired_key, None)
    cache[key] = (ts, value)
    while len(cache) > max_entries:
        try:
            oldest_key = min(cache, key=lambda k: cache[k][0])
        except ValueError:
            break
        cache.pop(oldest_key, None)
