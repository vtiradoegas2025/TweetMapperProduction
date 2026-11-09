"""Same-ID DAT revisions and physically consistent radar rendering contracts."""
from copy import deepcopy
import json
import threading

import numpy as np
import pytest

from backend_api.services.damage_service import DamageService

PROJECT = 'test-project-123'
OLD = 'dat_20261108T120000_aaaaaa'
NEW = 'dat_20261108T121000_bbbbbb'


def feature(oid=7, label='preliminary'):
    return {'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [-97.5, 35.5]},
            'properties': {'objectid': oid, 'damage_txt': label, 'efscale': 'EF1', 'qc': 'Preliminary'}}


def seed(snapshot_id=OLD, *, row=None, photo=None, active=True):
    row = row or feature()
    layers = {0: {'type': 'FeatureCollection', 'features': [row]},
              1: {'type': 'FeatureCollection', 'features': []},
              2: {'type': 'FeatureCollection', 'features': []}}
    meta = {'created_at': '2026-11-08T12:00:00Z', 'counts': {'points': 1, 'lines': 0, 'polygons': 0},
            'bbox': [-98, 35, -97, 36], 'where': '1=1', 'attachments_complete': True}
    attachments = {'7': [photo]} if photo else {}
    DamageService._write_snapshot(PROJECT, snapshot_id, layers, attachments, meta,
                                  {'points': [7], 'lines': [], 'polygons': []})
    DamageService._register_snapshot(PROJECT, snapshot_id, meta, set_active=active)


class Client:
    def __init__(self, row=None, photo=None):
        self.row, self.photo, self.feature_calls, self.attachment_calls = row or feature(), photo, 0, 0

    def object_ids(self, layer, **kwargs):
        return [7] if layer == 0 else []

    def query_features(self, layer, **kwargs):
        self.feature_calls += 1
        return {'type': 'FeatureCollection', 'features': [deepcopy(self.row)] if layer == 0 else []}

    def attachments(self, layer, object_ids):
        self.attachment_calls += 1
        return {7: [deepcopy(self.photo)]} if self.photo else {}


@pytest.fixture(autouse=True)
def clear_dat_caches():
    DamageService._status_cache.clear()
    DamageService._content_cache.clear()


def test_same_object_id_content_edit_is_detected_and_cached_for_all_viewers(temp_project_dir):
    seed()
    source = Client(row=feature(label='revised roof rating'))
    status = DamageService.status(PROJECT, client=source)
    assert status['new_counts']['points'] == 0
    assert status['updated_counts']['points'] == 1
    assert status['has_new'] is True
    assert status['content_check_complete'] is True
    assert DamageService.status(PROJECT, client=source) == status
    assert source.feature_calls == 3
    # Even after a cheap status-cache refresh, the bounded full check is shared.
    DamageService.status(PROJECT, client=source, use_cache=False)
    assert source.feature_calls == 3


def test_same_photo_id_metadata_change_is_detected_without_binary_download(temp_project_dir):
    photo = {'id': 19, 'name': 'before.jpg', 'size': 100, 'content_type': 'image/jpeg'}
    seed(photo=photo)
    revised = {**photo, 'name': 'revised-survey.jpg', 'size': 120}
    source = Client(photo=revised)
    status = DamageService.status(PROJECT, client=source)
    assert status['total_new'] == 0
    assert status['total_updated'] == 0
    assert status['total_attachment_changed'] == 1
    assert status['attachment_changed_counts'] == {'7': 1}
    assert status['has_new'] is True
    assert source.attachment_calls == 1
    assert DamageService.read_snapshot(PROJECT)['attachments']['7'][0] == photo


def test_diff_details_include_source_fields_and_same_id_photo_edits(temp_project_dir):
    photo = {'id': 19, 'name': 'before.jpg', 'size': 100}
    seed(photo=photo)
    seed(NEW, row=feature(label='final surveyed roof'), photo={**photo, 'size': 120}, active=False)
    diff = DamageService.diff_snapshots(PROJECT, OLD, NEW)
    assert diff['layers']['points']['updated'] == [7]
    assert diff['details']['points']['7']['properties']['damage_txt'] == {
        'before': 'preliminary', 'after': 'final surveyed roof'}
    assert diff['attachment_updated'] == [7]
    assert diff['attachment_changes']['7']['updated'] == ['19']
    assert DamageService.get_active_snapshot_id(PROJECT) == OLD


def test_diff_rejects_missing_baseline_instead_of_reporting_everything_added(temp_project_dir):
    seed()
    with pytest.raises(FileNotFoundError, match='not found'):
        DamageService.diff_snapshots(PROJECT, NEW, OLD)


def test_queued_dat_rejects_changed_domain_before_any_noaa_call(temp_project_dir, monkeypatch):
    from backend_api.routes.damage import _background_sync
    from backend_api.services.damage_service import DamageSyncError
    def unexpected(*args, **kwargs):
        raise AssertionError('Changed queued domain must not reach NOAA')
    monkeypatch.setattr(DamageService, 'sync', staticmethod(unexpected))
    with pytest.raises(DamageSyncError, match='changed while DAT sync was queued'):
        _background_sync(PROJECT, 'job_queued', start=None, end=None, max_features=100,
                         expected_domain_signature='previous-domain')


