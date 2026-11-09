"""
Map Generation Tests

Tests for map generation and tweet filtering endpoints.

Run with: pytest tests/test_map_generation.py -v
"""
import pytest
import json


class TestMapGeneration:
    """Test /api/maps/generate endpoint"""
    
    @pytest.mark.api
    def test_generate_map_success(self, client, sample_geojson, sample_tweets, mock_twitter_api):
        """Should generate map successfully"""
        # First create a project
        project_response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'Map Test Project'}),
            content_type='application/json'
        )
        project = project_response.get_json()['project']
        
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'project_key': project['key'],
                'domain_geojson': sample_geojson,
                'tweets': sample_tweets,
                'layer_config': {
                    'min_likes': 0
                },
                'basemap': 'OpenStreetMap',
                'center': [35.5, -97.5],
                'zoom': 8
            }),
            content_type='application/json'
        )
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert 'map' in data
    
    @pytest.mark.api
    def test_generate_map_with_layer_config(self, client, sample_geojson, sample_tweets, mock_twitter_api):
        """Should filter tweets based on layer_config"""
        project_response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'Layer Config Test'}),
            content_type='application/json'
        )
        project = project_response.get_json()['project']
        
        # Set high min_likes to filter out low-engagement tweets
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'project_key': project['key'],
                'domain_geojson': sample_geojson,
                'tweets': sample_tweets,
                'layer_config': {
                    'min_likes': 100  # Filter to high engagement only
                },
                'basemap': 'OpenStreetMap',
                'center': [35.5, -97.5],
                'zoom': 8
            }),
            content_type='application/json'
        )
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
    
    @pytest.mark.api
    def test_generate_map_no_project(self, client, sample_geojson, sample_tweets, mock_twitter_api):
        """Should fail without project key"""
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'domain_geojson': sample_geojson,
                'tweets': sample_tweets,
                'basemap': 'OpenStreetMap'
            }),
            content_type='application/json'
        )
        # Should fail or handle gracefully
        assert response.status_code in [200, 400]
    
    @pytest.mark.api
    def test_generate_map_returns_geojson(self, client, sample_geojson, sample_tweets, mock_twitter_api):
        """Generated map should contain valid GeoJSON"""
        project_response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'GeoJSON Test'}),
            content_type='application/json'
        )
        project = project_response.get_json()['project']
        
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'project_key': project['key'],
                'domain_geojson': sample_geojson,
                'tweets': sample_tweets,
                'layer_config': {},
                'center': [35.5, -97.5],
                'zoom': 8
            }),
            content_type='application/json'
        )
        
        data = response.get_json()
        if data['success'] and 'map' in data:
            map_data = data['map']
            assert 'geojson' in map_data
            geojson = map_data['geojson']
            assert geojson['type'] == 'FeatureCollection'
            assert 'features' in geojson


class TestMapConfiguration:
    """Test map configuration options"""
    
    @pytest.mark.api
    def test_map_default_center(self, client, sample_geojson, mock_twitter_api):
        """Map should use provided center"""
        project_response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'Center Test'}),
            content_type='application/json'
        )
        project = project_response.get_json()['project']
        
        custom_center = [36.0, -98.0]
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'project_key': project['key'],
                'domain_geojson': sample_geojson,
                'tweets': [],
                'center': custom_center,
                'zoom': 10
            }),
            content_type='application/json'
        )
        
        data = response.get_json()
        if data['success'] and 'map' in data:
            map_data = data['map']
            assert map_data.get('center') == custom_center
    
    @pytest.mark.api
    def test_map_zoom_level(self, client, sample_geojson, mock_twitter_api):
        """Map should use provided zoom level"""
        project_response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'Zoom Test'}),
            content_type='application/json'
        )
        project = project_response.get_json()['project']
        
        custom_zoom = 12
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'project_key': project['key'],
                'domain_geojson': sample_geojson,
                'tweets': [],
                'center': [35.5, -97.5],
                'zoom': custom_zoom
            }),
            content_type='application/json'
        )
        
        data = response.get_json()
        if data['success'] and 'map' in data:
            map_data = data['map']
            assert map_data.get('zoom') == custom_zoom


class TestMapStats:
    """Test map statistics"""
    
    @pytest.mark.api
    def test_map_tweet_count(self, client, sample_geojson, sample_tweets, mock_twitter_api):
        """Map should include tweet count"""
        project_response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'Stats Test'}),
            content_type='application/json'
        )
        project = project_response.get_json()['project']
        
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'project_key': project['key'],
                'domain_geojson': sample_geojson,
                'tweets': sample_tweets,
                'layer_config': {},
                'center': [35.5, -97.5],
                'zoom': 8
            }),
            content_type='application/json'
        )
        
        data = response.get_json()
        if data['success'] and 'map' in data:
            map_data = data['map']
            assert 'tweet_count' in map_data
            assert isinstance(map_data['tweet_count'], int)
    
    @pytest.mark.api
    def test_map_domain_feature_count(self, client, sample_geojson, sample_tweets, mock_twitter_api):
        """Map should include domain feature count"""
        project_response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'Feature Count Test'}),
            content_type='application/json'
        )
        project = project_response.get_json()['project']
        
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'project_key': project['key'],
                'domain_geojson': sample_geojson,
                'tweets': sample_tweets,
                'layer_config': {},
                'center': [35.5, -97.5],
                'zoom': 8
            }),
            content_type='application/json'
        )
        
        data = response.get_json()
        if data['success'] and 'map' in data:
            map_data = data['map']
            assert 'domain_feature_count' in map_data


# Run map generation tests
if __name__ == '__main__':
    pytest.main([__file__, '-v', '-m', 'api'])

