"""
Archived NEXRAD Level II S3 client (post-event radar lookup).

Read-only, anonymous client for the NOAA Open Data NEXRAD Level II archive on
AWS S3 (``unidata-nexrad-level2``; the old ``noaa-nexrad-level2`` bucket was
retired 2025-09-01). One Level II volume = all moments needed for tornado
analysis (reflectivity, velocity, spectrum width, ZDR, correlation coefficient,
differential phase) -- verified against the live bucket.

Security mirrors the DAT client (``backend_services/dat_noaa/client.py``):
outbound requests are restricted to an allow-listed host; the bucket key is
SERVER-derived from a validated radar site + clamped UTC window and is never
built from request input. No AWS account/credentials -- anonymous S3 REST.

Object keys (one volume scan, ~4-6 min cadence)::

    YYYY/MM/DD/<SITE>/<SITE><YYYYMMDD>_<HHMMSS>_V06        (>= 2016-06, plain)
    YYYY/MM/DD/<SITE>/<SITE><YYYYMMDD>_<HHMMSS>_V06.gz     (older, gzipped)

We keep only ``_V06`` keys: that is the dual-pol WSR-88D set. It excludes TDWR
(``_V08``), the ``_MDM`` metadata sidecars, and legacy pre-dual-pol formats --
so "site has _V06 volumes in the window" is also our availability test (a TDWR
or an offline research radar simply yields none).
"""
from __future__ import annotations

import gzip
import io
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple
from urllib.parse import urlparse, quote
from xml.etree import ElementTree as ET

import requests

logger = logging.getLogger(__name__)

# Default anonymous S3 REST endpoint for the archive bucket (server-derived).
DEFAULT_S3_BASE = "https://unidata-nexrad-level2.s3.amazonaws.com"
# Only these hosts may ever be contacted (SSRF guard). Override the base via the
# NEXRAD_S3_BASE env var; its host must still resolve into this set.
ALLOWED_HOSTS = frozenset(
    {
        "unidata-nexrad-level2.s3.amazonaws.com",
        # us-east-1 regional alias for the same bucket (some networks resolve it).
        "unidata-nexrad-level2.s3.us-east-1.amazonaws.com",
    }
)

# S3 ListObjectsV2 XML namespace.
_S3_NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"

# Volume-key suffix we ingest (dual-pol WSR-88D Level II).
_V06 = "_V06"
MAX_NEXRAD_COMPRESSED_BYTES = int(os.getenv("MAX_NEXRAD_COMPRESSED_BYTES", str(250 * 1024 * 1024)))
MAX_NEXRAD_DECOMPRESSED_BYTES = int(os.getenv("MAX_NEXRAD_DECOMPRESSED_BYTES", str(750 * 1024 * 1024)))
_DOWNLOAD_CHUNK_BYTES = 1024 * 1024


@dataclass
class RadarVolume:
    """One archived Level II volume: its S3 key, scan time, and raw (decoded)
    bytes ready for ``pyart.io.read_nexrad_archive`` (``.gz`` already inflated)."""

    site: str
    key: str
    data: bytes


def _parse_key_time(key: str) -> Optional[datetime]:
    """Extract the UTC scan time from a Level II key
    (``.../KTLX20240525_230057_V06``)."""
    name = key.rsplit("/", 1)[-1]
    # <SITE><YYYYMMDD>_<HHMMSS>_V06[.gz]
    try:
        stamp = name[4:19]  # YYYYMMDD_HHMMSS
        return datetime.strptime(stamp, "%Y%m%d_%H%M%S").replace(tzinfo=timezone.utc)
    except (ValueError, IndexError):
        return None


