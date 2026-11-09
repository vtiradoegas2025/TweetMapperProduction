"""Verify physical gate placement, masks, and selected-sweep acquisition time."""
import warnings

import numpy as np
from PIL import Image
from pyproj import Transformer


def polar_radar():
    import pyart
    radar = pyart.testing.make_empty_ppi_radar(5, 360, 1)
    radar.latitude['data'] = np.array([35.])
    radar.longitude['data'] = np.array([-97.])
    radar.range['data'] = np.array([1000., 2000., 3000., 4000., 5000.])
    radar.azimuth['data'] = np.arange(360, dtype=float)
    radar.elevation['data'][:] = .5
    radar.fixed_angle['data'][:] = .5
    radar.time = {'data': np.arange(360, dtype=float),
                  'units': 'seconds since 2024-05-25T23:00:57Z'}
    data = np.ma.masked_all((360, 5), dtype=float)
    data[0, 2] = 50.   # A real gate north of the radar, across the 360/0 seam.
    data[90, 2] = 20.  # A separate gate due east.
    data[180, 2] = np.nan  # Invalid southern gate must remain transparent.
    radar.add_field('reflectivity', {'data': data, 'units': 'dBZ'})
    return radar


def test_polar_gate_edges_project_to_correct_north_east_pixels_and_preserve_masks(tmp_path):
    from backend_services.nexrad.render import render_field
    radar = polar_radar()
    path = tmp_path/'georeferenced.png'
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        meta = render_field(radar, 'reflectivity', (-97.06, 34.94, -96.94, 35.06), str(path), pad_frac=0)
    assert not any('cell edges' in str(warning.message) for warning in caught)
    image = np.asarray(Image.open(path).convert('RGBA'))
    tx = Transformer.from_crs(4326, 3857, always_xy=True)
    west, south = tx.transform(-97.06, 34.94)
    east, north = tx.transform(-96.94, 35.06)
    lat, lon, _ = radar.get_gate_lat_lon_alt(0)

    def alpha_at(ray):
        x, y = tx.transform(float(lon[ray, 2]), float(lat[ray, 2]))
        col = round((x - west)/(east - west) * (image.shape[1] - 1))
        row = round((north - y)/(north - south) * (image.shape[0] - 1))
        return image[row - 1:row + 2, col - 1:col + 2, 3]

    assert alpha_at(0).max() > 0
    assert alpha_at(90).max() > 0
    assert alpha_at(180).max() == 0
    assert meta['bounds'] == [[34.94, -97.06], [35.06, -96.94]]


def test_selected_sweep_metadata_uses_actual_ray_interval_not_volume_start():
    import pyart
    from backend_services.nexrad.render import _sweep_acquisition_times
    radar = pyart.testing.make_empty_ppi_radar(3, 4, 2)
    radar.time = {'data': np.array([0., 1., 2., 3., 240., 241., 242., 243.]),
                  'units': 'seconds since 2024-05-25T23:00:57Z'}
    assert _sweep_acquisition_times(radar, 1) == ('2024-05-25T23:04:57Z', '2024-05-25T23:05:00Z')
    assert radar.time['units'].endswith('23:00:57Z')


def test_rendered_frame_records_actual_sweep_times_and_missing_time_stays_unknown(tmp_path):
    from backend_services.nexrad.render import render_field
    radar = polar_radar()
    bounds = (-97.06, 34.94, -96.94, 35.06)
    result = render_field(radar, 'reflectivity', bounds, str(tmp_path/'dated.png'))
    assert result['processing']['sweep_start_time'] == '2024-05-25T23:00:57Z'
    assert result['processing']['sweep_end_time'] == '2024-05-25T23:06:56Z'
    radar.time['units'] = 'invalid units'
    result = render_field(radar, 'reflectivity', bounds, str(tmp_path/'undated.png'))
    assert result['processing']['sweep_start_time'] is None
    assert result['processing']['sweep_end_time'] is None
