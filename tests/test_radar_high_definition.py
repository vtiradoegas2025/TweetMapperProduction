"""HD output preserves native gates, fixed geography, physical scales and caps."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
from PIL import Image
from pyproj import Transformer
import pytest

from backend_api.services.radar_service import RadarRenderError, RadarService

PROJECT = 'test-project-123'
DOMAIN = {'west': -100., 'south': 25., 'east': -80., 'north': 48.}


def station(range_m=459875.):
    return SimpleNamespace(latitude={'data': np.array([38.69889])}, longitude={'data': np.array([-90.68278])},
                           range={'data': np.array([range_m - 500, range_m - 250, range_m])})


def polar_radar():
    import pyart
    radar = pyart.testing.make_empty_ppi_radar(4, 360, 1)
    radar.latitude['data'] = np.array([38.69889])
    radar.longitude['data'] = np.array([-90.68278])
    radar.range['data'] = np.array([1000., 1250., 1500., 1750.])
    radar.azimuth['data'] = np.arange(360, dtype=float)
    radar.elevation['data'][:] = .5
    radar.fixed_angle['data'][:] = .5
    data = np.ma.masked_all((360, 4), dtype=float)
    data[0, 2], data[90, 2], data[270, 2] = 50., 50.5, 80.
    data[180, 2] = np.nan
    radar.add_field('reflectivity', {'data': data, 'units': 'dBZ'})
    return radar


def test_hd_extent_preserves_domain_and_full_station_range_without_st_louis_aoi_crop():
    from backend_services.nexrad.render import station_rendering
    original = tuple(DOMAIN[key] for key in ('west', 'south', 'east', 'north'))
    summary = station_rendering(station(299875.), original, quality='maximum')
    assert summary['padded_domain_bbox'][0] < original[0]
    assert summary['coverage_radius_m'] >= 480000
    assert summary['native_max_range_m'] == 299875
    assert summary['extent_cropped'] is True
    west, south, east, north = summary['render_bbox']
    assert west < -95 and east > -86 and south < 35 and north > 42
    assert west > summary['padded_domain_bbox'][0] and east < summary['padded_domain_bbox'][2]
    assert original == (-100., 25., -80., 48.)
    assert summary['spatial_interpolation'] == 'none'


def test_hd_color_levels_preserve_fine_value_differences_that_preview_quantizes():
    from backend_services.nexrad.render import color_scale
    _, preview, old = color_scale('reflectivity', quality='preview')
    cmap, detailed, levels = color_scale('reflectivity', quality='analysis')
    assert len(old) == 25 and len(levels) == 257
    assert preview(50.) == preview(50.5)
    assert detailed(50.) != detailed(50.5)
    assert not np.array_equal(cmap(detailed(50.)), cmap(detailed(50.5)))
    assert levels[0] == old[0] == -5 and levels[-1] == old[-1] == 75


@pytest.mark.parametrize('quality,pixels', [('analysis', 4096), ('maximum', 8192)])
def test_real_hd_png_dimensions_legend_and_native_resolution_metadata(tmp_path, quality, pixels):
    from backend_services.nexrad.render import render_field, render_legend
    radar = polar_radar()
    path = tmp_path / (quality + '.png')
    bbox = (-90.72, 38.66, -90.64, 38.74)
    meta = render_field(radar, 'reflectivity', bbox, str(path), pad_frac=0, quality=quality)
    with Image.open(path) as image:
        assert max(image.size) == pixels
        assert image.size == (meta['processing']['render_width_px'], meta['processing']['render_height_px'])
    legend = render_legend('reflectivity', str(tmp_path / (quality + '-legend.png')), quality=quality)
    assert meta['color_levels'] == legend['color_levels']
    assert len(meta['color_levels']) == 257
    processing = meta['processing']
    assert processing['native_gate_spacing_m'] == 250
    assert processing['native_ray_spacing_degrees'] == 1
    assert processing['native_value_min'] == 50 and processing['native_value_max'] == 80
    assert processing['valid_gate_count'] == 3
    assert processing['out_of_scale_gate_count'] == 1
    assert processing['spatial_interpolation'] == 'none'
    assert 0 < processing['render_meters_per_pixel']['x'] < 3
    assert meta['bounds'] == [[38.66, -90.72], [38.74, -90.64]]


def test_hd_gate_georeferencing_preserves_north_east_and_transparent_invalid_gates(tmp_path):
    from backend_services.nexrad.render import render_field
    radar = polar_radar()
    path = tmp_path/'native-gates.png'
    meta = render_field(radar, 'reflectivity', (-90.72, 38.66, -90.64, 38.74), str(path), pad_frac=0, quality='analysis')
    image = np.asarray(Image.open(path).convert('RGBA'))
    transformer = Transformer.from_crs(4326, 3857, always_xy=True)
    south, west = meta['bounds'][0]; north, east = meta['bounds'][1]
    xmin, ymin = transformer.transform(west, south); xmax, ymax = transformer.transform(east, north)
    lat, lon, _ = radar.get_gate_lat_lon_alt(0)
    def alpha(ray):
        x, y = transformer.transform(float(lon[ray, 2]), float(lat[ray, 2]))
        column = round((x - xmin) / (xmax - xmin) * (image.shape[1] - 1))
        row = round((ymax - y) / (ymax - ymin) * (image.shape[0] - 1))
        return image[row-1:row+2, column-1:column+2, 3].max()
    assert alpha(0) > 0 and alpha(90) > 0
    assert alpha(180) == 0


def service_fakes(monkeypatch, *, ranges=(299875., 459875.), count=None, bad_decode=None):
    import backend_api.services.radar_service as service
    from backend_services.nexrad import render
    start = datetime(2025, 3, 15, 2, tzinfo=timezone.utc)
    count = len(ranges) if count is None else count
    volumes = [(str(i), start + timedelta(minutes=i)) for i in range(count)]
    monkeypatch.setattr(service, 'resolve_project_domain_bounds', lambda *args, **kwargs: DOMAIN.copy())
    monkeypatch.setattr(RadarService, '_select_site_volumes', staticmethod(lambda **kwargs: ('KLSX', volumes)))
    def decode(data):
        index = int(data)
        if index == bad_decode:
            raise ValueError('Synthetic unusable volume')
        return station(ranges[min(index, len(ranges)-1)])
    monkeypatch.setattr(render, 'decode_volume', decode)
    extents, legends = [], []
    def field(radar, field_key, bbox, path, **kwargs):
        extent = kwargs['render_bbox']; extents.append(extent)
        Image.new('RGBA', (2, 2), '#123456').save(path)
        _, _, levels = render.color_scale(field_key, quality=kwargs['quality'])
        return {'bounds': [[extent[1], extent[0]], [extent[3], extent[2]]], 'processing': {},
                'label': field_key, 'units': '', 'vmin': float(levels[0]), 'vmax': float(levels[-1]),
                'color_levels': levels.tolist()}
    def legend(field, path, **kwargs):
        legends.append(kwargs['quality']); Image.new('RGBA', (2, 2)).save(path)
    monkeypatch.setattr(render, 'render_field', field)
    monkeypatch.setattr(render, 'render_legend', legend)
    original = render.station_rendering
    extent_calls = Mock(side_effect=original)
    monkeypatch.setattr(render, 'station_rendering', extent_calls)
    client = SimpleNamespace(base_url='https://synthetic.invalid', fetch_volume=lambda site, key: SimpleNamespace(data=key.encode()))
    return client, start, extents, legends, extent_calls


def test_loop_uses_one_extent_for_all_fields_and_varying_native_range_frames(temp_project_dir, monkeypatch):
    client, start, extents, legends, calls = service_fakes(monkeypatch)
    result = RadarService.render_loop(PROJECT, start=start, end=start+timedelta(hours=1), fields=['reflectivity','velocity'], quality='analysis', client=client)
    manifest = RadarService.read_loop(PROJECT, result['loop_id'])
    assert len(extents) == 4 and all(extent is extents[0] for extent in extents)
    assert calls.call_count == 1 and legends == ['analysis','analysis']
    assert manifest['bbox'] == manifest['domain_bbox'] == [-100.,25.,-80.,48.]
    assert manifest['render_bbox'] != manifest['domain_bbox']
    assert manifest['rendering']['native_max_range_m'] == 459875
    assert manifest['bounds'] == [[extents[0][1],extents[0][0]],[extents[0][3],extents[0][2]]]
    assert manifest['render_px'] == 4096
    assert manifest['frames_available'] == manifest['frames_attempted'] == manifest['frame_count'] == 2
    assert manifest['frames_failed'] == 0 and not manifest['incomplete']
    assert RadarService.get_active_loop_id(PROJECT) is None


@pytest.mark.parametrize('requested,effective,rendered', [(120,120,30),(5,5,5)])
def test_maximum_uses_normal_frame_bound_with_explicit_sampling_metadata(temp_project_dir, monkeypatch, requested, effective, rendered):
    client, start, extents, _, _ = service_fakes(monkeypatch, count=30)
    result = RadarService.render_loop(PROJECT, start=start, end=start+timedelta(hours=1), fields=['reflectivity'], quality='maximum', max_frames=requested, client=client)
    manifest = RadarService.read_loop(PROJECT, result['loop_id'])
    assert manifest['frame_limit'] == {'requested':requested,'effective':effective,'quality_cap':None}
    assert manifest['frames_available'] == 30
    assert manifest['frames_attempted'] == manifest['frame_count'] == rendered
    assert manifest['truncated'] is (rendered < 30) and manifest['incomplete'] is False
    assert manifest['source']['keys'][0] == '0' and manifest['source']['keys'][-1] == '29'
    assert len(extents) == rendered
    assert RadarService.list_loops(PROJECT)[0]['frames_available'] == 30


def test_unusable_volume_is_distinct_from_frame_sampling(temp_project_dir, monkeypatch):
    client, start, _, _, _ = service_fakes(monkeypatch, count=4, bad_decode=2)
    result = RadarService.render_loop(PROJECT, start=start, end=start+timedelta(hours=1), fields=['reflectivity'], quality='analysis', client=client)
    assert result['frames_available'] == result['frames_attempted'] == 4
    assert result['frame_count'] == 3 and result['frames_failed'] == 1
    assert result['incomplete'] is True and result['truncated'] is False


def test_unexpected_later_range_fails_without_publishing_a_clipped_loop(temp_project_dir, monkeypatch):
    client, start, _, _, _ = service_fakes(monkeypatch, ranges=(299875.,599875.))
    with pytest.raises(RadarRenderError, match='exceeds the fixed'):
        RadarService.render_loop(PROJECT, start=start, end=start+timedelta(hours=1), fields=['reflectivity'], quality='analysis', client=client)
    assert RadarService.list_loops(PROJECT) == []
    assert not list((temp_project_dir/'radar/loops').glob('rad_*'))


@pytest.mark.parametrize('frames', [True,1.5,float('inf'),121])
def test_render_route_rejects_invalid_frame_limits_before_job_admission(client, temp_project_dir, monkeypatch, frames):
    import backend_api.routes.radar as route
    monkeypatch.setattr(route, 'resolve_project_domain_bounds', lambda *args, **kwargs: DOMAIN)
    admission = Mock(side_effect=AssertionError('Invalid limit cannot enqueue a render'))
    monkeypatch.setattr(route.JobService, 'create_job_if_none_active', admission)
    response = client.post(f'/api/radar/{PROJECT}/render', json={'quality':'maximum','start':'2025-03-15T02:00:00Z','end':'2025-03-15T03:00:00Z','max_frames':frames})
    assert response.status_code == 400 and 'max_frames' in response.get_json()['error']
    admission.assert_not_called()


def test_maximum_quality_route_queues_explicit_contract_without_starting_provider_work(client, temp_project_dir, monkeypatch):
    import json
    import backend_api.routes.radar as route
    (temp_project_dir/'domain_selection.json').write_text(json.dumps({
        'executed_at':'2026-11-10T00:00:00Z',
        'geojson':{'type':'FeatureCollection','features':[{'type':'Feature','properties':{},'geometry':{
            'type':'Polygon','coordinates':[[[-100,25],[-80,25],[-80,48],[-100,48],[-100,25]]]}}]},
        'collection_config':{'mode':'archive','start_time':'2025-03-15T02:00:00Z','end_time':'2025-03-15T03:00:00Z'},
    }))
    monkeypatch.setattr(route, 'resolve_project_domain_bounds', lambda *args, **kwargs: DOMAIN)
    admission = Mock(return_value=({'job_id':'synthetic-maximum-job'},None))
    launch = Mock()
    monkeypatch.setattr(route.JobService, 'create_job_if_none_active', admission)
    monkeypatch.setattr(route.JobService, 'run_in_background', launch)
    response = client.post(f'/api/radar/{PROJECT}/render', json={'quality':'maximum','start':'2025-03-15T02:00:00Z','end':'2025-03-15T03:00:00Z','max_frames':120})
    assert response.status_code == 202
    assert admission.call_args.args[2]['quality'] == 'maximum'
    assert launch.call_args.kwargs['kwargs']['quality'] == 'maximum'
    assert launch.call_args.kwargs['kwargs']['max_frames'] == 120
