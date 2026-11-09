"""
NEXRAD Level II -> Leaflet overlay renderer (post-event radar lookup).

Decodes one Level II volume with Py-ART and rasterizes a single
field/tilt/time to a transparent, georeferenced PNG that a Leaflet
``L.imageOverlay`` drops onto the map. Renders in EPSG:3857 (Leaflet's CRS) so
a velocity couplet registers under the tiles instead of stretching at
mid-latitude.

THIS MODULE IS THE ONLY PLACE THE HEAVY RADAR STACK (pyart / matplotlib /
scipy / netCDF4) IS IMPORTED. It is lazy-imported inside the render job so the
rest of the app -- and a deployment with ``RADAR_ENABLED`` off -- never pays the
import cost. ``pyproj`` is already present (geopandas depends on it).

Split cuts (verified live): at the lowest elevation the WSR-88D runs a
surveillance sweep (Z/ZDR/CC, no usable velocity) and a Doppler sweep (V/SW) as
SEPARATE sweeps at the same ~0.5 fixed angle. So sweeps are chosen by
(fixed_angle near the target tilt) AND (the field actually present/unmasked),
never by a fixed index.
"""
from __future__ import annotations

import logging
import os
from datetime import timezone
from typing import Any, Dict, Optional, Tuple

from backend_services.nexrad.fields import DEFAULT_TILT, FIELD_SPECS

logger = logging.getLogger(__name__)

# (xmin, ymin, xmax, ymax) in EPSG:4326 -> west, south, east, north.
BBox4326 = Tuple[float, float, float, float]

# Largest PNG side, px. Keeps frames small and uniform; the bbox aspect sets the
# other side.
MAX_RENDER_PX = 1000
QUALITY_PIXELS = {"preview": 1000, "analysis": 4096, "maximum": 8192}
# Number of discrete color steps. Radar displays are stepped (not continuous);
# quantizing matches NWS convention AND cuts PNG size dramatically (far fewer
# distinct colors to encode).
COLOR_LEVELS = 24
HD_COLOR_LEVELS = 256
# Dealias base velocity by default: NEXRAD Doppler velocity folds past
# +/-Nyquist, so a strong outbound gate can wrap to look strongly inbound,
# faking or hiding a couplet. Region-based dealiasing unfolds it into a
# continuous field. Set RADAR_DEALIAS_VELOCITY=false to render raw velocity.
DEALIAS_VELOCITY = os.getenv("RADAR_DEALIAS_VELOCITY", "true").lower() in ("1", "true", "yes", "on")


def _radar_cmap(name: str):
    import matplotlib.pyplot as plt

    try:
        import cmweather  # noqa: F401  Registers NWS radar colormaps.
    except Exception as exc:
        raise RuntimeError("cmweather is required for NWS radar colormaps") from exc

    try:
        return plt.get_cmap(name)
    except Exception as exc:
        raise RuntimeError(f"Required NWS radar colormap is unavailable: {name}") from exc


def _pad_bbox(bbox: BBox4326, frac: float) -> BBox4326:
    """Pad a 4326 bbox by ``frac`` of its span on each side (for radar context
    around the domain)."""
    w, s, e, n = bbox
    dx = (e - w) * frac
    dy = (n - s) * frac
    return (w - dx, s - dy, e + dx, n + dy)


def decode_volume(data: bytes):
    """Decode raw Level II bytes into a Py-ART ``Radar`` (lazy heavy import)."""
    import io
    import pyart  # noqa: WPS433 (intentional lazy import)

    return pyart.io.read_nexrad_archive(io.BytesIO(data))


