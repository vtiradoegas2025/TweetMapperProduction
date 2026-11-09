"""
Export Endpoint Tests

Tests all export endpoints including new KMZ/KML endpoints.

Run with: pytest tests/test_export_endpoints.py -v
"""
import pytest
import json
import zipfile
import io
import xml.etree.ElementTree as ET


@pytest.mark.parametrize('format', ['kml', 'kmz'])
def test_kml_download_preserves_zero_false_empty_and_escaped_attributes(client, format):
    geojson = {'type': 'FeatureCollection', 'features': [{
        'type': 'Feature',
        'geometry': {'type': 'Point', 'coordinates': [-97.45, 35.45]},
        'properties': {'zero': 0, 'false': False, 'empty': '', 'text': '<&', 'null': None},
    }]}
    response = client.post(f'/api/export/{format}', json={'geojson': geojson, 'filename': 'scalar-fidelity'})
    assert response.status_code == 200
    content = response.data
    if format == 'kmz':
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            assert archive.testzip() is None
            assert archive.namelist() == ['doc.kml']
            content = archive.read('doc.kml')
    namespace = {'k': 'http://www.opengis.net/kml/2.2'}
    root = ET.fromstring(content)
    values = {item.attrib['name']: item.findtext('k:value', namespaces=namespace)
              for item in root.findall('.//k:ExtendedData/k:Data', namespace)}
    assert values == {'zero': '0', 'false': 'False', 'empty': '', 'text': '<&'}
    assert b'&lt;&amp;' in content


class TestGeoJSONExport:
    """Test /api/export/geojson endpoint"""
    
    @pytest.mark.api
    def test_export_geojson_success(self, client, sample_geojson):
        """Should export GeoJSON successfully"""
        response = client.post(
            '/api/export/geojson',
            data=json.dumps({'geojson': sample_geojson}),
            content_type='application/json'
        )
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert data['feature_count'] == 1
    
    @pytest.mark.api
    def test_export_geojson_download(self, client, sample_geojson):
        """Should return downloadable GeoJSON file"""
        response = client.post(
            '/api/export/geojson',
            data=json.dumps({
                'geojson': sample_geojson,
                'filename': 'test_export',
                'download': True
            }),
            content_type='application/json'
        )
        assert response.status_code == 200
        assert 'application/geo+json' in response.content_type
        assert 'attachment' in response.headers.get('Content-Disposition', '')
    
    @pytest.mark.api
    def test_export_geojson_no_data(self, client):
        """Should reject export without GeoJSON"""
        response = client.post(
            '/api/export/geojson',
            data=json.dumps({}),
            content_type='application/json'
        )
        assert response.status_code == 400
        data = response.get_json()
        assert data['success'] is False


class TestJSONExport:
    """Test /api/export/json endpoint"""
    
    @pytest.mark.api
    def test_export_json_success(self, client):
        """Should export JSON successfully"""
        response = client.post(
            '/api/export/json',
            data=json.dumps({
                'data': {'key': 'value', 'nested': {'data': 123}},
                'filename': 'test'
            }),
            content_type='application/json'
        )
        assert response.status_code == 200
    
    @pytest.mark.api
    def test_export_json_download(self, client):
        """Should return downloadable JSON file"""
        response = client.post(
            '/api/export/json',
            data=json.dumps({
                'data': {'test': 'data'},
                'filename': 'test_export',
                'download': True
            }),
            content_type='application/json'
        )
        assert response.status_code == 200
        assert 'application/json' in response.content_type
        assert 'attachment' in response.headers.get('Content-Disposition', '')


class TestKMLExport:
    """Test /api/export/kml endpoint"""
    
    @pytest.mark.api
    def test_export_kml_success(self, client, sample_geojson):
        """Should export KML successfully"""
        response = client.post(
            '/api/export/kml',
            data=json.dumps({
                'geojson': sample_geojson,
                'filename': 'test_export',
                'name': 'Test Export'
            }),
            content_type='application/json'
        )
        assert response.status_code == 200
        assert 'application/vnd.google-earth.kml+xml' in response.content_type
        
        # Verify KML content
        kml_content = response.data.decode('utf-8')
        assert '<?xml version="1.0"' in kml_content
        assert '<kml xmlns=' in kml_content
        assert '<Document>' in kml_content
        assert '</kml>' in kml_content
    
    @pytest.mark.api
    def test_export_kml_contains_features(self, client, sample_geojson):
        """KML should contain the features from GeoJSON"""
        response = client.post(
            '/api/export/kml',
            data=json.dumps({
                'geojson': sample_geojson,
                'filename': 'test',
                'name': 'Test'
            }),
            content_type='application/json'
        )
        
        kml_content = response.data.decode('utf-8')
        assert '<Placemark>' in kml_content
        assert '<Polygon>' in kml_content
        assert '<coordinates>' in kml_content

    @pytest.mark.api
    def test_export_kml_contains_multiline_geometry(self, client):
        """MultiLineString geometries should not be emitted as empty Placemarks."""
        geojson = {
            'type': 'FeatureCollection',
            'features': [{
                'type': 'Feature',
                'geometry': {
                    'type': 'MultiLineString',
                    'coordinates': [
                        [[-97.0, 35.0], [-97.1, 35.1]],
                        [[-97.2, 35.2], [-97.3, 35.3]],
                    ],
                },
                'properties': {'name': 'two paths'},
            }],
        }
        response = client.post(
            '/api/export/kml',
            data=json.dumps({'geojson': geojson, 'filename': 'test', 'name': 'Test'}),
            content_type='application/json',
        )

        assert response.status_code == 200
        kml_content = response.data.decode('utf-8')
        assert '<MultiGeometry>' in kml_content
        assert kml_content.count('<LineString>') == 2
        assert '-97.0,35.0,0 -97.1,35.1,0' in kml_content
    
    @pytest.mark.api
    def test_export_kml_no_geojson(self, client):
        """Should reject KML export without GeoJSON"""
        response = client.post(
            '/api/export/kml',
            data=json.dumps({'filename': 'test'}),
            content_type='application/json'
        )
        assert response.status_code == 400


