"""
Pytest Configuration and Fixtures

Provides shared fixtures for TweetMapper tests.
Tests are designed to work without API keys using mocks.
"""
import pytest
import sys
import os
import tempfile
import shutil
from pathlib import Path
from unittest.mock import MagicMock, patch

# Add project root to path
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))
sys.path.insert(0, str(project_root / 'backend_api'))


@pytest.fixture(autouse=True)
def isolated_archive_mirror(tmp_path, monkeypatch):
    """Direct provider/service tests must never write a developer's archive."""
    monkeypatch.setenv('TWEETMAPPER_ARCHIVE_DIR', str(tmp_path / 'archive'))


@pytest.fixture
def app():
    """Create Flask test application"""
    # Set test environment
    os.environ['FLASK_DEBUG'] = 'False'
    os.environ['FLASK_SECRET_KEY'] = 'test-secret-key-for-testing-only'
    # Configure a non-placeholder API key so the shared app starts cleanly
    # (no STARTUP_WARNINGS -> /health reports "ok"). Mirrors CI, which sets
    # TWITTERAPIIO_KEY=dummy, and makes a bare `pytest` run hermetic. Tests
    # that need the missing/degraded path manage their own env (see
    # test_new_behavior.py::test_health_degraded_without_api_key).
    os.environ['TWITTERAPIIO_KEY'] = 'test-twitterapiio-key'

    # Create temp directory for test projects
    temp_dir = tempfile.mkdtemp()
    os.environ['TWEETMAPPER_PROJECTS_DIR'] = temp_dir
    
    from backend_api.app import create_app
    app = create_app()
    app.config['TESTING'] = True
    
    yield app
    
    # Cleanup
    shutil.rmtree(temp_dir, ignore_errors=True)


@pytest.fixture
def client(app):
    """Create Flask test client"""
    client = app.test_client()
    original_open = client.open
    from backend_api.services.control_store import Actor, acquire_lease, project_state, register_project
    from backend_api.utils.project_config import get_project_dir
    actor = Actor(**original_open('/api/team/me').get_json()['actor'])

    def owner_open(*args, **kwargs):
        """Legacy business tests act as a prepared project owner.

        Collaboration security tests use app.test_client() directly, without
        this fixture, and exercise missing/stale/foreign credentials explicitly.
        """
        import re
        path = str(args[0]) if args else str(kwargs.get('path', ''))
        method = kwargs.get('method', 'GET').upper()
        if method in ('POST', 'PUT', 'PATCH', 'DELETE') and '/api/team/' not in path:
            body = kwargs.get('json') or kwargs.get('data') or {}
            if isinstance(body, (str, bytes)):
                import json
                try:
                    body = json.loads(body)
                except (ValueError, TypeError):
                    body = {}
            key = body.get('project_key') if isinstance(body, dict) else None
            if not key and isinstance(body, dict) and isinstance(body.get('config'), dict):
                key = body['config'].get('project_key')
            if not key:
                match = re.search(r'/api/(?:projects|damage|radar|streaming|jobs)/([^/?]+)', path)
                if not match:
                    match = re.search(r'/api/(?:domains/projects|maps/annotations|tweets)/([^/?]+)', path)
                key = match.group(1) if match else None
            try:
                if key and (get_project_dir(key) / 'manifest.json').is_file():
                    state = project_state(key, actor)
                    if state['owner_id'] is None:
                        state = register_project(key, actor)
                    if state['owner_id'] == actor.id:
                        lease = state.get('lease') or {}
                        if lease.get('actor_id') != actor.id:
                            state = acquire_lease(key, revision=state['revision'], actor=actor)
                            lease = state['lease']
                        headers = dict(kwargs.get('headers') or {})
                        headers.setdefault('If-Match', f'"{state["revision"]}"')
                        headers.setdefault('X-Project-Lease', lease['token'])
                        kwargs['headers'] = headers
            except Exception:
                # Malformed paths/payloads remain the API's validation concern.
                pass
        return original_open(*args, **kwargs)

    client.open = owner_open
    return client


@pytest.fixture
def sample_geojson():
    """Sample GeoJSON for testing"""
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[
                        [-97.5, 35.0],
                        [-97.0, 35.0],
                        [-97.0, 35.5],
                        [-97.5, 35.5],
                        [-97.5, 35.0]
                    ]]
                },
                "properties": {
                    "name": "Test Area",
                    "hazard_type": "tornado",
                    "hazard_probability": "10%"
                }
            }
        ]
    }


