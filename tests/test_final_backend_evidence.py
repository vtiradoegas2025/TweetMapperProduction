"""Final handoff regressions for immutable evidence and incomplete comparisons."""
from copy import deepcopy
from datetime import datetime, timezone
import json
import shutil
from types import SimpleNamespace

import pytest
from shapely.geometry import Polygon
from shapely.prepared import prep

from backend_api.services.damage_service import DamageService, DamageSyncError
from backend_api.services.radar_service import RadarService, RadarRenderError

PROJECT = 'test-project-123'
OLD = 'dat_20261109T120000_aaaaaa'
NEW = 'dat_20261109T121000_bbbbbb'


def point(oid, x=-97.8, label='original'):
    return {'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [x, 35.5]},
            'properties': {'objectid': oid, 'damage_txt': label}}


def dat_snapshot(identifier, rows, *, attachments=None, complete=True, truncated=False, register=True):
    layers = {layer: {'type': 'FeatureCollection', 'features': deepcopy(rows) if layer == 0 else []}
              for layer in (0, 1, 2)}
    metadata = {'snapshot_id': identifier, 'created_at': '2026-11-09T12:00:00Z',
                'counts': {'points': len(rows), 'lines': 0, 'polygons': 0},
                'where': "stormdate >= TIMESTAMP '2026-11-09 00:00:00'", 'bbox': [-98, 35, -97, 36],
                'attachments_complete': complete, 'truncated': {'points': truncated}}
    DamageService._write_snapshot(PROJECT, identifier, layers, attachments or {}, metadata,
                                  {'points': [r['properties']['objectid'] for r in rows], 'lines': [], 'polygons': []})
    if register:
        DamageService._register_snapshot(PROJECT, identifier, metadata, set_active=identifier == OLD)
    return metadata


class DATSource:
    base_url = 'https://services.dat.noaa.gov/synthetic'

    def __init__(self, rows, attachments=None):
        self.rows, self.photos = rows, attachments or {}
        self.attachment_requests = []

    def query_features(self, layer, **kwargs):
        return {'type': 'FeatureCollection', 'features': deepcopy(self.rows) if layer == 0 else []}

    def object_ids(self, layer, **kwargs):
        return [r['properties']['objectid'] for r in self.rows] if layer == 0 else []

    def max_object_id(self, layer, **kwargs):
        return max(self.object_ids(layer), default=None)

    def attachments(self, layer, identifiers):
        self.attachment_requests.append(list(identifiers))
        return {oid: deepcopy(self.photos[oid]) for oid in identifiers if oid in self.photos}


@pytest.fixture(autouse=True)
def clean_caches():
    DamageService._status_cache.clear()
    DamageService._content_cache.clear()


def test_dat_freshness_ignores_photos_inside_polygon_hole(temp_project_dir, monkeypatch):
    import backend_api.services.damage_service as module
    geometry = prep(Polygon([(-98, 35), (-97, 35), (-97, 36), (-98, 36)],
                            holes=[[(-97.6, 35.3), (-97.4, 35.3), (-97.4, 35.7), (-97.6, 35.7)]]))
    monkeypatch.setattr(module, 'resolve_project_domain',
                        lambda *a, **k: ({'west': -98, 'south': 35, 'east': -97, 'north': 36}, geometry))
    source = DATSource([point(7), point(8, -97.5)], {8: [{'id': 19, 'name': 'outside-aoi.jpg'}]})
    synced = DamageService.sync(PROJECT, client=source)
    snapshot = DamageService.read_snapshot(PROJECT, synced['snapshot_id'])
    assert [f['properties']['objectid'] for f in snapshot['layers']['points']['features']] == [7]
    assert snapshot['attachments'] == {}
    status = DamageService.status(PROJECT, snapshot_id=synced['snapshot_id'], client=source)
    assert status['available'] is True
    assert status['has_new'] is False
    assert status['total_attachment_changed'] == 0
    assert all(8 not in ids for ids in source.attachment_requests)


