"""
API Endpoint Tests

Tests all TweetMapper API endpoints for correct behavior.
Designed to run without API keys using mocks.

Run with: pytest tests/test_endpoints.py -v
"""
import pytest
import json
import io
from pathlib import Path


def _seed_executed_domain(project_key: str = 'test-project-123'):
    from backend_api.services.domain_service import DomainService

    DomainService.set_domain(project_key, {
        'geojson': {
            'type': 'FeatureCollection',
            'features': [
                {
                    'type': 'Feature',
                    'properties': {},
                    'geometry': {'type': 'Point', 'coordinates': [-97.5, 35.5]},
                }
            ],
        },
        'selected_layer_keys': [],
        'executed_at': '2026-03-01T00:00:00Z',
    })


class TestHealthEndpoint:
    """Test /health endpoint"""
    
    @pytest.mark.api
    def test_health_returns_ok(self, client):
        """Health endpoint should return status ok"""
        response = client.get('/health')
        assert response.status_code == 200
        data = response.get_json()
        assert data['status'] == 'ok'
        assert data['service'] == 'tweetmapper-api'


class TestProjectsEndpoint:
    """Test /api/projects endpoints"""
    
    @pytest.mark.api
    def test_list_projects_empty(self, client):
        """Should return empty list when no projects exist"""
        response = client.get('/api/projects')
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert isinstance(data['projects'], list)
    
    @pytest.mark.api
    def test_create_project_success(self, client, sample_project):
        """Should create project with valid data"""
        response = client.post(
            '/api/projects',
            data=json.dumps(sample_project),
            content_type='application/json'
        )
        assert response.status_code == 201
        data = response.get_json()
        assert data['success'] is True
        assert 'project' in data
        assert data['project']['name'] == sample_project['name']

    @pytest.mark.api
    def test_create_project_duplicate_name_gets_unique_key(self, client):
        """Creating same project name twice should not collide on key/path."""
        payload = {'name': 'Duplicate Project'}

        first = client.post('/api/projects', data=json.dumps(payload), content_type='application/json')
        second = client.post('/api/projects', data=json.dumps(payload), content_type='application/json')

        assert first.status_code == 201
        assert second.status_code == 201

        first_key = first.get_json()['project']['key']
        second_key = second.get_json()['project']['key']

        assert first_key != second_key
        assert second_key.startswith(first_key)
    
    @pytest.mark.api
    def test_create_project_missing_name(self, client):
        """Should reject project without name"""
        response = client.post(
            '/api/projects',
            data=json.dumps({'description': 'No name'}),
            content_type='application/json'
        )
        assert response.status_code == 400
        data = response.get_json()
        assert data['success'] is False
        assert 'name' in data['error'].lower()
    
    @pytest.mark.api
    def test_get_project_not_found(self, client):
        """Should return 404 for non-existent project"""
        response = client.get('/api/projects/nonexistent-key')
        assert response.status_code == 404
        data = response.get_json()
        assert data['success'] is False
    
    @pytest.mark.api
    def test_get_project_success(self, client, temp_project_dir):
        """Should return project details"""
        response = client.get('/api/projects/test-project-123')
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert data['project']['name'] == 'Test Project'
    
    @pytest.mark.api
    def test_delete_project_not_found(self, client):
        """Should return 404 when deleting non-existent project"""
        response = client.delete('/api/projects/nonexistent-key')
        assert response.status_code == 404