def pick_sweep(radar, pyart_field: str, target_tilt: float = DEFAULT_TILT, tol: float = 0.35) -> Optional[int]:
    """Choose the sweep for ``pyart_field`` nearest ``target_tilt`` that actually
    carries finite field data (handles split cuts). Coverage breaks equal-angle
    ties. A distant sweep is recorded as a fallback in frame metadata. Returns
    None if no usable sweep carries the field."""
    import numpy as np

    if pyart_field not in radar.fields:
        return None
    angles = radar.fixed_angle["data"]
    data = radar.fields[pyart_field]["data"]
    best: Optional[int] = None
    best_score = None
    for s in range(radar.nsweeps):
        sl = radar.get_slice(s)
        valid = int(np.ma.masked_invalid(data[sl]).count())
        if valid == 0:
            continue
        distance = abs(float(angles[s]) - target_tilt)
        score = (distance <= tol, -distance, valid)
        if best_score is None or score > best_score:
            best_score = score
            best = s
    return best


def _dealias_velocity_sweep(radar, sweep: int):
    """Return a single-sweep radar whose ``velocity`` field is region-based
    dealiased, plus applied/fallback metadata. Falls back to raw explicitly."""
    import pyart

    sub = radar
    try:
        sub = radar.extract_sweeps([sweep])
        try:
            ny = float(radar.get_nyquist_vel(sweep, check_uniform=False))
        except Exception:
            ny = None
        corrected = pyart.correct.dealias_region_based(
            sub, vel_field="velocity", nyquist_vel=ny, keep_original=False
        )
        sub.add_field("velocity", corrected, replace_existing=True)
        return sub, True, None
    except Exception as e:  # pragma: no cover - depends on the volume
        logger.warning("velocity dealias failed (%s); rendering raw velocity", e)
        return sub, False, "Velocity dealiasing failed; raw velocity is shown"


def color_scale(field_key: str, *, vmin=None, vmax=None, quality="preview"):
    """One stepped physical-value normalization for both image and legend."""
    import numpy as np
    from matplotlib.colors import BoundaryNorm
    spec = FIELD_SPECS[field_key]
    if quality not in QUALITY_PIXELS:
        raise ValueError('quality must be preview, analysis or maximum')
    lo = spec['vmin'] if vmin is None else float(vmin)
    hi = spec['vmax'] if vmax is None else float(vmax)
    if not np.isfinite(lo) or not np.isfinite(hi) or lo >= hi:
        raise ValueError('Invalid radar color scale')
    cmap = _radar_cmap(spec['cmap'])
    bins = COLOR_LEVELS if quality == 'preview' else HD_COLOR_LEVELS
    if quality != 'preview':
        cmap = cmap.resampled(bins)
    levels = np.linspace(lo, hi, bins + 1)
    return cmap, BoundaryNorm(levels, ncolors=cmap.N, clip=False), levels


def _native_spacing(radar, sweep):
    """Measured spacing; unknown metadata stays unknown rather than invented."""
    import numpy as np

    def median_positive(values):
        values = np.asarray(values, dtype=float)
        values = values[np.isfinite(values) & (values > 0)]
        return float(np.median(values)) if values.size else None

    try:
        gates = median_positive(np.diff(radar.range['data']))
    except (AttributeError, KeyError, TypeError, ValueError):
        gates = None
    try:
        angles = np.asarray(radar.azimuth['data'][radar.get_slice(sweep)], dtype=float)
        rays = median_positive(np.abs((np.diff(angles) + 180) % 360 - 180))
    except (AttributeError, KeyError, TypeError, ValueError):
        rays = None
    return gates, rays


def native_range_edge(radar):
    """Outermost native gate edge in meters, or unknown for old metadata."""
    import numpy as np
    try:
        ranges = np.asarray(radar.range['data'], dtype=float)
        finite = ranges[np.isfinite(ranges) & (ranges >= 0)]
        maximum = float(finite.max())
        if maximum <= 0:
            return None, None
        spacing, _ = _native_spacing(radar, 0)
        return maximum, maximum + (spacing or 0) / 2
    except (AttributeError, KeyError, TypeError, ValueError):
        return None, None