@pytest.fixture
def sample_project():
    """Sample project data for testing"""
    return {
        "name": "Test Project",
        "description": "A test project for API testing"
    }


@pytest.fixture
def sample_tweet():
    """Sample tweet data for testing"""
    return {
        "id": "test-tweet-1",
        "text": "Tornado spotted near Norman, OK! #okwx",
        "created_at": "2025-01-01T12:00:00Z",
        "author": {
            "id": "user-1",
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
            },
            "coordinate_source": "exact"
        },
        "location_class": "exact"
    }


@pytest.fixture
def sample_tweets():
    """Multiple sample tweets with different location classes for testing"""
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


@pytest.fixture
def synthetic_plottable_tweets():
    """
    Comprehensive synthetic tweet data with all location classes.
    All tweets have valid coordinates for plotting tests.
    Includes various edge cases: media, no media, high/low engagement, etc.
    """
    return [
        # EXACT location tweets - GPS-verified coordinates
        {
            "id": "exact-gps-1",
            "text": "🌪️ TORNADO ON THE GROUND! Interstate 35 near Moore, OK! Take shelter NOW! #okwx #tornado",
            "created_at": "2025-01-15T18:30:00Z",
            "author": {
                "id": "author-1",
                "username": "storm_chaser_pro",
                "name": "Storm Chaser Pro",
                "verified": True
            },
            "public_metrics": {
                "like_count": 2500,
                "retweet_count": 1200,
                "reply_count": 340,
                "quote_count": 89
            },
            "geo": {
                "coordinates": {
                    "type": "Point",
                    "coordinates": [-97.4864, 35.3384]  # Moore, OK
                },
                "coordinate_source": "gps"
            },
            "location_class": "exact",
            "media": [
                {"type": "video", "url": "https://example.com/tornado_video.mp4", "preview_url": "https://example.com/thumb.jpg"}
            ]
        },
        {
            "id": "exact-gps-2",
            "text": "Massive hail stones - baseball sized! My car is destroyed 😭 #txwx #hail",
            "created_at": "2025-01-15T18:45:00Z",
            "author": {
                "id": "author-2",
                "username": "weather_watcher",
                "name": "Weather Watcher",
                "verified": False
            },
            "public_metrics": {
                "like_count": 890,
                "retweet_count": 456,
                "reply_count": 78,
                "quote_count": 23
            },
            "geo": {
                "coordinates": {
                    "type": "Point",
                    "coordinates": [-96.7970, 32.7767]  # Dallas, TX
                },
                "coordinate_source": "gps"
            },
            "location_class": "exact",
            "media": [
                {"type": "photo", "url": "https://example.com/hail1.jpg"},
                {"type": "photo", "url": "https://example.com/hail2.jpg"}
            ]
        },
        {
            "id": "exact-gps-3",
            "text": "Funnel cloud forming west of town. Still elevated but rotating fast.",
            "created_at": "2025-01-15T19:00:00Z",
            "author": {
                "id": "author-3",
                "username": "nws_spotter",
                "name": "NWS Trained Spotter",
                "verified": True
            },
            "public_metrics": {
                "like_count": 345,
                "retweet_count": 189,
                "reply_count": 45,
                "quote_count": 12
            },
            "geo": {
                "coordinates": {
                    "type": "Point",
                    "coordinates": [-97.5164, 35.4676]  # Edmond, OK
                },
                "coordinate_source": "gps"
            },
            "location_class": "exact",
            "media": []
        },
        # APPROXIMATE location tweets - geocoded from location text
        {
            "id": "approx-geo-1",
            "text": "Trees down all over Norman. Power out for thousands. #okwx #storms",
            "created_at": "2025-01-15T19:15:00Z",
            "author": {
                "id": "author-4",
                "username": "norman_news",
                "name": "Norman News",
                "verified": True
            },
            "public_metrics": {
                "like_count": 567,
                "retweet_count": 234,
                "reply_count": 89,
                "quote_count": 34
            },
            "geo": {
                "coordinates": {
                    "type": "Point",
                    "coordinates": [-97.4395, 35.2226]  # Norman, OK (city center)
                },
                "coordinate_source": "geocoded"
            },
            "location_class": "approximate",
            "media": [
                {"type": "photo", "url": "https://example.com/trees_down.jpg"}
            ]
        },
        {
            "id": "approx-geo-2",
            "text": "Confirmed EF2 damage in Yukon area. Multiple structures damaged.",
            "created_at": "2025-01-15T19:30:00Z",
            "author": {
                "id": "author-5",
                "username": "damage_survey",
                "name": "Damage Survey Team",
                "verified": False
            },
            "public_metrics": {
                "like_count": 1234,
                "retweet_count": 678,
                "reply_count": 156,
                "quote_count": 45
            },
            "geo": {
                "coordinates": {
                    "type": "Point",
                    "coordinates": [-97.7625, 35.5067]  # Yukon, OK
                },
                "coordinate_source": "geocoded"
            },
            "location_class": "approximate",
            "media": [
                {"type": "photo", "url": "https://example.com/damage1.jpg"},
                {"type": "photo", "url": "https://example.com/damage2.jpg"},
                {"type": "photo", "url": "https://example.com/damage3.jpg"}
            ]
        },
        {
            "id": "approx-geo-3",
            "text": "Sirens going off in Midwest City. Taking shelter.",
            "created_at": "2025-01-15T19:45:00Z",
            "author": {
                "id": "author-6",
                "username": "local_resident",
                "name": "MWC Resident",
                "verified": False
            },
            "public_metrics": {
                "like_count": 45,
                "retweet_count": 12,
                "reply_count": 8,
                "quote_count": 2
            },
            "geo": {
                "coordinates": {
                    "type": "Point",
                    "coordinates": [-97.3967, 35.4495]  # Midwest City, OK
                },
                "coordinate_source": "geocoded"
            },
            "location_class": "approximate",
            "media": []
        },
        # UNKNOWN location tweets - coordinates inferred or uncertain
        {
            "id": "unknown-1",
            "text": "This storm is absolutely insane! Never seen anything like it! 😱",
            "created_at": "2025-01-15T20:00:00Z",
            "author": {
                "id": "author-7",
                "username": "random_person",
                "name": "Random Person",
                "verified": False
            },
            "public_metrics": {
                "like_count": 23,
                "retweet_count": 5,
                "reply_count": 3,
                "quote_count": 1
            },
            "geo": {
                "coordinates": {
                    "type": "Point",
                    "coordinates": [-97.5, 35.5]  # Generic OKC area
                },
                "coordinate_source": "inferred"
            },
            "location_class": "unknown",
            "media": []
        },
        {
            "id": "unknown-2",
            "text": "Pray for Oklahoma tonight. Stay safe everyone. #tornado",
            "created_at": "2025-01-15T20:15:00Z",
            "author": {
                "id": "author-8",
                "username": "concerned_citizen",
                "name": "Concerned Citizen",
                "verified": False
            },
            "public_metrics": {
                "like_count": 156,
                "retweet_count": 89,
                "reply_count": 45,
                "quote_count": 12
            },
            "geo": {
                "coordinates": {
                    "type": "Point",
                    "coordinates": [-97.5164, 35.4676]  # OKC metro
                },
                "coordinate_source": "profile_location"
            },
            "location_class": "unknown",
            "media": []
        },
        # Edge case: Tweet with 0 engagement
        {
            "id": "exact-zero-engagement",
            "text": "Testing emergency alert system #test",
            "created_at": "2025-01-15T20:30:00Z",
            "author": {
                "id": "author-9",
                "username": "test_account",
                "name": "Test",
                "verified": False
            },
            "public_metrics": {
                "like_count": 0,
                "retweet_count": 0,
                "reply_count": 0,
                "quote_count": 0
            },
            "geo": {
                "coordinates": {
                    "type": "Point",
                    "coordinates": [-97.3, 35.1]
                },
                "coordinate_source": "gps"
            },
            "location_class": "exact",
            "media": []
        },
        # Edge case: Very high engagement
        {
            "id": "exact-viral",
            "text": "BREAKING: Historic tornado outbreak in progress. Multiple violent tornadoes confirmed. TAKE SHELTER IMMEDIATELY!",
            "created_at": "2025-01-15T20:45:00Z",
            "author": {
                "id": "author-10",
                "username": "national_weather",
                "name": "National Weather Service",
                "verified": True
            },
            "public_metrics": {
                "like_count": 50000,
                "retweet_count": 35000,
                "reply_count": 8000,
                "quote_count": 2500
            },
            "geo": {
                "coordinates": {
                    "type": "Point",
                    "coordinates": [-97.5164, 35.4676]  # OKC
                },
                "coordinate_source": "gps"
            },
            "location_class": "exact",
            "media": [
                {"type": "video", "url": "https://example.com/radar_loop.mp4"}
            ]
        }
    ]


