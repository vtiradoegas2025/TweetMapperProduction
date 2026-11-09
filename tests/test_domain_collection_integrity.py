"""Domain execution and retained collection evidence must stay consistent."""
import io
import json
import zipfile

import pytest

from backend_api.services.domain_service import DomainService
from backend_api.services.tweet_storage import TweetStorage

PROJECT = 'test-project-123'


def _domain(west=-98):
    return {'type': 'FeatureCollection', 'features': [{
        'type': 'Feature', 'properties': {'name': 'test'},
        'geometry': {'type': 'Polygon', 'coordinates': [[
            [west, 35], [west + 1, 35], [west + 1, 36], [west, 36], [west, 35],
        ]]},
    }]}


def test_draft_save_cannot_fabricate_execution_and_export_commits_server_marker(client, temp_project_dir):
    payload = {'geojson': _domain(), 'selected_layer_keys': ['area'], 'executed_at': '1999-01-01T00:00:00Z'}
    saved = client.post(f'/api/domains/projects/{PROJECT}/domain', json=payload)
    assert saved.status_code == 200
    assert not DomainService.domain_has_execution(saved.get_json()['domain'])
    assert not (temp_project_dir / 'domain_export.json').exists()
    executed = client.post('/api/domains/export', json={
        'project_key': PROJECT, 'geojson': _domain(),
        'collection_config': {'mode': 'archive', 'start_time': '2026-04-01T00:00:00Z'},
    })
    assert executed.status_code == 200
    domain = executed.get_json()['domain']
    assert DomainService.domain_has_execution(domain)
    assert domain['executed_at'] != payload['executed_at']
    assert domain['selected_layer_keys'] == ['area']
    assert DomainService.get_domain(PROJECT) == domain
    manifest = json.loads((temp_project_dir/'manifest.json').read_text())
    assert manifest['domain']['executed_at'] == domain['executed_at']


def test_changed_selection_invalidates_execution_unchanged_config_save_preserves_it(client, temp_project_dir):
    executed = DomainService.export_domain(_domain(), {'mode': 'archive'}, PROJECT)['domain']
    repaint = _domain()
    repaint['features'][0]['properties']['color'] = '#f00'
    config = {'mode': 'archive', 'start_time': '2026-05-01T00:00:00Z'}
    saved = client.post(f'/api/domains/projects/{PROJECT}/domain', json={
        'geojson': repaint, 'collection_config': config,
    }).get_json()['domain']
    assert saved['executed_at'] == executed['executed_at']
    assert json.loads((temp_project_dir/'domain_export.json').read_text())['collection_config'] == config
    changed = client.post('/api/domains/save-layers', json={
        'project_key': PROJECT, 'selected': _domain(-96), 'selected_layer_keys': ['new'],
    })
    assert changed.status_code == 200
    assert not DomainService.domain_has_execution(changed.get_json()['domain'])
    assert not (temp_project_dir/'domain_export.json').exists()
    assert json.loads((temp_project_dir/'manifest.json').read_text())['domain']['executed_at'] is None


@pytest.mark.parametrize('geometry', [
    None,
    {'type': 'Point', 'coordinates': [True, 35]},
    {'type': 'Point', 'coordinates': [float('nan'), 35]},
    {'type': 'Point', 'coordinates': [-200, 35]},
    {'type': 'LineString', 'coordinates': [[-98, 35]]},
    {'type': 'Polygon', 'coordinates': [[[-98, 35], [-97, 36], [-98, 36], [-97, 35], [-98, 35]]]},
    {'type': 'Polygon', 'coordinates': [[[-98, 35], [-97, 35], [-97, 36], [-98, 36]]]},
])
def test_malformed_domains_return_400_without_replacing_execution(client, temp_project_dir, geometry):
    DomainService.export_domain(_domain(), {}, PROJECT)
    before = (temp_project_dir/'domain_selection.json').read_bytes()
    payload = _domain()
    payload['features'][0]['geometry'] = geometry
    for endpoint, data in (
        (f'/api/domains/projects/{PROJECT}/domain', {'geojson': payload}),
        ('/api/domains/export', {'project_key': PROJECT, 'geojson': payload}),
    ):
        response = client.post(endpoint, json=data)
        assert response.status_code == 400, response.get_json()
        assert (temp_project_dir/'domain_selection.json').read_bytes() == before