def test_personal_first_sync_does_not_promote_shared_default_even_after_index_rebuild(temp_project_dir):
    seed(active=False)
    assert DamageService.get_active_snapshot_id(PROJECT) is None
    (temp_project_dir/'damage/index.json').write_text('{invalid')
    assert DamageService.get_active_snapshot_id(PROJECT) is None
    assert DamageService.read_snapshot(PROJECT, OLD)['metadata']['counts']['points'] == 1


def test_concurrent_status_viewer_does_not_duplicate_upstream_requests(temp_project_dir):
    seed()
    entered, release = threading.Event(), threading.Event()
    source = Client()
    original = source.object_ids
    def blocked(layer, **kwargs):
        if layer == 0:
            entered.set()
            assert release.wait(3)
        return original(layer, **kwargs)
    source.object_ids = blocked
    results = []
    worker = threading.Thread(target=lambda: results.append(DamageService.status(PROJECT, client=source)))
    worker.start()
    try:
        assert entered.wait(3)
        second = DamageService.status(PROJECT, client=source)
        assert second['checking'] is True
        assert second['available'] is False
    finally:
        release.set()
        worker.join(3)
    assert results[0]['content_check_complete'] is True
    assert source.feature_calls == 3


def test_bounded_dat_comparison_does_not_claim_source_unchanged(temp_project_dir):
    seed()
    source = Client()
    original = source.query_features
    def truncated(layer, **kwargs):
        return {**original(layer, **kwargs), 'truncated': True}
    source.query_features = truncated
    result = DamageService.status(PROJECT, client=source)
    assert result['content_check_complete'] is False
    assert result['available'] is False
    assert result['check_errors']


def test_sync_preserves_source_original_and_preliminary_fields_without_promotion(temp_project_dir, monkeypatch):
    import backend_api.services.damage_service as service
    from backend_api.services.damage_export import damage_export_files
    source = Client()
    source.base_url = 'https://services.dat.noaa.gov/test'
    source.max_object_id = lambda *args, **kwargs: 7
    monkeypatch.setattr(service, 'resolve_project_domain', lambda *args, **kwargs: ({'west': -98, 'south': 35, 'east': -97, 'north': 36}, None))
    result = DamageService.sync(PROJECT, client=source)
    assert DamageService.get_active_snapshot_id(PROJECT) is None
    snapshot = DamageService.read_snapshot(PROJECT, result['snapshot_id'])
    original = snapshot['source_original']['points']['features'][0]['properties']
    assert original == source.row['properties']
    assert original['qc'] == 'Preliminary'
    assert 'dat_ingested_at' not in original
    assert 'source_original.json' in damage_export_files(snapshot, include_geopackage=False)


def test_pinned_dat_artifact_survives_explicit_retention_cap(temp_project_dir, monkeypatch):
    import backend_api.services.damage_service as service
    from backend_api.services.control_store import pin_artifacts
    monkeypatch.setattr(service, 'MAX_DAT_SNAPSHOTS_PER_PROJECT', 1)
    seed(active=False)
    with pin_artifacts(PROJECT, [('dat_snapshot', OLD)]):
        seed(NEW, active=True)
        assert DamageService.read_snapshot(PROJECT, OLD) is not None
        assert len(DamageService.list_snapshots(PROJECT)) == 2


class Radar:
    def __init__(self, nyquist=20, angle=0.5):
        self.nsweeps = 1
        self.fixed_angle = {'data': np.array([angle])}
        self.fields = {'velocity': {'data': np.ma.array([[10., 10.], [-10., 10.]])}}
        self.nyquist = nyquist
        self.projection = {'proj': 'longlat', 'datum': 'WGS84'}
        self.time = {'data': np.array([240., 241.]),
                     'units': 'seconds since 2026-11-08T12:00:00Z'}
        self.latitude = {'data': np.array([35.05])}
        self.longitude = {'data': np.array([-97.95])}
        self.range = {'data': np.array([5000., 15000.])}
        self.azimuth = {'data': np.array([0., 180.])}

    def get_slice(self, sweep):
        return slice(0, 2)

    def get_nyquist_vel(self, sweep, check_uniform=False):
        return self.nyquist

    def get_gate_lat_lon_alt(self, sweep):
        return (np.array([[35., 35.], [35.1, 35.1]]),
                np.array([[-98., -97.9], [-98., -97.9]]), np.zeros((2, 2)))

    def get_gate_x_y_z(self, sweep, edges=False):
        assert edges is True
        lon, lat = np.meshgrid([-98.05, -97.95, -97.85], [34.95, 35.05, 35.15])
        return lon, lat, np.zeros((3, 3))