class TestKMZExport:
    """Test /api/export/kmz endpoint"""
    
    @pytest.mark.api
    def test_export_kmz_success(self, client, sample_geojson):
        """Should export KMZ successfully"""
        response = client.post(
            '/api/export/kmz',
            data=json.dumps({
                'geojson': sample_geojson,
                'filename': 'test_export',
                'name': 'Test Export'
            }),
            content_type='application/json'
        )
        assert response.status_code == 200
        assert 'application/vnd.google-earth.kmz' in response.content_type
    
    @pytest.mark.api
    def test_export_kmz_is_valid_zip(self, client, sample_geojson):
        """KMZ should be a valid ZIP file containing doc.kml"""
        response = client.post(
            '/api/export/kmz',
            data=json.dumps({
                'geojson': sample_geojson,
                'filename': 'test',
                'name': 'Test'
            }),
            content_type='application/json'
        )
        
        # Verify it's a valid ZIP
        kmz_buffer = io.BytesIO(response.data)
        with zipfile.ZipFile(kmz_buffer, 'r') as kmz:
            assert 'doc.kml' in kmz.namelist()
            
            # Verify the KML content inside
            kml_content = kmz.read('doc.kml').decode('utf-8')
            assert '<?xml version="1.0"' in kml_content
            assert '<kml xmlns=' in kml_content
    
    @pytest.mark.api
    def test_export_kmz_no_geojson(self, client):
        """Should reject KMZ export without GeoJSON"""
        response = client.post(
            '/api/export/kmz',
            data=json.dumps({'filename': 'test'}),
            content_type='application/json'
        )
        assert response.status_code == 400


class TestGeoServerExport:
    """Test /api/export/geoserver endpoint"""

    @pytest.mark.api
    def test_export_geoserver_no_geojson(self, client):
        """Should reject without GeoJSON"""
        response = client.post(
            '/api/export/geoserver',
            data=json.dumps({'layer_name': 'test'}),
            content_type='application/json'
        )
        assert response.status_code == 400

    @pytest.mark.api
    def test_export_geoserver_no_layer_name(self, client, sample_geojson):
        """Should reject without layer name"""
        response = client.post(
            '/api/export/geoserver',
            data=json.dumps({'geojson': sample_geojson}),
            content_type='application/json'
        )
        assert response.status_code == 400

    @pytest.mark.api
    @pytest.mark.requires_geoserver
    def test_export_geoserver_service_unavailable(self, client, sample_geojson):
        """Should indicate GeoServer not available when not configured"""
        response = client.post(
            '/api/export/geoserver',
            data=json.dumps({
                'geojson': sample_geojson,
                'layer_name': 'test_layer'
            }),
            content_type='application/json'
        )
        # Should return 503 or success with mock
        assert response.status_code in [200, 503]


def _publishable_tweet(tweet_id: str):
    """Build a tweet that has the geo coordinates needed for GeoServer export."""
    return {
        'id': tweet_id,
        'text': f'tweet {tweet_id}',
        'created_at': '2026-04-08T12:00:00Z',
        'author': {'username': 'tester'},
        'public_metrics': {'like_count': 10, 'retweet_count': 0},
        'geo': {
            'coordinates': {'type': 'Point', 'coordinates': [-97.5, 35.5]},
        },
        'location_class': 'exact',
    }


