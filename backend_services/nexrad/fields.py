"""
NEXRAD field catalog (lightweight — no heavy imports).

Field keys + display metadata shared by the route/service layer (which must NOT
import pyart/matplotlib) and ``render.py`` (which does). The four fields are the
dual-pol moments a warning forecaster uses for tornadoes: reflectivity,
velocity, correlation coefficient (CC), differential reflectivity (ZDR).
"""
from __future__ import annotations

from typing import Any, Dict, Tuple

# UI field key -> render/display spec. ``pyart`` is the Py-ART moment name; the
# colormap names are the NWS/AWIPS-style palettes registered by Py-ART/cmweather
# in matplotlib (without generic matplotlib fallbacks).
FIELD_SPECS: Dict[str, Dict[str, Any]] = {
    "reflectivity": {
        "pyart": "reflectivity",
        "cmap": "NWSRef",
        "vmin": -5.0,
        "vmax": 75.0,
        "label": "Reflectivity",
        "units": "dBZ",
        "nyquist": False,
    },
    "velocity": {
        "pyart": "velocity",
        "cmap": "NWSVel",
        "vmin": -40.0,
        "vmax": 40.0,
        "label": "Base Velocity",
        "units": "m/s",
        # Fixed physical scale across the loop. Nyquist is recorded per frame,
        # never used to silently change what a velocity color means.
        "nyquist": False,
    },
    "cc": {
        "pyart": "cross_correlation_ratio",
        "cmap": "NWS_CC",
        "vmin": 0.2,
        "vmax": 1.05,
        "label": "Correlation Coefficient",
        "units": "",
        "nyquist": False,
    },
    "zdr": {
        "pyart": "differential_reflectivity",
        "cmap": "RefDiff",
        "vmin": -4.0,
        "vmax": 8.0,
        "label": "Differential Reflectivity",
        "units": "dB",
        "nyquist": False,
    },
}

ALL_FIELDS: Tuple[str, ...] = tuple(FIELD_SPECS.keys())
DEFAULT_TILT = 0.5


def normalize_fields(requested: Any) -> list:
    """Validate a requested field list against the catalog, preserving catalog
    order; default to all four when empty/invalid. Unknown keys are dropped so a
    request can never reach the renderer with a bogus moment."""
    if not isinstance(requested, (list, tuple)):
        return list(ALL_FIELDS)
    keep = [f for f in ALL_FIELDS if f in set(str(r) for r in requested)]
    return keep or list(ALL_FIELDS)