class TestDomainsEndpoint:
    """Test /api/domains endpoints"""
    
    @pytest.mark.api
    def test_upload_no_file(self, client):
        """Should reject upload without file"""
        response = client.post('/api/domains/upload')
        assert response.status_code == 400
        data = response.get_json()
        assert data['success'] is False
        assert 'file' in data['error'].lower()
    
    @pytest.mark.api
    def test_upload_empty_filename(self, client):
        """Should reject upload with empty filename"""
        data = {'file': (io.BytesIO(b''), '')}
        response = client.post(
            '/api/domains/upload',
            data=data,
            content_type='multipart/form-data'
        )
        assert response.status_code == 400
    
    @pytest.mark.api
    def test_save_layers_success(self, client, sample_geojson, temp_project_dir):
        """Should save layers with valid GeoJSON"""
        response = client.post(
            '/api/domains/save-layers',
            data=json.dumps({
                'selected': sample_geojson,
                'selected_layer_keys': ['layer-1'],
                'project_key': 'test-project-123'
            }),
            content_type='application/json'
        )
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert data['count'] == 1
    
    @pytest.mark.api
    def test_save_layers_empty_features(self, client, temp_project_dir):
        """Should reject save with no features"""
        response = client.post(
            '/api/domains/save-layers',
            data=json.dumps({
                'selected': {'type': 'FeatureCollection', 'features': []},
                'selected_layer_keys': [],
                'project_key': 'test-project-123'
            }),
            content_type='application/json'
        )
        assert response.status_code == 400
        data = response.get_json()
        assert data['success'] is False
    
    @pytest.mark.api
    def test_export_no_geojson(self, client):
        """Should reject export without GeoJSON"""
        response = client.post(
            '/api/domains/export',
            data=json.dumps({}),
            content_type='application/json'
        )
        assert response.status_code == 400
        data = response.get_json()
        assert data['success'] is False
    
    @pytest.mark.api
    def test_export_success(self, client, sample_geojson, temp_project_dir):
        """Should export domain with valid data"""
        response = client.post(
            '/api/domains/export',
            data=json.dumps({
                'geojson': sample_geojson,
                'collection_config': {
                    'mode': 'realtime',
                    'start_time': '2025-01-01T00:00:00Z'
                },
                'project_key': 'test-project-123'
            }),
            content_type='application/json'
        )
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
    
    @pytest.mark.api
    def test_get_domain_not_found(self, client, temp_project_dir):
        """Should return 404 when no domain configured"""
        response = client.get('/api/domains/projects/test-project-123/domain')
        assert response.status_code == 404


class TestTweetsEndpoint:
    """Test /api/tweets endpoints"""
    
    @pytest.mark.api
    def test_collect_no_config(self, client):
        """Should reject collect without config"""
        response = client.post(
            '/api/tweets/collect',
            data=json.dumps({}),
            content_type='application/json'
        )
        assert response.status_code == 400
        data = response.get_json()
        assert data['success'] is False
    
    @pytest.mark.api
    @pytest.mark.requires_api_key
    def test_collect_with_config(self, client, mock_twitter_api, temp_project_dir):
        """Should collect tweets with valid config (mocked)"""
        _seed_executed_domain()
        # Configure mock to return a tweet within the domain bounds
        mock_twitter_api.return_value.search_tweets.return_value = [{
            "id": "t1",
            "text": "Tornado warning #tornado",
            "created_at": "2025-01-15T12:00:00Z",
            "author": {"id": "u1", "username": "spotter", "verified": False},
            "public_metrics": {"like_count": 10, "retweet_count": 1, "reply_count": 0, "quote_count": 0},
            "geo": {"coordinates": {"type": "Point", "coordinates": [-97.5, 35.5]}, "coordinate_source": "exact"},
            "media": [],
            "location_class": "exact"
        }]
        response = client.post(
            '/api/tweets/collect',
            data=json.dumps({
                'config': {
                    'project_key': 'test-project-123',
                    'max_results': 10,
                    'searches_per_minute': 5,
                    'hashtags': ['tornado'],
                    'start_time': '2025-01-01T00:00:00Z',
                    'domain_bounds': {
                        'west': -98.0,
                        'east': -97.0,
                        'south': 35.0,
                        'north': 36.0,
                    },
                }
            }),
            content_type='application/json'
        )
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
    
    @pytest.mark.api
    def test_get_tweets(self, client, temp_project_dir):
        """Should return tweets for project"""
        response = client.get('/api/tweets/test-project-123')
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert isinstance(data['tweets'], list)