@pytest.fixture
def edge_case_tweets():
    """Edge case tweets for testing boundary conditions"""
    return [
        # Extreme coordinates (valid but at edges)
        {
            "id": "edge-extreme-lat",
            "text": "Testing extreme latitude",
            "created_at": "2025-01-15T12:00:00Z",
            "author": {"username": "test", "name": "Test", "verified": False},
            "public_metrics": {"like_count": 10, "retweet_count": 5},
            "geo": {
                "coordinates": {
                    "type": "Point",
                    "coordinates": [-97.5, 89.9]  # Near north pole
                }
            },
            "location_class": "exact"
        },
        # Very long text
        {
            "id": "edge-long-text",
            "text": "A" * 280 + " #tornado",  # Max Twitter length
            "created_at": "2025-01-15T12:00:00Z",
            "author": {"username": "test", "name": "Test", "verified": False},
            "public_metrics": {"like_count": 10, "retweet_count": 5},
            "geo": {
                "coordinates": {
                    "type": "Point",
                    "coordinates": [-97.5, 35.5]
                }
            },
            "location_class": "exact"
        },
        # Unicode in text
        {
            "id": "edge-unicode",
            "text": "🌪️🌀⛈️ TORNADO! 日本語テスト العربية тест #okwx",
            "created_at": "2025-01-15T12:00:00Z",
            "author": {"username": "international", "name": "国際 🌍", "verified": True},
            "public_metrics": {"like_count": 100, "retweet_count": 50},
            "geo": {
                "coordinates": {
                    "type": "Point",
                    "coordinates": [-97.5, 35.5]
                }
            },
            "location_class": "exact"
        },
        # Null/missing fields
        {
            "id": "edge-minimal",
            "text": "Minimal tweet",
            "created_at": "2025-01-15T12:00:00Z",
            "geo": {
                "coordinates": {
                    "type": "Point",
                    "coordinates": [-97.5, 35.5]
                }
            },
            "location_class": "unknown"
        },
        # Many media items
        {
            "id": "edge-many-media",
            "text": "Multiple photos",
            "created_at": "2025-01-15T12:00:00Z",
            "author": {"username": "photographer", "name": "Photo Guy", "verified": False},
            "public_metrics": {"like_count": 500, "retweet_count": 100},
            "geo": {
                "coordinates": {
                    "type": "Point",
                    "coordinates": [-97.5, 35.5]
                }
            },
            "location_class": "exact",
            "media": [
                {"type": "photo", "url": f"https://example.com/photo{i}.jpg"}
                for i in range(10)
            ]
        }
    ]


