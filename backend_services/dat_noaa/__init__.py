"""
NOAA Damage Assessment Toolkit (DAT) integration.

Read-only client for the public NWS/NOAA DAT ArcGIS REST FeatureServer, used to
ingest surveyed damage points/lines/polygons for a project's event window and
domain. See ``docs/DATPLAN_AUDIT.md`` for the implementation audit.
"""
from .client import (
    DATClient,
    DEFAULT_FEATURESERVER_URL,
    ALL_LAYERS,
    LAYER_POINTS,
    LAYER_LINES,
    LAYER_POLYGONS,
    LAYER_NAMES,
    PAGE_SIZE,
    OBJECTID_FIELD,
    DEFAULT_DATE_FIELD,
    arcgis_timestamp,
    window_clause,
    combine_where,
)

__all__ = [
    "DATClient",
    "DEFAULT_FEATURESERVER_URL",
    "ALL_LAYERS",
    "LAYER_POINTS",
    "LAYER_LINES",
    "LAYER_POLYGONS",
    "LAYER_NAMES",
    "PAGE_SIZE",
    "OBJECTID_FIELD",
    "DEFAULT_DATE_FIELD",
    "arcgis_timestamp",
    "window_clause",
    "combine_where",
]