def test_geometry_collection_depth_is_bounded():
    from backend_api.utils.geojson_limits import validate_geojson_limits, GeoJsonLimitError
    geometry = {'type': 'Point', 'coordinates': [-98, 35]}
    for _ in range(30):
        geometry = {'type': 'GeometryCollection', 'geometries': [geometry]}
    with pytest.raises(GeoJsonLimitError, match='nesting'):
        validate_geojson_limits({'type': 'Feature', 'geometry': geometry})


def test_invalid_replacement_upload_preserves_prior_file_and_manifest(client, temp_project_dir):
    def upload(content):
        return client.post('/api/domains/upload', data={
            'project_key': PROJECT, 'file': (io.BytesIO(content), 'domain.geojson'),
        }, content_type='multipart/form-data')
    good = json.dumps(_domain()).encode()
    assert upload(good).status_code == 200
    previous = (temp_project_dir/'manifest.json').read_bytes()
    assert upload(b'{"type":"FeatureCollection","features":[null]}').status_code == 400
    assert (temp_project_dir/'domain_files/domain.geojson').read_bytes() == good
    assert (temp_project_dir/'manifest.json').read_bytes() == previous


def test_domain_writes_do_not_create_unknown_projects(client, app):
    from backend_api.utils.project_config import get_project_dir
    response = client.post('/api/domains/projects/unknown/domain', json={'geojson': _domain()})
    assert response.status_code == 404
    assert not get_project_dir('unknown').exists()


def test_kmz_prefers_case_insensitive_document_over_first_auxiliary_member(tmp_path):
    from backend_api.utils.kml_parser import extract_kmz_content
    path = tmp_path/'input.kmz'
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('auxiliary.kml', '<auxiliary/>')
        archive.writestr('DOC.KML', '<main/>')
    assert extract_kmz_content(path) == '<main/>'


def test_capped_collection_filtered_records_have_retained_raw_evidence(temp_project_dir, monkeypatch):
    import backend_api.services.tweet_storage as storage
    monkeypatch.setattr(storage, 'MAX_TWEETS_PER_COLLECTION', 2)
    raw = [{'id': str(i)} for i in range(3)]
    collection = TweetStorage.save_collection(PROJECT, raw, [raw[-1]], {})
    assert TweetStorage.get_collection_tweets(PROJECT, collection, 'raw') == raw[:2]
    assert TweetStorage.get_collection_tweets(PROJECT, collection) == []
    metadata = TweetStorage.get_collection_metadata(PROJECT, collection)
    assert metadata['counts'] == {'raw': 2, 'filtered': 0}
    assert metadata['truncated'] is True


def test_finalization_blocks_late_append_and_preserves_raw_snapshot(temp_project_dir, monkeypatch):
    job = 'job_domain_integrity'
    raw = [{'id': 'one'}]
    TweetStorage.start_incremental_collection(PROJECT, job, {})
    TweetStorage.append_tweets_incremental(PROJECT, job, raw)
    original_save = TweetStorage.save_collection

    def save_after_late_callback(*args, **kwargs):
        assert TweetStorage.append_tweets_incremental(PROJECT, job, [{'id': 'late'}]) == 1
        return original_save(*args, **kwargs)

    monkeypatch.setattr(TweetStorage, 'save_collection', staticmethod(save_after_late_callback))
    collection = TweetStorage.finalize_incremental_collection(PROJECT, job, raw, {})
    assert TweetStorage.get_collection_tweets(PROJECT, collection, 'raw') == raw
    assert TweetStorage.append_tweets_incremental(PROJECT, job, [{'id': 'later'}]) == 0
    assert not (temp_project_dir/'tweets/in_progress'/job).exists()