@pytest.fixture
def mock_twitter_api():
    """Mock Twitter API for tests that don't need real API calls"""
    with patch('backend_services.twitter_api_io_v2.domain_collector_v2.TwitterApiIOClient') as mock:
        mock_instance = MagicMock()
        mock_instance.search_tweets.return_value = []
        mock.return_value = mock_instance
        yield mock


@pytest.fixture
def mock_geoserver():
    """Mock GeoServer for tests that don't need real GeoServer"""
    with patch('backend_services.geoserver.export_service.GeoServerExportService') as mock:
        mock_instance = MagicMock()
        mock_instance.export_deployment_map.return_value = {
            'success': True,
            'layer_name': 'test_layer',
            'layer_url': 'http://localhost:8080/geoserver/test_layer'
        }
        mock.return_value = mock_instance
        yield mock


@pytest.fixture
def temp_project_dir(app):
    """Create a temporary project directory with manifest"""
    import json
    projects_dir = Path(os.environ.get('TWEETMAPPER_PROJECTS_DIR', '/tmp'))
    project_dir = projects_dir / 'test-project-123'
    project_dir.mkdir(parents=True, exist_ok=True)
    
    manifest = {
        "key": "test-project-123",
        "name": "Test Project",
        "description": "For testing",
        "created_at": "2025-01-01T00:00:00Z",
        "updated_at": "2025-01-01T00:00:00Z"
    }
    
    with open(project_dir / 'manifest.json', 'w') as f:
        json.dump(manifest, f)
    
    yield project_dir
    
    # Cleanup handled by app fixture


# Markers for test categories
def pytest_configure(config):
    """Register custom markers"""
    config.addinivalue_line("markers", "api: API endpoint tests")
    config.addinivalue_line("markers", "security: Security validation tests")
    config.addinivalue_line("markers", "integration: Integration tests")
    config.addinivalue_line("markers", "requires_api_key: Tests that require Twitter API key")
    config.addinivalue_line("markers", "requires_geoserver: Tests that require GeoServer")