def station_rendering(radar, bbox: BBox4326, *, pad_frac=0.2, quality="preview"):
    """One fixed full-station envelope for every field and frame in a loop.

    The source gate range is a slant range. A geodesic envelope with a small
    safety margin conservatively encloses its ground footprint at all tilts;
    it does not infer a smaller footprint from reflectivity masks or storm cells.
    """
    import numpy as np
    from pyproj import Geod

    if quality not in QUALITY_PIXELS:
        raise ValueError('quality must be preview, analysis or maximum')
    padded = _pad_bbox(bbox, pad_frac)
    summary = {'extent_basis': 'padded_domain', 'padded_domain_bbox': list(padded),
               'render_bbox': list(padded), 'extent_cropped': False,
               'gate_rendering': 'native_polar_gate_edges', 'spatial_interpolation': 'none',
               'color_bins': COLOR_LEVELS if quality == 'preview' else HD_COLOR_LEVELS}
    if quality == 'preview':
        return summary
    try:
        latitude = float(radar.latitude['data'][0])
        longitude = float(radar.longitude['data'][0])
        if not np.isfinite(latitude) or not np.isfinite(longitude) or abs(latitude) > 85 or abs(longitude) > 180:
            raise ValueError()
    except (AttributeError, KeyError, TypeError, ValueError, IndexError):
        raise ValueError('Radar station coordinates are unavailable for high-definition coverage') from None
    maximum, native_edge = native_range_edge(radar)
    source = 'radar.range'
    if native_edge is None:
        native_edge, source = 480000., 'conservative_wsr88d_fallback'
    margin = max(1000., native_edge * .01)
    # Keep the same envelope safe when a later VCP has a longer range grid
    # than the first volume. Unexpected later ranges beyond it fail explicitly.
    radius = max(480000., native_edge + margin)
    azimuth = np.linspace(0., 360., 721)
    lon, lat, _ = Geod(ellps='WGS84').fwd(np.full(azimuth.shape, longitude), np.full(azimuth.shape, latitude),
                                        azimuth, np.full(azimuth.shape, radius))
    coverage = [float(lon.min()), float(lat.min()), float(lon.max()), float(lat.max())]
    west, south, east, north = max(padded[0], coverage[0]), max(padded[1], coverage[1]), min(padded[2], coverage[2]), min(padded[3], coverage[3])
    if west >= east or south >= north:
        raise ValueError('The project domain does not intersect this radar station\'s full coverage')
    summary.update(extent_basis='padded_domain_intersection_full_station_coverage',
                   station_center={'latitude': latitude, 'longitude': longitude}, native_max_range_m=maximum,
                   native_range_source=source, coverage_radius_m=radius, coverage_safety_margin_m=radius - native_edge,
                   coverage_floor_m=480000.,
                   station_coverage_bbox=coverage, render_bbox=[west, south, east, north],
                   extent_cropped=not np.allclose([west, south, east, north], padded, rtol=0, atol=1e-9))
    return summary


def _sweep_acquisition_times(radar, sweep):
    """Actual chosen-ray interval, separate from the source volume start time."""
    import numpy as np
    from netCDF4 import num2date

    try:
        source = radar.time
        values = np.ma.masked_invalid(source['data'][radar.get_slice(sweep)]).compressed()
        if not values.size:
            return None, None
        converted = num2date([float(values.min()), float(values.max())], source['units'],
                            calendar=source.get('calendar', 'standard'),
                            only_use_cftime_datetimes=False, only_use_python_datetimes=True)
        return tuple(value.replace(tzinfo=timezone.utc).isoformat().replace('+00:00', 'Z')
                     for value in converted)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        # Old/synthetic archives can omit valid CF time metadata. Do not label
        # a sweep with the volume-start time as though it were measured then.
        return None, None