class TestGeoServerTweetsExport:
    """
    Test /api/export/geoserver/tweets — the new per-collection publish
    endpoint. Each successful publish updates the matching manifest
    tweet_collections[] entry's geoserver block AND appends an audit
    record to manifest.exports[].
    """

    @pytest.mark.api
    def test_rejects_missing_project_key(self, client):
        response = client.post(
            '/api/export/geoserver/tweets',
            data=json.dumps({'collection_id': 'col_xyz'}),
            content_type='application/json',
        )
        assert response.status_code == 400
        body = response.get_json()
        assert body['success'] is False
        assert 'project_key' in body['error']

    @pytest.mark.api
    def test_rejects_missing_collection_id(self, client):
        response = client.post(
            '/api/export/geoserver/tweets',
            data=json.dumps({'project_key': 'test-project-123'}),
            content_type='application/json',
        )
        assert response.status_code == 400
        body = response.get_json()
        assert body['success'] is False
        assert 'collection_id' in body['error']

    @pytest.mark.api
    def test_rejects_unknown_project(self, client, temp_project_dir):
        response = client.post(
            '/api/export/geoserver/tweets',
            data=json.dumps({
                'project_key': 'this-project-does-not-exist',
                'collection_id': 'col_anything',
            }),
            content_type='application/json',
        )
        assert response.status_code == 404

    @pytest.mark.api
    def test_rejects_unknown_collection(self, client, temp_project_dir):
        response = client.post(
            '/api/export/geoserver/tweets',
            data=json.dumps({
                'project_key': 'test-project-123',
                'collection_id': 'col_20260101T000000_abcdef',
            }),
            content_type='application/json',
        )
        assert response.status_code == 404
        body = response.get_json()
        assert body['success'] is False

    @pytest.mark.api
    def test_returns_503_when_geoserver_not_configured(
        self, client, temp_project_dir, monkeypatch
    ):
        """
        When the GeoServer env vars are missing the route must surface a
        503 with an actionable error pointing at the env var names.
        """
        from backend_api.services.tweet_storage import TweetStorage

        # Save a real collection so the route reaches the configuration
        # check rather than returning early on missing collection.
        collection_id = TweetStorage.save_collection(
            project_key='test-project-123',
            raw_tweets=[_publishable_tweet('p1')],
            filtered_tweets=[_publishable_tweet('p1')],
            config={'mode': 'archive', 'collection_source': 'archive'},
        )
        stored_index = json.loads(
            (temp_project_dir / 'tweets' / 'index.json').read_text(encoding='utf-8')
        )
        assert [entry['id'] for entry in stored_index['collections']] == [collection_id]

        monkeypatch.delenv('GEOSERVER_URL', raising=False)
        monkeypatch.delenv('GEOSERVER_USER', raising=False)
        monkeypatch.delenv('GEOSERVER_PASSWORD', raising=False)

        response = client.post(
            '/api/export/geoserver/tweets',
            data=json.dumps({
                'project_key': 'test-project-123',
                'collection_id': collection_id,
            }),
            content_type='application/json',
        )
        assert response.status_code == 503
        body = response.get_json()
        assert body['success'] is False
        assert 'GEOSERVER' in body['error']

    @pytest.mark.api
    def test_successful_publish_updates_manifest_entry(
        self, client, temp_project_dir, monkeypatch
    ):
        """
        Happy path: publish succeeds, the response carries the layer info,
        AND the manifest tweet_collections[] entry's geoserver block is
        populated. Mocks the GeoServer service so the test doesn't need
        a real GeoServer instance.
        """
        import json as _json
        from backend_api.services.tweet_storage import TweetStorage
        from backend_api.utils.project_config import get_project_dir
        from backend_api.routes import export as export_routes

        collection_id = TweetStorage.save_collection(
            project_key='test-project-123',
            raw_tweets=[_publishable_tweet('h1'), _publishable_tweet('h2')],
            filtered_tweets=[_publishable_tweet('h1'), _publishable_tweet('h2')],
            config={'mode': 'archive', 'collection_source': 'archive'},
        )

        # Make is_configured() return True so the route doesn't 503.
        monkeypatch.setenv('GEOSERVER_URL', 'https://geoserver.example')
        monkeypatch.setenv('GEOSERVER_USER', 'admin')
        monkeypatch.setenv('GEOSERVER_PASSWORD', 'secret')

        # Patch the export service to return success without touching the
        # network. The route reads the layer_url out of the result dict.
        class _FakeService:
            def export_tweets(self, tweets, layer_name, title=None, description=None):
                return {
                    'success': True,
                    'layer_name': layer_name,
                    'layer_url': f'https://geoserver.example/wms?LAYERS={layer_name}',
                    'wms_url': f'https://geoserver.example/wms?LAYERS={layer_name}',
                }

        monkeypatch.setattr(
            export_routes,
            'GeoServerExportService',
            lambda *_a, **_kw: _FakeService(),
        )

        response = client.post(
            '/api/export/geoserver/tweets',
            data=_json.dumps({
                'project_key': 'test-project-123',
                'collection_id': collection_id,
            }),
            content_type='application/json',
        )
        assert response.status_code == 200, response.get_json()
        body = response.get_json()
        assert body['success'] is True
        assert body['layer_name']
        assert body['layer_url'].startswith('https://geoserver.example')
        assert body['manifest_updated'] is True

        # Manifest entry now reflects the publication
        manifest_path = get_project_dir('test-project-123') / 'manifest.json'
        manifest = _json.loads(manifest_path.read_text())
        entry = next(
            e for e in manifest['tweet_collections'] if e['id'] == collection_id
        )
        assert entry['geoserver']['published'] is True
        assert entry['geoserver']['layer_name'] == body['layer_name']

        # And the audit trail in manifest.exports[]
        exports = manifest.get('exports') or []
        assert any(
            r.get('type') == 'tweets' and r.get('collection_id') == collection_id
            for r in exports
        )

    @pytest.mark.api
    def test_default_layer_name_includes_project_and_collection(
        self, client, temp_project_dir, monkeypatch
    ):
        """
        When the client doesn't supply layer_name, the route derives one
        from {project_slug}_{collection_id} (one layer per session — the
        user's design choice). Verify the default ends up reaching the
        export service so we have one layer per saved collection.
        """
        import json as _json
        from backend_api.services.tweet_storage import TweetStorage
        from backend_api.routes import export as export_routes

        collection_id = TweetStorage.save_collection(
            project_key='test-project-123',
            raw_tweets=[_publishable_tweet('d1')],
            filtered_tweets=[_publishable_tweet('d1')],
            config={'mode': 'archive', 'collection_source': 'archive'},
        )

        monkeypatch.setenv('GEOSERVER_URL', 'https://geoserver.example')
        monkeypatch.setenv('GEOSERVER_USER', 'admin')
        monkeypatch.setenv('GEOSERVER_PASSWORD', 'secret')

        captured = {}

        class _FakeService:
            def export_tweets(self, tweets, layer_name, title=None, description=None):
                captured['layer_name'] = layer_name
                captured['description'] = description
                return {
                    'success': True,
                    'layer_name': layer_name,
                    'layer_url': f'https://geoserver.example/wms?LAYERS={layer_name}',
                }

        monkeypatch.setattr(
            export_routes,
            'GeoServerExportService',
            lambda *_a, **_kw: _FakeService(),
        )

        client.post(
            '/api/export/geoserver/tweets',
            data=_json.dumps({
                'project_key': 'test-project-123',
                'collection_id': collection_id,
                'description': 'Field-reviewed storm reports',
            }),
            content_type='application/json',
        )

        # Default name should be lowercase, only [a-z0-9_], and include
        # both the project key (with dashes converted) and the collection id.
        assert 'layer_name' in captured
        assert 'test_project_123' in captured['layer_name']
        assert collection_id.lower() in captured['layer_name'].lower()
        assert '-' not in captured['layer_name']
        assert captured['description'] == 'Field-reviewed storm reports'

    @pytest.mark.api
    def test_publish_fails_when_collection_has_no_filtered_tweets(
        self, client, temp_project_dir, monkeypatch
    ):
        """
        A collection with zero filtered tweets can't be published — the
        layer would be empty. Surface a 400 instead of pushing an empty
        FeatureCollection to GeoServer.
        """
        import json as _json
        from backend_api.services.tweet_storage import TweetStorage

        collection_id = TweetStorage.save_collection(
            project_key='test-project-123',
            raw_tweets=[_publishable_tweet('e1')],
            filtered_tweets=[],
            config={'mode': 'archive', 'collection_source': 'archive'},
        )

        monkeypatch.setenv('GEOSERVER_URL', 'https://geoserver.example')
        monkeypatch.setenv('GEOSERVER_USER', 'admin')
        monkeypatch.setenv('GEOSERVER_PASSWORD', 'secret')

        response = client.post(
            '/api/export/geoserver/tweets',
            data=_json.dumps({
                'project_key': 'test-project-123',
                'collection_id': collection_id,
            }),
            content_type='application/json',
        )
        assert response.status_code == 400
        body = response.get_json()
        assert body['success'] is False
        assert 'no filtered tweets' in body['error'].lower()


