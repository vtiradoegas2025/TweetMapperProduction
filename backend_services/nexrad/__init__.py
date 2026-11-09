"""
Archived NEXRAD Level II post-event radar lookup.

Anonymous, read-only access to the NOAA Open Data NEXRAD Level II archive on AWS
S3, plus a WSR-88D site catalog and a field catalog. The heavy renderer
(``render.py``, which imports pyart/matplotlib) is intentionally NOT re-exported
here so the route/service layer can use the client/sites/fields without paying
the radar-stack import cost. See ``docs/DATPLAN_AUDIT.md``.
"""
from .client import NEXRADArchiveClient, RadarVolume, DEFAULT_S3_BASE, ALLOWED_HOSTS
from .fields import ALL_FIELDS, DEFAULT_TILT, FIELD_SPECS, normalize_fields
from .sites import (
    NEXRAD_SITES,
    candidate_icaos,
    is_known_site,
    nearest_sites,
)

__all__ = [
    "NEXRADArchiveClient",
    "RadarVolume",
    "DEFAULT_S3_BASE",
    "ALLOWED_HOSTS",
    "ALL_FIELDS",
    "DEFAULT_TILT",
    "FIELD_SPECS",
    "normalize_fields",
    "NEXRAD_SITES",
    "candidate_icaos",
    "is_known_site",
    "nearest_sites",
]