class TestMapsEndpoint:
    """Test /api/maps endpoints"""
    
    @pytest.mark.api
    def test_generate_no_project_key(self, client):
        """Should reject generate without project key"""
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({}),
            content_type='application/json'
        )
        assert response.status_code == 400
        data = response.get_json()
        assert data['success'] is False
    
    @pytest.mark.api
    def test_generate_success(self, client, sample_geojson, temp_project_dir):
        """Should generate map with valid data"""
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'project_key': 'test-project-123',
                'domain_geojson': sample_geojson,
                'tweets': [],
                'basemap': 'OpenStreetMap',
                'zoom': 8
            }),
            content_type='application/json'
        )
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
    
    @pytest.mark.api
    def test_get_map_not_found(self, client):
        """Should return 404 for non-existent map"""
        response = client.get('/api/maps/nonexistent-map-id')
        assert response.status_code == 404


class TestExportEndpoint:
    """Test /api/export endpoints"""
    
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
    def test_export_shapefile_not_implemented(self, client, sample_geojson):
        """Shapefile export should indicate not implemented"""
        response = client.post(
            '/api/export/shapefile',
            data=json.dumps({'geojson': sample_geojson}),
            content_type='application/json'
        )
        assert response.status_code == 501
        data = response.get_json()
        assert data['success'] is False
        assert 'not supported' in data['error']
        assert data['supported_formats'] == ['geojson', 'json', 'kml', 'kmz', 'bundle']
        assert 'geojson' not in data
    
    @pytest.mark.api
    def test_export_geoserver_no_layer_name(self, client, sample_geojson):
        """Should reject GeoServer export without layer name"""
        response = client.post(
            '/api/export/geoserver',
            data=json.dumps({'geojson': sample_geojson}),
            content_type='application/json'
        )
        assert response.status_code == 400
        data = response.get_json()
        assert data['success'] is False
        assert 'layer' in data['error'].lower()
    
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
        # Either 503 (service unavailable) or success with mock
        assert response.status_code in [200, 503]


class TestPackageIncludes:
    """Test package-level includes/exports for backend modules."""

    @pytest.mark.api
    def test_services_package_exports_expected_modules(self):
        import importlib

        expected = {
            'project_service',
            'domain_service',
            'tweet_service',
            'map_service',
            'job_service',
            'tweet_storage',
        }

        for module_name in expected:
            module = importlib.import_module(f'backend_api.services.{module_name}')
            assert module is not None, f"Failed to import services module: {module_name}"

    @pytest.mark.api
    def test_routes_package_exposes_blueprint_modules(self):
        import importlib

        expected_modules = {'projects', 'domains', 'tweets', 'maps', 'export', 'jobs'}

        for module_name in expected_modules:
            module = importlib.import_module(f'backend_api.routes.{module_name}')
            assert module is not None, f"Failed to import routes module: {module_name}"
            assert hasattr(module, 'bp'), f"Route module missing blueprint: {module_name}"

    @pytest.mark.api
    def test_blueprint_registration_has_no_duplicates(self):
        from backend_api.app import create_app

        app = create_app()
        endpoint_names = [rule.endpoint for rule in app.url_map.iter_rules()]

        expected_endpoints = (
            'projects.list_projects',
            'domains.upload',
            'tweets.collect_tweets',
            'maps.generate_map',
            'export.export_geojson',
            'jobs.list_jobs',
        )

        for endpoint in expected_endpoints:
            assert endpoint_names.count(endpoint) == 1, f"Duplicate endpoint registration: {endpoint}"

    @pytest.mark.api
    def test_backend_services_package_exports_subpackages(self):
        import importlib

        expected = {'twitter_api_io_v2', 'geoserver'}

        for package_name in expected:
            package = importlib.import_module(f'backend_services.{package_name}')
            assert package is not None, f"Failed to import backend_services package: {package_name}"


# Run specific test categories
if __name__ == '__main__':
    pytest.main([__file__, '-v', '-m', 'api'])