class TestProjectDamageRadarExport:
    """Project exports for DAT and archived radar snapshots."""

    @staticmethod
    def _seed_damage_snapshot(project_dir, snapshot_id: str, label: str, attachments=None):
        snap_dir = project_dir / 'damage' / 'snapshots' / snapshot_id
        snap_dir.mkdir(parents=True, exist_ok=True)
        points = {
            'type': 'FeatureCollection',
            'features': [{
                'type': 'Feature',
                'geometry': {'type': 'Point', 'coordinates': [-97.0, 35.0]},
                'properties': {'objectid': 1, 'damage_txt': label},
            }],
        }
        empty = {'type': 'FeatureCollection', 'features': []}
        metadata = {
            'snapshot_id': snapshot_id,
            'created_at': '2026-06-30T12:00:00Z',
            'counts': {'points': 1, 'lines': 0, 'polygons': 0},
        }
        for name, fc in {'points': points, 'lines': empty, 'polygons': empty}.items():
            (snap_dir / f'{name}.geojson').write_text(json.dumps(fc), encoding='utf-8')
        (snap_dir / 'attachments.json').write_text(json.dumps(attachments or {}), encoding='utf-8')
        (snap_dir / 'metadata.json').write_text(json.dumps(metadata), encoding='utf-8')
        return metadata

    @staticmethod
    def _seed_radar_loop(project_dir):
        loop_id = 'rad_20260630T120000_abcdef'
        loop_dir = project_dir / 'radar' / 'loops' / loop_id
        (loop_dir / 'frames').mkdir(parents=True, exist_ok=True)
        (loop_dir / 'legends').mkdir(parents=True, exist_ok=True)
        (loop_dir / 'frames' / '000_reflectivity.png').write_bytes(b'\x89PNG\r\n\x1a\nframe')
        (loop_dir / 'legends' / 'reflectivity.png').write_bytes(b'\x89PNG\r\n\x1a\nlegend')
        manifest = {
            'loop_id': loop_id,
            'created_at': '2026-06-30T12:00:00Z',
            'site': 'KTLX',
            'tilt': 0.5,
            'fields': ['reflectivity'],
            'field_meta': {'reflectivity': {'legend': 'legends/reflectivity.png'}},
            'frames': [{
                'index': 0,
                'time_utc': '2026-06-30T12:00:00Z',
                'pngs': {'reflectivity': 'frames/000_reflectivity.png'},
            }],
            'frame_count': 1,
            'source': {
                'bucket': 'https://unidata-nexrad-level2.s3.amazonaws.com',
                'keys': ['2026/06/30/KTLX/KTLX20260630_120000_V06'],
            },
        }
        (loop_dir / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        index = {
            'loops': [{
                'loop_id': loop_id,
                'created_at': manifest['created_at'],
                'site': 'KTLX',
                'frame_count': 1,
                'fields': ['reflectivity'],
            }],
            'active_loop_id': loop_id,
        }
        radar_dir = project_dir / 'radar'
        radar_dir.mkdir(parents=True, exist_ok=True)
        (radar_dir / 'index.json').write_text(json.dumps(index), encoding='utf-8')
        return loop_id

    @pytest.mark.api
    def test_damage_export_uses_requested_snapshot(self, client, temp_project_dir):
        old_id = 'dat_20260630T120000_aaaaaa'
        new_id = 'dat_20260630T130000_bbbbbb'
        old_meta = self._seed_damage_snapshot(temp_project_dir, old_id, 'old pinned')
        new_meta = self._seed_damage_snapshot(temp_project_dir, new_id, 'new active')
        index = {
            'snapshots': [
                {'snapshot_id': old_id, 'created_at': old_meta['created_at'], 'counts': old_meta['counts']},
                {'snapshot_id': new_id, 'created_at': new_meta['created_at'], 'counts': new_meta['counts']},
            ],
            'active_snapshot_id': new_id,
        }
        (temp_project_dir / 'damage' / 'index.json').write_text(json.dumps(index), encoding='utf-8')

        response = client.get(f'/api/export/project/test-project-123/damage?snapshot_id={old_id}')
        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.data), 'r') as archive:
            metadata = json.loads(archive.read('damage/metadata.json').decode('utf-8'))
            points = json.loads(archive.read('damage/points.geojson').decode('utf-8'))
        assert metadata['snapshot_id'] == old_id
        assert points['features'][0]['properties']['damage_txt'] == 'old pinned'

    @pytest.mark.api
    def test_radar_export_contains_manifest_frames_legends_and_index(self, client, temp_project_dir):
        loop_id = self._seed_radar_loop(temp_project_dir)

        response = client.get(f'/api/export/project/test-project-123/radar?loop_id={loop_id}')
        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.data), 'r') as archive:
            names = set(archive.namelist())
            manifest = json.loads(archive.read(f'radar/loops/{loop_id}/manifest.json').decode('utf-8'))

        assert 'radar/index.json' in names
        assert f'radar/loops/{loop_id}/frames/000_reflectivity.png' in names
        assert f'radar/loops/{loop_id}/legends/reflectivity.png' in names
        assert manifest['source']['keys'] == ['2026/06/30/KTLX/KTLX20260630_120000_V06']

    @pytest.mark.api
    def test_bundle_contains_radar_assets_and_manifest_notes(self, client, temp_project_dir):
        loop_id = self._seed_radar_loop(temp_project_dir)

        response = client.get('/api/export/project/test-project-123/bundle')
        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.data), 'r') as archive:
            names = set(archive.namelist())
            readme = archive.read('README.txt').decode('utf-8')
            manifest = json.loads(archive.read('manifest.json').decode('utf-8'))

        assert 'radar/index.json' in names
        assert f'radar/loops/{loop_id}/manifest.json' in names
        assert f'radar/loops/{loop_id}/frames/000_reflectivity.png' in names
        assert f'radar/loops/{loop_id}/legends/reflectivity.png' in names
        assert 'source S3 keys' in readme
        assert 'not_included' in manifest['bundle_export']

    @pytest.mark.api
    def test_bundle_is_lossless_across_tweets_domain_map_dat_and_radar(
        self, client, temp_project_dir
    ):
        """A project handoff keeps exact records as well as GIS derivatives."""
        from backend_api.services.tweet_storage import TweetStorage

        located = _publishable_tweet('located')
        located['media'] = [{
            'type': 'photo',
            'url': 'https://pbs.twimg.com/media/full.jpg',
            'preview_image_url': 'https://pbs.twimg.com/media/preview.jpg',
            'alt_text': 'Tornado damage to a house',
        }]
        unlocated = {
            'id': 'unlocated',
            'text': 'Video report without coordinates',
            'author': {'username': 'reporter', 'profile_image_url': 'https://example.test/avatar.jpg'},
            'public_metrics': {'like_count': 4},
            'media': [{
                'type': 'video',
                'url': 'https://video.twimg.com/ext_tw_video/report.mp4',
                'preview_image_url': 'https://pbs.twimg.com/media/poster.jpg',
                'duration_ms': 4200,
            }],
        }
        collection_id = TweetStorage.save_collection(
            'test-project-123',
            raw_tweets=[located, unlocated],
            filtered_tweets=[located],
            config={'mode': 'archive', 'collection_source': 'archive'},
        )

        (temp_project_dir / 'domain_export.json').write_text(json.dumps({
            'spatial_domain': {'type': 'FeatureCollection', 'features': []},
            'collection_config': {'start_time': '2026-06-30T12:00:00Z'},
        }), encoding='utf-8')
        (temp_project_dir / 'domain_selection.json').write_text(json.dumps({
            'geojson': {'type': 'FeatureCollection', 'features': []},
            'selected_layer_keys': ['tornado:10'],
            'collection_config': {'start_time': '2026-06-30T12:00:00Z'},
        }), encoding='utf-8')
        (temp_project_dir / 'deployment_map_state.json').write_text(
            json.dumps({'center': [35.0, -97.0], 'zoom': 9}), encoding='utf-8'
        )
        (temp_project_dir / 'map_annotations.geojson').write_text(json.dumps({
            'type': 'FeatureCollection', 'features': [],
        }), encoding='utf-8')
        images = temp_project_dir / 'map_images'
        images.mkdir()
        (images / 'annotation_1.png').write_bytes(b'\x89PNG\r\n\x1a\nannotation')
        (temp_project_dir / 'annotations.json').write_text(json.dumps([{
            'id': 'annotation_1',
            'relative_path': 'map_images/annotation_1.png',
            'note': 'field photo',
        }]), encoding='utf-8')

        old_id = 'dat_20260630T120000_aaaaaa'
        active_id = 'dat_20260630T130000_bbbbbb'
        old_meta = self._seed_damage_snapshot(temp_project_dir, old_id, 'old snapshot')
        active_meta = self._seed_damage_snapshot(temp_project_dir, active_id, 'active snapshot')
        damage_dir = temp_project_dir / 'damage'
        (damage_dir / 'index.json').write_text(json.dumps({
            'snapshots': [
                {'snapshot_id': old_id, 'created_at': old_meta['created_at'], 'counts': old_meta['counts']},
                {'snapshot_id': active_id, 'created_at': active_meta['created_at'], 'counts': active_meta['counts']},
            ],
            'active_snapshot_id': active_id,
        }), encoding='utf-8')
        (damage_dir / 'sync_state.json').write_text(
            json.dumps({'active_snapshot_id': active_id}), encoding='utf-8'
        )
        loop_id = self._seed_radar_loop(temp_project_dir)

        protected_paths = [
            temp_project_dir / 'manifest.json',
            temp_project_dir / 'tweets' / 'collections' / collection_id / 'raw.jsonl',
            damage_dir / 'snapshots' / active_id / 'points.geojson',
            temp_project_dir / 'radar' / 'loops' / loop_id / 'frames' / '000_reflectivity.png',
        ]
        source_bytes_before = {path: path.read_bytes() for path in protected_paths}

        response = client.get('/api/export/project/test-project-123/bundle')

        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.data), 'r') as archive:
            assert archive.testzip() is None
            names = set(archive.namelist())
            assert len(names) == len(archive.namelist())
            raw_records = [
                json.loads(line)
                for line in archive.read(
                    f'tweets/collections/{collection_id}/raw.jsonl'
                ).decode('utf-8').splitlines()
            ]
            raw_geojson = json.loads(
                archive.read(f'tweets/collections/{collection_id}_raw.geojson')
            )
            active_points = json.loads(archive.read('damage/points.geojson'))

        assert {record['id'] for record in raw_records} == {'located', 'unlocated'}
        assert raw_records[1]['media'][0]['duration_ms'] == 4200
        assert len(raw_geojson['features']) == 1  # unlocated record remains in JSONL
        assert 'domain/domain_selection.json' in names
        assert 'domain/domain_export.json' in names
        assert 'map/image_annotations.json' in names
        assert 'map/map_images/annotation_1.png' in names
        assert 'damage/index.json' in names
        assert f'damage/snapshots/{old_id}/points.geojson' in names
        assert f'damage/snapshots/{active_id}/points.geojson' in names
        assert active_points['features'][0]['properties']['damage_txt'] == 'active snapshot'
        assert f'radar/loops/{loop_id}/frames/000_reflectivity.png' in names
        assert source_bytes_before == {path: path.read_bytes() for path in protected_paths}
        assert '_export_' in response.headers['Content-Disposition']
        assert '.zip' in response.headers['Content-Disposition']

    @pytest.mark.api
    def test_bundle_fails_instead_of_silently_skipping_missing_radar_asset(
        self, client, temp_project_dir
    ):
        loop_id = self._seed_radar_loop(temp_project_dir)
        missing = (
            temp_project_dir / 'radar' / 'loops' / loop_id
            / 'frames' / '000_reflectivity.png'
        )
        missing.unlink()

        response = client.get('/api/export/project/test-project-123/bundle')

        assert response.status_code == 404
        assert response.is_json

    @pytest.mark.api
    def test_bundle_fails_when_dat_index_references_missing_snapshot(
        self, client, temp_project_dir
    ):
        damage_dir = temp_project_dir / 'damage'
        damage_dir.mkdir(parents=True)
        missing_id = 'dat_20260630T120000_aaaaaa'
        (damage_dir / 'index.json').write_text(json.dumps({
            'snapshots': [{'snapshot_id': missing_id, 'created_at': '2026-06-30T12:00:00Z'}],
            'active_snapshot_id': missing_id,
        }), encoding='utf-8')

        response = client.get('/api/export/project/test-project-123/bundle')

        assert response.status_code == 404
        assert response.is_json

    @pytest.mark.api
    def test_damage_export_can_opt_in_attachment_binaries(self, client, temp_project_dir, monkeypatch):
        snapshot_id = 'dat_20260630T120000_aaaaaa'
        attachments = {
            '1': [{
                'id': 99,
                'name': 'survey photo.jpg',
                'content_type': 'image/jpeg',
                'size': 12,
                'url': 'https://services.dat.noaa.gov/arcgis/rest/services/x/FeatureServer/0/1/attachments/99',
            }],
        }
        meta = self._seed_damage_snapshot(temp_project_dir, snapshot_id, 'with photo', attachments=attachments)
        index = {
            'snapshots': [{'snapshot_id': snapshot_id, 'created_at': meta['created_at'], 'counts': meta['counts']}],
            'active_snapshot_id': snapshot_id,
        }
        (temp_project_dir / 'damage' / 'index.json').write_text(json.dumps(index), encoding='utf-8')

        class _FakeResponse:
            status_code = 200
            headers = {'Content-Type': 'image/jpeg', 'Content-Length': '12'}

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def raise_for_status(self):
                return None

            def iter_content(self, chunk_size=1024):
                yield b'fakejpegdata'

        class _FakeSession:
            def get(self, url, **kwargs):
                assert kwargs['stream'] is True
                assert kwargs['allow_redirects'] is False
                return _FakeResponse()

        import backend_api.services.damage_export as damage_export
        monkeypatch.setattr(damage_export.requests, 'Session', lambda: _FakeSession())

        response = client.get(
            f'/api/export/project/test-project-123/damage?snapshot_id={snapshot_id}&include_attachment_binaries=true'
        )
        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.data), 'r') as archive:
            names = set(archive.namelist())
            manifest = json.loads(archive.read('damage/attachments/binaries_manifest.json').decode('utf-8'))

        assert 'damage/attachments/files/1_99_survey_photo.jpg' in names
        assert manifest['downloaded'][0]['path'] == 'attachments/files/1_99_survey_photo.jpg'

    @pytest.mark.api
    def test_bundle_can_include_dat_attachment_binaries(
        self, client, temp_project_dir, monkeypatch
    ):
        snapshot_id = 'dat_20260630T120000_aaaaaa'
        attachments = {
            '1': [{
                'id': 99,
                'name': 'survey photo.jpg',
                'content_type': 'image/jpeg',
                'size': 12,
                'url': 'https://services.dat.noaa.gov/arcgis/rest/services/x/FeatureServer/0/1/attachments/99',
            }],
        }
        meta = self._seed_damage_snapshot(
            temp_project_dir, snapshot_id, 'with bundled photo', attachments=attachments
        )
        (temp_project_dir / 'damage' / 'index.json').write_text(json.dumps({
            'snapshots': [{
                'snapshot_id': snapshot_id,
                'created_at': meta['created_at'],
                'counts': meta['counts'],
            }],
            'active_snapshot_id': snapshot_id,
        }), encoding='utf-8')

        class _FakeResponse:
            status_code = 200
            headers = {'Content-Type': 'image/jpeg', 'Content-Length': '12'}

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def raise_for_status(self):
                return None

            def iter_content(self, chunk_size=1024):
                yield b'fakejpegdata'

        class _FakeSession:
            def get(self, url, **kwargs):
                return _FakeResponse()

        import backend_api.services.damage_export as damage_export
        monkeypatch.setattr(damage_export.requests, 'Session', lambda: _FakeSession())

        response = client.get(
            '/api/export/project/test-project-123/bundle?include_dat_attachment_binaries=true'
        )

        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.data), 'r') as archive:
            names = set(archive.namelist())
            binary_manifest = json.loads(
                archive.read('damage/attachments/binaries_manifest.json')
            )
        assert 'damage/attachments/files/1_99_survey_photo.jpg' in names
        assert (
            f'damage/snapshots/{snapshot_id}/attachments/files/1_99_survey_photo.jpg'
            in names
        )
        assert binary_manifest['total_downloaded_bytes'] == 12

    @pytest.mark.api
    def test_attachment_binary_export_skips_off_host_urls(self):
        from backend_api.services.damage_export import damage_export_files

        snapshot = {
            'layers': {},
            'attachments': {
                '1': [{
                    'id': 1,
                    'name': 'bad.jpg',
                    'content_type': 'image/jpeg',
                    'size': 1,
                    'url': 'https://example.com/bad.jpg',
                }],
            },
        }
        files = damage_export_files(snapshot, include_attachment_binaries=True)
        manifest = json.loads(files['attachments/binaries_manifest.json'])

        assert not any(path.startswith('attachments/files/') for path in files)
        assert 'allow-listed' in manifest['skipped'][0]['reason']