@dataclass
class NEXRADArchiveClient:
    """Anonymous read-only client for the NEXRAD Level II S3 archive."""

    base_url: str = field(
        default_factory=lambda: os.getenv("NEXRAD_S3_BASE", DEFAULT_S3_BASE)
    )
    timeout: int = 60
    max_retries: int = 5

    def __post_init__(self) -> None:
        self.base_url = (self.base_url or DEFAULT_S3_BASE).rstrip("/")
        host = (urlparse(self.base_url).hostname or "").lower()
        if host not in ALLOWED_HOSTS:
            raise ValueError(
                f"NEXRAD S3 host '{host}' is not in the allow-list {sorted(ALLOWED_HOSTS)}"
            )
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "TweetMapper-Radar/1.0"})

    # --- low-level GET with retry/backoff (mirrors the DAT client) -----------
    def _get(self, path_or_query: str, *, stream_bytes: bool) -> bytes:
        url = f"{self.base_url}/{path_or_query.lstrip('/')}"
        backoff = 1.0
        for attempt in range(self.max_retries):
            try:
                with self.session.get(url, timeout=self.timeout, stream=stream_bytes) as resp:
                    if resp.status_code in (401, 403):
                        raise RuntimeError(f"NEXRAD S3 forbidden ({resp.status_code})")
                    if resp.status_code == 404:
                        raise FileNotFoundError(f"NEXRAD S3 not found (404): {path_or_query}")
                    if resp.status_code == 429 or 500 <= resp.status_code < 600:
                        if attempt < self.max_retries - 1:
                            time.sleep(backoff)
                            backoff = min(backoff * 2.0, 16.0)
                            continue
                        raise RuntimeError(
                            f"NEXRAD S3 failed after {self.max_retries} retries (status {resp.status_code})"
                        )
                    resp.raise_for_status()
                    if not stream_bytes:
                        return resp.content

                    content_length = resp.headers.get("Content-Length")
                    try:
                        declared_size = int(content_length) if content_length else None
                    except ValueError:
                        declared_size = None
                    if declared_size is not None and declared_size > MAX_NEXRAD_COMPRESSED_BYTES:
                        raise RuntimeError(
                            f"NEXRAD object exceeds compressed size cap ({MAX_NEXRAD_COMPRESSED_BYTES} bytes)"
                        )
                    chunks = []
                    total = 0
                    for chunk in resp.iter_content(chunk_size=_DOWNLOAD_CHUNK_BYTES):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > MAX_NEXRAD_COMPRESSED_BYTES:
                            raise RuntimeError(
                                f"NEXRAD download exceeded compressed size cap ({MAX_NEXRAD_COMPRESSED_BYTES} bytes)"
                            )
                        chunks.append(chunk)
                    return b"".join(chunks)
            except requests.exceptions.RequestException as e:
                if attempt < self.max_retries - 1:
                    time.sleep(backoff)
                    backoff = min(backoff * 2.0, 16.0)
                else:
                    raise RuntimeError(f"NEXRAD S3 request failed after {self.max_retries} retries: {e}")
        raise RuntimeError("NEXRAD S3 request failed: unknown error")

    def _list_prefix(self, prefix: str) -> List[str]:
        """List all object keys under ``prefix`` (handles S3 pagination)."""
        keys: List[str] = []
        token: Optional[str] = None
        while True:
            q = f"?list-type=2&prefix={quote(prefix)}&max-keys=1000"
            if token:
                q += f"&continuation-token={quote(token)}"
            body = self._get(q, stream_bytes=False)
            root = ET.fromstring(body)
            for c in root.iter(f"{_S3_NS}Contents"):
                k = c.find(f"{_S3_NS}Key")
                if k is not None and k.text:
                    keys.append(k.text)
            trunc = root.find(f"{_S3_NS}IsTruncated")
            nxt = root.find(f"{_S3_NS}NextContinuationToken")
            if trunc is not None and trunc.text == "true" and nxt is not None and nxt.text:
                token = nxt.text
                continue
            return keys

    # --- public: list volumes in a window ------------------------------------
    def list_volumes(
        self, site: str, start: datetime, end: datetime
    ) -> List[Tuple[str, datetime]]:
        """Return ``(key, scan_time)`` for every ``_V06`` volume of ``site`` whose
        scan time is within ``[start, end]`` (UTC), sorted by time. Spans day
        prefixes as needed. Empty when the site has no dual-pol archive in the
        window (e.g. a TDWR or an offline research radar)."""
        site = site.upper()
        start = _as_utc(start)
        end = _as_utc(end)
        if end < start:
            start, end = end, start
        out: List[Tuple[str, datetime]] = []
        day = datetime(start.year, start.month, start.day, tzinfo=timezone.utc)
        last = datetime(end.year, end.month, end.day, tzinfo=timezone.utc)
        while day <= last:
            prefix = f"{day.year:04d}/{day.month:02d}/{day.day:02d}/{site}/"
            try:
                keys = self._list_prefix(prefix)
            except FileNotFoundError:
                keys = []
            for k in keys:
                base = k[:-3] if k.endswith(".gz") else k
                if not base.endswith(_V06):
                    continue  # skip TDWR _V08, _MDM, legacy formats
                t = _parse_key_time(k)
                if t is not None and start <= t <= end:
                    out.append((k, t))
            day += timedelta(days=1)
        out.sort(key=lambda kt: kt[1])
        return out

    def count_volumes(self, site: str, start: datetime, end: datetime) -> int:
        """Cheap availability probe: how many ``_V06`` volumes in the window."""
        return len(self.list_volumes(site, start, end))

    # --- public: fetch one volume --------------------------------------------
    def fetch_volume(self, site: str, key: str) -> RadarVolume:
        """Download one volume and return decode-ready bytes. Pre-2016 ``.gz``
        objects are inflated here (a raw gz buffer makes Py-ART raise 'unknown
        compression record' -- verified)."""
        raw = self._get(key, stream_bytes=True)
        if key.endswith(".gz"):
            raw = _gzip_decompress_bounded(raw, MAX_NEXRAD_DECOMPRESSED_BYTES)
        return RadarVolume(site=site.upper(), key=key, data=raw)


def _gzip_decompress_bounded(raw: bytes, max_size: int) -> bytes:
    chunks = []
    total = 0
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gz:
        while True:
            chunk = gz.read(_DOWNLOAD_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            if total > max_size:
                raise RuntimeError(f"NEXRAD gzip output exceeds decompressed size cap ({max_size} bytes)")
            chunks.append(chunk)
    return b"".join(chunks)


def _as_utc(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
