"""
Tweet Export Tests

Tests for the tweet export endpoint with location_class filtering.

Run with: pytest tests/test_tweet_export.py -v
"""
import pytest
import json


@pytest.fixture
def sample_tweets():
    """Sample tweets with different location classes for testing"""
    return [
        {
            "id": "tweet-exact-1",
            "text": "Tornado spotted near downtown!",
            "created_at": "2025-01-01T12:00:00Z",
            "author": {
                "username": "storm_chaser",
                "name": "Storm Chaser",
                "verified": True
            },
            "public_metrics": {
                "like_count": 150,
                "retweet_count": 50
            },
            "geo": {
                "coordinates": {
                    "type": "Point",
                    "coordinates": [-97.4, 35.2]
                }
            },
            "location_class": "exact",
            "media": [
                {"type": "photo", "url": "https://example.com/photo1.jpg"}
            ]
        },
        {
            "id": "tweet-exact-2",
            "text": "Large hail falling now!",
            "created_at": "2025-01-01T12:05:00Z",
            "author": {
                "username": "wx_watcher",
                "name": "Weather Watcher",
                "verified": False
            },
            "public_metrics": {
                "like_count": 75,
                "retweet_count": 25
            },
            "geo": {
                "coordinates": {
                    "type": "Point",
                    "coordinates": [-97.5, 35.3]
                }
            },
            "location_class": "exact"
        },
        {
            "id": "tweet-approx-1",
            "text": "Storm damage in the area",
            "created_at": "2025-01-01T12:10:00Z",
            "author": {
                "username": "local_news",
                "name": "Local News",
                "verified": True
            },
            "public_metrics": {
                "like_count": 200,
                "retweet_count": 100
            },
            "geo": {
                "coordinates": {
                    "type": "Point",
                    "coordinates": [-97.6, 35.4]
                }
            },
            "location_class": "approximate"
        },
        {
            "id": "tweet-unknown-1",
            "text": "Scary weather today!",
            "created_at": "2025-01-01T12:15:00Z",
            "author": {
                "username": "random_user",
                "name": "Random User",
                "verified": False
            },
            "public_metrics": {
                "like_count": 10,
                "retweet_count": 2
            },
            "location_class": "unknown"
        },
        {
            "id": "tweet-unknown-2",
            "text": "Power out everywhere",
            "created_at": "2025-01-01T12:20:00Z",
            "author": {
                "username": "another_user",
                "name": "Another User",
                "verified": False
            },
            "public_metrics": {
                "like_count": 5,
                "retweet_count": 1
            },
            "location_class": "unknown"
        }
    ]