def render_field(
    radar,
    field_key: str,
    bbox: BBox4326,
    out_path: str,
    *,
    tilt: float = DEFAULT_TILT,
    pad_frac: float = 0.2,
    quality: str = "preview",
    render_bbox: Optional[BBox4326] = None,
) -> Optional[Dict[str, Any]]:
    """Render one field/tilt of a decoded volume to a transparent PNG clipped to
    the (padded) domain bbox, in EPSG:3857. Returns frame metadata
    (``bounds`` = the 4326 [[S,W],[N,E]] for L.imageOverlay) or None if the field
    isn't in this volume."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from pyproj import Transformer

    spec = FIELD_SPECS[field_key]
    if quality not in QUALITY_PIXELS:
        raise ValueError('quality must be preview, analysis or maximum')
    sweep = pick_sweep(radar, spec["pyart"], tilt)
    if sweep is None:
        return None
    native_data = np.ma.masked_invalid(radar.fields[spec['pyart']]['data'][radar.get_slice(sweep)])
    native_minimum = float(native_data.min()) if native_data.count() else None
    native_maximum = float(native_data.max()) if native_data.count() else None

    # Velocity is dealiased so the loop shows a continuous field instead of fold
    # speckle; other fields render straight from the chosen sweep.
    mode, reason = "raw", None
    if field_key == "velocity" and DEALIAS_VELOCITY:
        work, applied, reason = _dealias_velocity_sweep(radar, sweep)
        work_sweep = sweep if work is radar else 0
        mode = 'dealiased' if applied else 'raw_fallback'
    else:
        work, work_sweep = radar, sweep

    data = np.ma.masked_invalid(work.fields[spec["pyart"]]["data"][work.get_slice(work_sweep)])

    # Interpolate the polar ray/range boundaries before projecting. Asking
    # pcolormesh to infer boundaries from a nonmonotonic projected center grid
    # can distort gates, particularly across the north/360-degree seam.
    from pyart.core.transforms import cartesian_to_geographic
    edge_x, edge_y, _ = work.get_gate_x_y_z(work_sweep, edges=True)
    projection = work.projection
    if isinstance(projection, dict):
        projection = projection.copy()
        if projection.pop('_include_lon_0_lat_0', False):
            projection['lon_0'] = work.longitude['data'][0]
            projection['lat_0'] = work.latitude['data'][0]
    lon, lat = cartesian_to_geographic(edge_x, edge_y, projection)

    tx = Transformer.from_crs(4326, 3857, always_xy=True)
    gx, gy = tx.transform(lon, lat)

    if render_bbox is None:
        render_bbox = tuple(station_rendering(radar, bbox, pad_frac=pad_frac, quality=quality)['render_bbox'])
    pw, ps, pe, pn = render_bbox
    if not all(np.isfinite(value) for value in render_bbox) or pw >= pe or ps >= pn:
        raise ValueError('Invalid radar rendering extent')
    xmin, ymin = tx.transform(pw, ps)
    xmax, ymax = tx.transform(pe, pn)

    # Keep the physical scale constant across times/Nyquist changes. Values
    # outside the displayed scale use the endpoint colors/legend extensions.
    vmin, vmax = spec["vmin"], spec["vmax"]
    nyquist = None
    if field_key == 'velocity':
        try:
            ny = float(radar.get_nyquist_vel(sweep, check_uniform=False))
            if np.isfinite(ny) and ny > 0:
                nyquist = ny
        except Exception:
            pass

    # figure sized to the 3857 bbox aspect so pixels stay square under Leaflet
    aspect = max(1e-9, (xmax - xmin)) / max(1e-9, (ymax - ymin))
    max_px = QUALITY_PIXELS[quality]
    if aspect >= 1:
        w_px, h_px = max_px, max(1, int(round(max_px / aspect)))
    else:
        w_px, h_px = max(1, int(round(max_px * aspect))), max_px
    dpi = 100
    fig = plt.figure(figsize=(w_px / dpi, h_px / dpi), dpi=dpi)
    w_px, h_px = fig.canvas.get_width_height()
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_axis_off()
    ax.set_xlim(xmin, xmax)
    ax.set_ylim(ymin, ymax)
    try:
        cmap, norm, levels = color_scale(field_key, vmin=vmin, vmax=vmax, quality=quality)
        ax.pcolormesh(gx, gy, data, cmap=cmap, norm=norm, shading="flat", antialiased=False, edgecolors='none')
        fig.savefig(out_path, transparent=True, dpi=dpi,
                    pil_kwargs={"optimize": quality == 'preview', 'compress_level': 6})
    finally:
        plt.close(fig)
        if quality != 'preview':
            # An 8K Agg RGBA canvas alone is 268MB. Break figure cycles and free
            # that buffer before another moment/frame allocates its canvas.
            import gc
            fig.clear()
            del ax, fig
            gc.collect()

    sweep_start, sweep_end = _sweep_acquisition_times(radar, sweep)
    gate_spacing, ray_spacing = _native_spacing(radar, sweep)
    projected_pixels = {'x': (xmax - xmin) / w_px, 'y': (ymax - ymin) / h_px}
    try:
        station_latitude = float(radar.latitude['data'][0])
        correction = float(np.cos(np.radians(station_latitude)))
        ground_pixels = {axis: value * correction for axis, value in projected_pixels.items()} if np.isfinite(correction) else None
    except (AttributeError, KeyError, TypeError, ValueError, IndexError):
        ground_pixels = None
    return {
        "field": field_key,
        "tilt": round(float(radar.fixed_angle["data"][sweep]), 2),
        "bounds": [[ps, pw], [pn, pe]],  # Leaflet [[S,W],[N,E]] (4326)
        "vmin": round(float(vmin), 3),
        "vmax": round(float(vmax), 3),
        "units": spec["units"],
        "label": spec["label"],
        "color_levels": levels.tolist(),
        'render_bbox': list(render_bbox),
        "processing": {
            "mode": mode,
            "requested_tilt": float(tilt),
            "actual_tilt": round(float(radar.fixed_angle["data"][sweep]), 2),
            "tilt_fallback": abs(float(radar.fixed_angle["data"][sweep]) - float(tilt)) > 0.35,
            "nyquist_mps": nyquist,
            "sweep_start_time": sweep_start,
            "sweep_end_time": sweep_end,
            "fallback_reason": reason,
            'native_gate_spacing_m': gate_spacing,
            'native_ray_spacing_degrees': ray_spacing,
            'render_meters_per_pixel': ground_pixels,
            'projected_meters_per_pixel': projected_pixels,
            'render_width_px': w_px,
            'render_height_px': h_px,
            'spatial_interpolation': 'none',
            'native_value_min': native_minimum,
            'native_value_max': native_maximum,
            'rendered_value_min': float(data.min()) if data.count() else None,
            'rendered_value_max': float(data.max()) if data.count() else None,
            'out_of_scale_gate_count': int(np.ma.count(np.ma.masked_where((data >= vmin) & (data <= vmax), data))),
            'valid_gate_count': int(data.count()),
            'value_statistics_scope': 'entire_selected_sweep',
        },
        "quality": quality,
        "render_px": max_px,
    }


def render_legend(
    field_key: str,
    out_path: str,
    *,
    vmin: Optional[float] = None,
    vmax: Optional[float] = None,
    width_px: int = 220,
    height_px: int = 28,
    quality: str = 'preview',
) -> Dict[str, Any]:
    """Render a horizontal colorbar PNG for a field (UI legend). ``vmin``/``vmax``
    override the catalog defaults with the fixed physical scale used by a loop."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.cm import ScalarMappable

    spec = FIELD_SPECS[field_key]
    lo = spec["vmin"] if vmin is None else vmin
    hi = spec["vmax"] if vmax is None else vmax
    dpi = 100
    fig = plt.figure(figsize=(width_px / dpi, height_px / dpi), dpi=dpi)
    ax = fig.add_axes([0.04, 0.45, 0.92, 0.5])
    cmap, norm, levels = color_scale(field_key, vmin=lo, vmax=hi, quality=quality)
    cb = fig.colorbar(ScalarMappable(norm=norm, cmap=cmap), cax=ax, orientation="horizontal", boundaries=levels, extend='both')
    cb.ax.tick_params(labelsize=6, length=2)
    try:
        fig.savefig(out_path, transparent=True, dpi=dpi)
    finally:
        plt.close(fig)
    return {"field": field_key, "label": spec["label"], "units": spec["units"],
            "vmin": lo, "vmax": hi, "color_levels": levels.tolist(), "stepped": True}