def test_dat_status_uses_frozen_baseline_if_retention_prunes_during_noaa_read(temp_project_dir):
    dat_snapshot(OLD, [point(7)])
    source = DATSource([point(7, label='revised')])
    original = source.object_ids
    def prune_after_baseline(layer, **kwargs):
        shutil.rmtree(DamageService._snapshots_dir(PROJECT) / OLD, ignore_errors=True)
        return original(layer, **kwargs)
    source.object_ids = prune_after_baseline
    status = DamageService.status(PROJECT, snapshot_id=OLD, client=source)
    assert status['updated_counts']['points'] == 1
    assert status['has_new'] is True


@pytest.mark.parametrize('older_incomplete', [False, True])
def test_dat_diff_does_not_claim_changes_hidden_by_incomplete_snapshots(temp_project_dir, older_incomplete):
    photo = {'id': 19, 'name': 'survey.jpg'}
    dat_snapshot(OLD, [point(7)], attachments={'7': [photo]},
                 complete=not older_incomplete, truncated=older_incomplete)
    dat_snapshot(NEW, [point(8)], attachments={'8': [photo]},
                 complete=older_incomplete, truncated=not older_incomplete)
    diff = DamageService.diff_snapshots(PROJECT, OLD, NEW)
    assert diff['complete'] is False
    assert diff['comparison_warnings']
    suppressed = 'added' if older_incomplete else 'removed'
    assert diff['layers']['points'][suppressed] == []
    assert all(not changes[suppressed] for changes in diff['attachment_changes'].values())


def test_cancel_during_dat_attachment_fetch_does_not_publish_snapshot(temp_project_dir, monkeypatch):
    import backend_api.services.damage_service as module
    monkeypatch.setattr(module, 'resolve_project_domain',
                        lambda *a, **k: ({'west': -98, 'south': 35, 'east': -97, 'north': 36}, None))
    cancelled = False
    source = DATSource([point(7)])
    def last_request(*args):
        nonlocal cancelled
        cancelled = True
        return {}
    source.attachments = last_request
    with pytest.raises(DamageSyncError, match='cancelled'):
        DamageService.sync(PROJECT, client=source, cancel_check=lambda: cancelled)
    assert DamageService.list_snapshots(PROJECT) == []
    assert not list((temp_project_dir / 'damage' / 'snapshots').glob('dat_*'))


def test_cancel_during_dat_file_write_discards_temporary_evidence(temp_project_dir, monkeypatch):
    import backend_api.services.damage_service as module
    original = module.atomic_json_write
    cancelled = False
    def last_file(path, value):
        nonlocal cancelled
        original(path, value)
        if path.name == 'sync_state.json':
            cancelled = True
    monkeypatch.setattr(module, 'atomic_json_write', last_file)
    layers = {layer: {'type': 'FeatureCollection', 'features': []} for layer in (0, 1, 2)}
    with pytest.raises(DamageSyncError, match='cancelled'):
        DamageService._write_snapshot(PROJECT, NEW, layers, {}, {'snapshot_id': NEW}, {},
                                      cancel_check=lambda: cancelled)
    assert not list((temp_project_dir / 'damage' / 'snapshots').glob('dat_*'))