class TestProjectLogExport:
    """Test project audit log export endpoints."""

    @pytest.mark.api
    def test_export_project_logs_summary(self, client, temp_project_dir):
        from backend_api.services.audit_log_service import AuditLogService

        AuditLogService.record_event(
            project_key='test-project-123',
            event={
                'operation': 'maps.save_state',
                'http_method': 'POST',
                'path': '/api/maps/save-state',
                'status_code': 200,
                'event_type': 'action',
            },
        )
        AuditLogService.record_event(
            project_key='test-project-123',
            event={
                'operation': 'tweets.collect_tweets',
                'http_method': 'POST',
                'path': '/api/tweets/collect',
                'status_code': 500,
                'event_type': 'error',
            },
        )

        response = client.get('/api/export/project/test-project-123/logs/summary')
        assert response.status_code == 200
        payload = response.get_json()
        assert payload['success'] is True
        assert payload['summary']['counts']['total'] >= 2
        assert payload['summary']['counts']['errors'] >= 1

    @pytest.mark.api
    def test_export_project_logs_jsonl(self, client, temp_project_dir):
        from backend_api.services.audit_log_service import AuditLogService

        AuditLogService.record_event(
            project_key='test-project-123',
            event={
                'operation': 'export.export_project_bundle',
                'http_method': 'GET',
                'path': '/api/export/project/test-project-123/bundle',
                'status_code': 200,
                'event_type': 'action',
            },
        )

        response = client.get('/api/export/project/test-project-123/logs?format=jsonl')
        assert response.status_code == 200
        assert 'application/x-ndjson' in response.content_type
        assert 'attachment' in response.headers.get('Content-Disposition', '')
        assert response.data.decode('utf-8').strip() != ''

    @pytest.mark.api
    def test_export_project_logs_zip_contains_summary_and_events(self, client, temp_project_dir):
        from backend_api.services.audit_log_service import AuditLogService

        AuditLogService.record_event(
            project_key='test-project-123',
            event={
                'operation': 'maps.generate_map',
                'http_method': 'POST',
                'path': '/api/maps/generate',
                'status_code': 200,
                'event_type': 'action',
            },
        )

        response = client.get('/api/export/project/test-project-123/logs?format=zip')
        assert response.status_code == 200
        assert 'application/zip' in response.content_type

        with zipfile.ZipFile(io.BytesIO(response.data), 'r') as archive:
            names = archive.namelist()
            assert 'logs/events.jsonl' in names
            assert 'logs/summary.json' in names
            summary = json.loads(archive.read('logs/summary.json').decode('utf-8'))
            assert summary['project_key'] == 'test-project-123'

    @pytest.mark.api
    def test_export_project_logs_invalid_since_returns_400(self, client, temp_project_dir):
        response = client.get('/api/export/project/test-project-123/logs?since=not-a-date')
        assert response.status_code == 400
        payload = response.get_json()
        assert payload['success'] is False
        assert 'since' in payload['error'].lower()