def test_failed_finalization_leaves_raw_evidence_appendable(temp_project_dir, monkeypatch):
    job = 'job_save_failure'
    TweetStorage.start_incremental_collection(PROJECT, job, {})
    TweetStorage.append_tweets_incremental(PROJECT, job, [{'id': 'one'}])
    def fail(*args, **kwargs):
        raise OSError('simulated storage failure')
    monkeypatch.setattr(TweetStorage, 'save_collection', staticmethod(fail))
    with pytest.raises(OSError):
        TweetStorage.finalize_incremental_collection(PROJECT, job, [{'id': 'one'}], {})
    assert TweetStorage.append_tweets_incremental(PROJECT, job, [{'id': 'two'}]) == 2
    assert len(TweetStorage.get_in_progress_tweets(PROJECT, job)) == 2


def test_late_append_does_not_recreate_deleted_project(temp_project_dir):
    import shutil
    shutil.rmtree(temp_project_dir)
    assert TweetStorage.append_tweets_incremental(PROJECT, 'job_deleted', [{'id': 'one'}]) == 0
    assert not temp_project_dir.exists()


def test_failed_save_at_collection_cap_does_not_prune_prior_evidence(temp_project_dir, monkeypatch):
    import backend_api.services.tweet_storage as storage
    monkeypatch.setattr(storage, 'MAX_COLLECTIONS_PER_PROJECT', 1)
    tweet = {'id': 'retained'}
    retained = TweetStorage.save_collection(PROJECT, [tweet], [tweet], {})
    def fail(*args, **kwargs):
        raise OSError('simulated index write failure')
    monkeypatch.setattr(TweetStorage, '_save_index', staticmethod(fail))
    with pytest.raises(Exception, match='simulated index write failure'):
        TweetStorage.save_collection(PROJECT, [{'id': 'new'}], [{'id': 'new'}], {})
    assert TweetStorage.get_active_collection(PROJECT) == retained
    assert TweetStorage.get_collection_tweets(PROJECT, retained, 'raw') == [tweet]
    assert [c['id'] for c in TweetStorage.list_collections(PROJECT)] == [retained]


def test_selected_geometry_must_be_present_in_full_reload_document(client, temp_project_dir):
    response = client.post(f'/api/domains/projects/{PROJECT}/domain', json={
        'geojson': _domain(), 'full_geojson': _domain(-96),
    })
    assert response.status_code == 400
    assert not (temp_project_dir/'domain_selection.json').exists()


def test_shapefile_zip_without_declared_crs_is_rejected(tmp_path, monkeypatch):
    import geopandas as gpd
    from shapely.geometry import Point
    from backend_api.utils import geospatial_file_handler as handler
    path = tmp_path/'domain.zip'
    with zipfile.ZipFile(path, 'w') as archive:
        for suffix in ('shp', 'shx', 'dbf'):
            archive.writestr(f'domain.{suffix}', b'synthetic')
    monkeypatch.setattr(handler.gpd, 'read_file', lambda path: gpd.GeoDataFrame(geometry=[Point(-98, 35)]))
    data, error = handler.handle_shapefile_zip(str(path))
    assert data is None
    assert 'coordinate reference system' in error


def test_partially_invalid_kml_bundle_cannot_silently_shrink_domain(tmp_path):
    from backend_api.utils.geospatial_file_handler import handle_kml_zip
    path = tmp_path/'domain.zip'
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('good.kml', '<kml><Document><Placemark><Point><coordinates>-98,35</coordinates></Point></Placemark></Document></kml>')
        archive.writestr('broken.kml', '<kml>')
    data, error = handle_kml_zip(str(path))
    assert data is None
    assert 'not all selected files' in error


def test_empty_domain_request_cannot_clear_an_existing_execution(client, temp_project_dir):
    DomainService.export_domain(_domain(), {}, PROJECT)
    before = (temp_project_dir/'domain_selection.json').read_bytes()
    assert client.post(f'/api/domains/projects/{PROJECT}/domain', json={}).status_code == 400
    assert (temp_project_dir/'domain_selection.json').read_bytes() == before