def test_velocity_colors_and_stepped_legend_are_identical_across_nyquist_changes(tmp_path, monkeypatch):
    from matplotlib.colors import BoundaryNorm
    from backend_services.nexrad import render
    monkeypatch.setattr(render, 'DEALIAS_VELOCITY', False)
    first = render.render_field(Radar(nyquist=15), 'velocity', (-98.1, 34.9, -97.8, 35.2), str(tmp_path/'first.png'))
    second = render.render_field(Radar(nyquist=35), 'velocity', (-98.1, 34.9, -97.8, 35.2), str(tmp_path/'second.png'))
    legend = render.render_legend('velocity', str(tmp_path/'legend.png'), vmin=first['vmin'], vmax=first['vmax'])
    assert first['vmin'] == second['vmin'] == -40
    assert first['vmax'] == second['vmax'] == 40
    assert first['color_levels'] == second['color_levels'] == legend['color_levels']
    cmap, norm, levels = render.color_scale('velocity')
    assert isinstance(norm, BoundaryNorm)
    assert len(levels) == render.COLOR_LEVELS + 1
    assert first['processing']['nyquist_mps'] == 15
    assert second['processing']['nyquist_mps'] == 35
    assert (tmp_path/'first.png').read_bytes() == (tmp_path/'second.png').read_bytes()


def test_analysis_quality_is_bounded_and_records_actual_tilt_raw_fallback(tmp_path, monkeypatch):
    from PIL import Image
    from backend_services.nexrad import render
    radar = Radar(angle=1.5)
    monkeypatch.setattr(render, 'DEALIAS_VELOCITY', True)
    monkeypatch.setattr(render, '_dealias_velocity_sweep', lambda *args: (radar, False, 'Dealiasing unavailable; raw shown'))
    path = tmp_path/'analysis.png'
    meta = render.render_field(radar, 'velocity', (-98.1, 34.9, -97.8, 35.2), str(path), quality='analysis', tilt=0.5)
    assert max(Image.open(path).size) == 4096
    assert meta['processing']['mode'] == 'raw_fallback'
    assert meta['processing']['actual_tilt'] == 1.5
    assert meta['processing']['requested_tilt'] == 0.5
    assert meta['processing']['tilt_fallback'] is True
    assert meta['processing']['fallback_reason']
    with pytest.raises(ValueError, match='quality'):
        render.render_field(radar, 'velocity', (-98.1, 34.9, -97.8, 35.2), str(path), quality='unlimited')


def test_radar_loop_manifest_preserves_quality_processing_and_personal_selection(temp_project_dir, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    import backend_api.services.radar_service as service
    from backend_services.nexrad import render
    monkeypatch.setattr(service, 'resolve_project_domain_bounds', lambda *args, **kwargs: {'west': -98.1, 'south': 34.9, 'east': -97.8, 'north': 35.2})
    start = datetime(2026, 11, 8, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(service.RadarService, '_select_site_volumes', staticmethod(lambda **kwargs: ('KTLX', [('synthetic-volume', start)])))
    monkeypatch.setattr(render, 'decode_volume', lambda data: Radar(angle=1.5))
    monkeypatch.setattr(render, 'DEALIAS_VELOCITY', False)
    source = SimpleNamespace(base_url='https://noaa-nexrad-level2.s3.amazonaws.com', fetch_volume=lambda *args: SimpleNamespace(data=b'synthetic'))
    result = service.RadarService.render_loop(PROJECT, start=start, end=start + timedelta(hours=8),
                                             fields=['velocity'], quality='analysis', client=source)
    assert service.RadarService.get_active_loop_id(PROJECT) is None
    manifest = service.RadarService.read_loop(PROJECT, result['loop_id'])
    assert manifest['quality'] == 'analysis'
    assert manifest['render_px'] == 4096
    assert manifest['frames'][0]['processing_by_field']['velocity']['actual_tilt'] == 1.5
    assert manifest['frames'][0]['processing_by_field']['velocity']['mode'] == 'raw'
    assert manifest['frames'][0]['time_utc'] == '2026-11-08T12:00:00Z'
    assert manifest['frames'][0]['processing_by_field']['velocity']['sweep_start_time'] == '2026-11-08T12:04:00Z'
    assert manifest['frames'][0]['processing_by_field']['velocity']['sweep_end_time'] == '2026-11-08T12:04:01Z'
    assert len(manifest['field_meta']['velocity']['color_levels']) == 257
    assert manifest['window']['start'] == '2026-11-08T12:00:00Z'
    assert manifest['window']['end'] == '2026-11-08T18:00:00Z'
    assert manifest['window']['requested_end'] == '2026-11-08T20:00:00Z'
    assert manifest['window']['truncated'] is True
    assert result['window'] == manifest['window']


@pytest.mark.parametrize('tilt', [True, -1, 25, float('nan'), 'bad'])
def test_radar_route_rejects_invalid_tilt_before_starting_job(client, temp_project_dir, tilt):
    response = client.post(f'/api/radar/{PROJECT}/render', json={'tilt': tilt})
    assert response.status_code == 400
    assert 'tilt' in response.get_json()['error']