class TestKMLConversion:
    """Test KML conversion for different geometry types"""
    
    @pytest.mark.api
    def test_point_geometry(self, client):
        """Should handle Point geometry"""
        geojson = {
            "type": "FeatureCollection",
            "features": [{
                "type": "Feature",
                "geometry": {
                    "type": "Point",
                    "coordinates": [-97.5, 35.0]
                },
                "properties": {"name": "Test Point"}
            }]
        }
        
        response = client.post(
            '/api/export/kml',
            data=json.dumps({'geojson': geojson, 'filename': 'test'}),
            content_type='application/json'
        )
        
        assert response.status_code == 200
        kml = response.data.decode('utf-8')
        assert '<Point>' in kml
        assert '-97.5,35.0,0' in kml
    
    @pytest.mark.api
    def test_linestring_geometry(self, client):
        """Should handle LineString geometry"""
        geojson = {
            "type": "FeatureCollection",
            "features": [{
                "type": "Feature",
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[-97.5, 35.0], [-97.0, 35.5]]
                },
                "properties": {"name": "Test Line"}
            }]
        }
        
        response = client.post(
            '/api/export/kml',
            data=json.dumps({'geojson': geojson, 'filename': 'test'}),
            content_type='application/json'
        )
        
        assert response.status_code == 200
        kml = response.data.decode('utf-8')
        assert '<LineString>' in kml
    
    @pytest.mark.api
    def test_polygon_geometry(self, client, sample_geojson):
        """Should handle Polygon geometry"""
        response = client.post(
            '/api/export/kml',
            data=json.dumps({'geojson': sample_geojson, 'filename': 'test'}),
            content_type='application/json'
        )
        
        assert response.status_code == 200
        kml = response.data.decode('utf-8')
        assert '<Polygon>' in kml
        assert '<outerBoundaryIs>' in kml
        assert '<LinearRing>' in kml


# Run export tests
if __name__ == '__main__':
    pytest.main([__file__, '-v', '-m', 'api'])