def test_cancel_during_last_radar_field_does_not_publish_loop(temp_project_dir, monkeypatch):
    import backend_api.services.radar_service as module
    from backend_services.nexrad import render
    bounds = {'west': -98, 'south': 35, 'east': -97, 'north': 36}
    monkeypatch.setattr(module, 'resolve_project_domain_bounds', lambda *a, **k: bounds)
    start = datetime(2026, 11, 9, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(RadarService, '_resolve_window', staticmethod(lambda *a, **k: (start, start, 'synthetic')))
    monkeypatch.setattr(RadarService, '_select_site_volumes', staticmethod(lambda **k: ('KTLX', [('volume', start)])))
    monkeypatch.setattr(render, 'decode_volume', lambda data: object())
    cancelled = False
    def last_field(*args, **kwargs):
        nonlocal cancelled
        cancelled = True
        return {'processing': {}, 'bounds': [[35, -98], [36, -97]], 'label': 'Synthetic', 'units': '',
                'vmin': 0, 'vmax': 1, 'color_levels': [0, 1]}
    monkeypatch.setattr(render, 'render_field', last_field)
    monkeypatch.setattr(render, 'render_legend', lambda *a, **k: None)
    source = SimpleNamespace(base_url='https://example.test', fetch_volume=lambda *a: SimpleNamespace(data=b'synthetic'))
    with pytest.raises(RadarRenderError, match='cancelled'):
        RadarService.render_loop(PROJECT, fields=['reflectivity'], client=source, cancel_check=lambda: cancelled)
    assert RadarService.list_loops(PROJECT) == []
    assert not list((temp_project_dir / 'radar' / 'loops').glob('rad_*'))


def radar_snapshot(identifier, *, register=False):
    directory = RadarService._loops_dir(PROJECT, ensure=True) / identifier
    (directory / 'frames').mkdir(parents=True)
    (directory / 'frames' / '000_reflectivity.png').write_bytes(b'synthetic-png')
    manifest = {'loop_id': identifier, 'created_at': '2026-11-09T12:00:00Z', 'fields': ['reflectivity'],
                'frames': [{'pngs': {'reflectivity': 'frames/000_reflectivity.png'}}], 'field_meta': {}}
    (directory / 'manifest.json').write_text(json.dumps(manifest))
    if register:
        RadarService._register_loop(PROJECT, identifier, manifest, set_active=True)
    return directory


@pytest.mark.parametrize('kind', ['dat', 'radar'])
def test_startup_recovers_complete_artifact_renamed_before_index_commit(temp_project_dir, client, kind):
    if kind == 'dat':
        dat_snapshot(OLD, [point(7)])
        dat_snapshot(NEW, [point(8)], register=False)
        assert NEW not in [s['snapshot_id'] for s in DamageService.list_snapshots(PROJECT)]
        DamageService.reap_stale_snapshots(PROJECT)
        assert {s['snapshot_id'] for s in DamageService.list_snapshots(PROJECT)} == {OLD, NEW}
        assert DamageService.get_active_snapshot_id(PROJECT) == OLD
        endpoint = f'/api/damage/{PROJECT}/snapshots'
        identifier = NEW
        filename = f'damage/snapshots/{NEW}/metadata.json'
    else:
        old, identifier = 'rad_20261109T120000_aaaaaa', 'rad_20261109T121000_bbbbbb'
        radar_snapshot(old, register=True)
        radar_snapshot(identifier)
        assert identifier not in [s['loop_id'] for s in RadarService.list_loops(PROJECT)]
        RadarService.reap_stale_loops(PROJECT)
        assert {s['loop_id'] for s in RadarService.list_loops(PROJECT)} == {old, identifier}
        assert RadarService.get_active_loop_id(PROJECT) == old
        endpoint = f'/api/radar/{PROJECT}/loops'
        filename = f'radar/loops/{identifier}/manifest.json'
    assert identifier in client.get(endpoint).get_data(as_text=True)
    import io
    import zipfile
    response = client.get(f'/api/export/project/{PROJECT}/bundle')
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        assert filename in archive.namelist()


@pytest.mark.parametrize('kind', ['dat', 'radar'])
@pytest.mark.parametrize('invalid_utf8', [False, True])
def test_startup_does_not_admit_corrupt_or_incomplete_artifacts(temp_project_dir, kind, invalid_utf8):
    if kind == 'dat':
        dat_snapshot(OLD, [point(7)])
        dat_snapshot(NEW, [point(8)], register=False)
        path = DamageService._snapshots_dir(PROJECT) / NEW / 'points.geojson'
        path.write_bytes(b'\xff\x00' if invalid_utf8 else b'{broken')
        DamageService.reap_stale_snapshots(PROJECT)
        assert [s['snapshot_id'] for s in DamageService.list_snapshots(PROJECT)] == [OLD]
    else:
        old, new = 'rad_20261109T120000_aaaaaa', 'rad_20261109T121000_bbbbbb'
        radar_snapshot(old, register=True)
        directory = radar_snapshot(new)
        if invalid_utf8:
            (directory / 'manifest.json').write_bytes(b'\xff\x00')
        else:
            (directory / 'frames/000_reflectivity.png').unlink()
        RadarService.reap_stale_loops(PROJECT)
        assert [s['loop_id'] for s in RadarService.list_loops(PROJECT)] == [old]


def test_bundle_includes_personal_dat_evidence_without_publishing_shared_default(temp_project_dir, client):
    import io
    import zipfile
    metadata = dat_snapshot(NEW, [point(7)], register=False)
    DamageService._register_snapshot(PROJECT, NEW, metadata, set_active=False)
    assert DamageService.get_active_snapshot_id(PROJECT) is None
    response = client.get(f'/api/export/project/{PROJECT}/bundle')
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        assert f'damage/snapshots/{NEW}/metadata.json' in archive.namelist()
        assert json.loads(archive.read('damage/index.json'))['active_snapshot_id'] is None
    assert DamageService.get_active_snapshot_id(PROJECT) is None


def test_custom_shared_layer_creation_and_deletion_advance_export_revision(app):
    owner = app.test_client()
    key = owner.post('/api/projects', json={'name': 'Shared layer revision audit'}).get_json()['project']['key']
    base = f'/api/team/projects/{key}'
    leased = owner.post(base + '/lease', headers={'If-Match': '1'}, json={}).get_json()
    headers = {'If-Match': '1', 'X-Project-Lease': leased['lease']['token']}
    created = owner.post(base + '/layers', headers=headers, json={'name': 'Shared analysis', 'shared': True})
    assert created.status_code == 201
    assert created.headers['X-Project-Revision'] == '2'
    assert owner.get(base + '/state').get_json()['revision'] == 2
    stale = owner.post(base + '/layers', headers=headers, json={'name': 'Stale shared analysis', 'shared': True})
    assert stale.status_code == 412
    identifier = created.get_json()['layer']['id']
    deleted = owner.delete(base + '/layers/' + identifier, headers=headers)
    assert deleted.status_code == 200
    assert deleted.headers['X-Project-Revision'] == '3'
    assert owner.get(base + '/state').get_json()['revision'] == 3


def test_radar_archive_start_without_end_derives_historical_bounds_and_reports_limit(temp_project_dir, monkeypatch):
    from backend_api.services.domain_service import DomainService
    import backend_api.services.radar_service as module
    monkeypatch.setattr(DomainService, 'get_domain', staticmethod(lambda key: {'collection_config': {
        'mode': 'Archive', 'start_time': '2026-04-01T12:00:00-05:00', 'archive_window_days': 2}}))
    monkeypatch.setattr(module, 'resolve_project_domain_bounds', lambda *a, **k: {'west': -98, 'south': 35, 'east': -97, 'north': 36})
    monkeypatch.setattr(module, 'nearest_sites', lambda *a, **k: [{'icao': 'KTLX'}])
    calls = []
    def count(site, start, end):
        calls.append((start, end))
        return 1
    monkeypatch.setattr(module, 'NEXRADArchiveClient', lambda: SimpleNamespace(count_volumes=count))
    result = RadarService.candidate_sites(PROJECT)
    window = result['window']
    assert window['start'] == '2026-04-01T17:00:00Z'
    assert window['end'] == '2026-04-01T23:00:00Z'
    assert window['requested_start'] == '2026-04-01T17:00:00Z'
    assert window['requested_end'] == '2026-04-03T17:00:00Z'
    assert window['source'] == 'collection_config'
    assert window['truncated'] is True and window['expanded'] is False
    assert calls == [(datetime(2026, 4, 1, 17, tzinfo=timezone.utc), datetime(2026, 4, 1, 23, tzinfo=timezone.utc))]


@pytest.mark.parametrize('start,end', [
    ('bad-date', '2026-04-01T18:00:00Z'),
    ('2026-04-01T17:00:00Z', 'bad-date'),
    ('2026-04-01T19:00:00Z', '2026-04-01T18:00:00Z'),
])
def test_radar_service_rejects_explicit_bad_or_reversed_dates_without_provider_calls(temp_project_dir, monkeypatch, start, end):
    from backend_api.services.domain_service import DomainService
    import backend_api.services.radar_service as module
    monkeypatch.setattr(DomainService, 'get_domain', staticmethod(lambda key: {'collection_config': {
        'start_time': '2026-04-01T17:00:00Z', 'end_time': '2026-04-01T18:00:00Z'}}))
    monkeypatch.setattr(module, 'resolve_project_domain_bounds', lambda *a, **k: {'west': -98, 'south': 35, 'east': -97, 'north': 36})
    def forbidden(*args, **kwargs):
        raise AssertionError('Invalid dates must not reach a provider')
    monkeypatch.setattr(module, 'NEXRADArchiveClient', forbidden)
    for operation in (RadarService.candidate_sites, RadarService.render_loop):
        with pytest.raises(RadarRenderError, match='date|before'):
            operation(PROJECT, start=start, end=end)


def test_radar_unbounded_realtime_window_rejected_before_job_admission(temp_project_dir, client, monkeypatch):
    from backend_api.services.domain_service import DomainService
    import backend_api.routes.radar as route
    monkeypatch.setattr(DomainService, 'get_domain', staticmethod(lambda key: {'collection_config': {
        'mode': 'Realtime', 'start_time': '2026-04-01T17:00:00Z'}}))
    monkeypatch.setattr(route, 'resolve_project_domain_bounds', lambda *a, **k: {'west': -98, 'south': 35, 'east': -97, 'north': 36})
    def forbidden(*args, **kwargs):
        raise AssertionError('A missing historical end must not admit a job')
    monkeypatch.setattr(route.JobService, 'create_job_if_none_active', forbidden)
    response = client.post(f'/api/radar/{PROJECT}/render', json={})
    assert response.status_code == 400
    assert 'complete event window' in response.get_json()['error']


@pytest.mark.parametrize('value', [False, 0, [], {}])
def test_radar_route_does_not_treat_explicit_non_dates_as_missing(temp_project_dir, client, monkeypatch, value):
    import backend_api.routes.radar as route
    def forbidden(*args, **kwargs):
        raise AssertionError('Malformed explicit dates must fail before admission')
    monkeypatch.setattr(route.JobService, 'create_job_if_none_active', forbidden)
    response = client.post(f'/api/radar/{PROJECT}/render', json={'start': value})
    assert response.status_code == 400
    assert 'ISO-8601' in response.get_json()['error']


def test_radar_candidate_cache_distinguishes_expanded_and_explicit_scan_window(temp_project_dir, monkeypatch):
    import backend_api.services.radar_service as module
    monkeypatch.setattr(module, 'resolve_project_domain_bounds', lambda *a, **k: {'west': -98, 'south': 35, 'east': -97, 'north': 36})
    monkeypatch.setattr(module, 'nearest_sites', lambda *a, **k: [{'icao': 'KTLX'}])
    monkeypatch.setattr(module, 'NEXRADArchiveClient', lambda: SimpleNamespace(count_volumes=lambda *a: 1))
    expanded = RadarService.candidate_sites(PROJECT, start='2026-04-01T17:00:00Z', end='2026-04-01T17:00:00Z')
    explicit = RadarService.candidate_sites(PROJECT, start='2026-04-01T16:45:00Z', end='2026-04-01T17:15:00Z')
    assert expanded['window']['start'] == explicit['window']['start']
    assert expanded['window']['end'] == explicit['window']['end']
    assert expanded['window']['expanded'] is True
    assert expanded['window']['requested_start'] == '2026-04-01T17:00:00Z'
    assert explicit['window']['expanded'] is False
    assert explicit['window']['requested_start'] == '2026-04-01T16:45:00Z'