class TestTweetExportEndpoint:
    """Test /api/export/tweets endpoint"""
    
    @pytest.mark.api
    def test_export_all_tweets_geojson(self, client, sample_tweets):
        """Should export all tweets as GeoJSON"""
        response = client.post(
            '/api/export/tweets',
            data=json.dumps({
                'tweets': sample_tweets,
                'location_class': 'all',
                'format': 'geojson',
                'download': False
            }),
            content_type='application/json'
        )
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        # Only tweets with coordinates should be in GeoJSON
        # 3 tweets have coordinates (2 exact, 1 approx)
        assert data['tweet_count'] == 3
        assert data['total_tweets'] == 5
    
    @pytest.mark.api
    def test_export_exact_only_geojson(self, client, sample_tweets):
        """Should filter to exact location tweets only"""
        response = client.post(
            '/api/export/tweets',
            data=json.dumps({
                'tweets': sample_tweets,
                'location_class': 'exact',
                'format': 'geojson',
                'download': False
            }),
            content_type='application/json'
        )
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert data['tweet_count'] == 2  # Only exact tweets with coords
    
    @pytest.mark.api
    def test_export_approximate_only_geojson(self, client, sample_tweets):
        """Should filter to approximate location tweets only"""
        response = client.post(
            '/api/export/tweets',
            data=json.dumps({
                'tweets': sample_tweets,
                'location_class': 'approximate',
                'format': 'geojson',
                'download': False
            }),
            content_type='application/json'
        )
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert data['tweet_count'] == 1  # Only approximate tweets with coords
    
    @pytest.mark.api
    def test_export_unknown_geojson(self, client, sample_tweets):
        """Should filter to unknown location tweets"""
        response = client.post(
            '/api/export/tweets',
            data=json.dumps({
                'tweets': sample_tweets,
                'location_class': 'unknown',
                'format': 'geojson',
                'download': False
            }),
            content_type='application/json'
        )
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        # Unknown tweets don't have coordinates, so 0 in GeoJSON
        assert data['tweet_count'] == 0
    
    @pytest.mark.api
    def test_export_all_tweets_json(self, client, sample_tweets):
        """Should export all tweets as JSON with summary"""
        response = client.post(
            '/api/export/tweets',
            data=json.dumps({
                'tweets': sample_tweets,
                'location_class': 'all',
                'format': 'json',
                'download': False
            }),
            content_type='application/json'
        )
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert 'data' in data
        export_data = data['data']
        
        # Check summary
        assert 'summary' in export_data
        summary = export_data['summary']
        assert summary['total_count'] == 5
        assert summary['location_breakdown']['exact'] == 2
        assert summary['location_breakdown']['approximate'] == 1
        assert summary['location_breakdown']['unknown'] == 2
    
    @pytest.mark.api
    def test_export_tweets_download_geojson(self, client, sample_tweets):
        """Should return downloadable GeoJSON file"""
        response = client.post(
            '/api/export/tweets',
            data=json.dumps({
                'tweets': sample_tweets,
                'location_class': 'all',
                'format': 'geojson',
                'filename': 'test_tweets',
                'download': True
            }),
            content_type='application/json'
        )
        assert response.status_code == 200
        assert 'application/geo+json' in response.content_type
        assert 'attachment' in response.headers.get('Content-Disposition', '')
        assert 'test_tweets.geojson' in response.headers.get('Content-Disposition', '')
    
    @pytest.mark.api
    def test_export_tweets_download_json(self, client, sample_tweets):
        """Should return downloadable JSON file"""
        response = client.post(
            '/api/export/tweets',
            data=json.dumps({
                'tweets': sample_tweets,
                'location_class': 'all',
                'format': 'json',
                'filename': 'test_tweets',
                'download': True
            }),
            content_type='application/json'
        )
        assert response.status_code == 200
        assert 'application/json' in response.content_type
        assert 'attachment' in response.headers.get('Content-Disposition', '')
    
    @pytest.mark.api
    def test_export_tweets_no_tweets(self, client):
        """Should return error when no tweets provided"""
        response = client.post(
            '/api/export/tweets',
            data=json.dumps({
                'tweets': [],
                'location_class': 'all',
                'format': 'geojson'
            }),
            content_type='application/json'
        )
        assert response.status_code == 400
        data = response.get_json()
        assert data['success'] is False
        assert 'error' in data
    
    @pytest.mark.api
    def test_export_tweets_invalid_format(self, client, sample_tweets):
        """Should return error for invalid format"""
        response = client.post(
            '/api/export/tweets',
            data=json.dumps({
                'tweets': sample_tweets,
                'location_class': 'all',
                'format': 'invalid_format'
            }),
            content_type='application/json'
        )
        assert response.status_code == 400
        data = response.get_json()
        assert data['success'] is False
    
    @pytest.mark.api
    def test_export_tweets_include_media(self, client, sample_tweets):
        """Should include media in export when requested"""
        response = client.post(
            '/api/export/tweets',
            data=json.dumps({
                'tweets': sample_tweets,
                'location_class': 'exact',
                'format': 'geojson',
                'include_media': True,
                'download': False
            }),
            content_type='application/json'
        )
        assert response.status_code == 200
        data = response.get_json()
        
        geojson = data['geojson']
        features = geojson['features']
        
        # First exact tweet has media
        tweet_with_media = next(
            (f for f in features if f['properties'].get('id') == 'tweet-exact-1'),
            None
        )
        if tweet_with_media:
            # Flat GeoServer-compatible schema exposes media as scalar fields
            assert tweet_with_media['properties']['media_count'] >= 1
            assert tweet_with_media['properties']['has_photo'] is True


class TestTweetExportGeoJSONStructure:
    """Test the structure of exported GeoJSON"""
    
    @pytest.mark.api
    def test_geojson_feature_properties(self, client, sample_tweets):
        """GeoJSON features should have correct properties"""
        response = client.post(
            '/api/export/tweets',
            data=json.dumps({
                'tweets': sample_tweets,
                'location_class': 'all',
                'format': 'geojson',
                'download': False
            }),
            content_type='application/json'
        )
        
        data = response.get_json()
        geojson = data['geojson']
        
        assert geojson['type'] == 'FeatureCollection'
        assert 'features' in geojson
        
        if geojson['features']:
            feature = geojson['features'][0]
            assert feature['type'] == 'Feature'
            assert 'geometry' in feature
            assert 'properties' in feature
            
            props = feature['properties']
            assert 'id' in props
            assert 'text' in props
            assert 'username' in props
            assert 'location_class' in props
            assert 'likes' in props
    
    @pytest.mark.api
    def test_geojson_geometry_structure(self, client, sample_tweets):
        """GeoJSON geometry should be valid Point"""
        response = client.post(
            '/api/export/tweets',
            data=json.dumps({
                'tweets': sample_tweets,
                'location_class': 'exact',
                'format': 'geojson',
                'download': False
            }),
            content_type='application/json'
        )
        
        data = response.get_json()
        geojson = data['geojson']
        
        for feature in geojson['features']:
            geometry = feature['geometry']
            assert geometry['type'] == 'Point'
            assert 'coordinates' in geometry
            coords = geometry['coordinates']
            assert len(coords) == 2
            assert isinstance(coords[0], (int, float))  # longitude
            assert isinstance(coords[1], (int, float))  # latitude


# Run tweet export tests
if __name__ == '__main__':
    pytest.main([__file__, '-v', '-m', 'api'])

