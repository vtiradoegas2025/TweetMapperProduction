"""
Tests for Job Service and Map State Functionality

Tests background job management, map state saving/loading,
and tweet plotting capabilities.

Run with: pytest tests/test_jobs_and_map_state.py -v
"""
import pytest
import json
import time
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


class TestJobService:
    """Test background job service functionality"""
    
    @pytest.mark.api
    def test_job_create(self, client, temp_project_dir):
        """Should create a new job"""
        from backend_api.services.job_service import JobService, JobType, JobStatus
        
        job = JobService.create_job(
            'test-project-123',
            JobType.TWEET_COLLECTION,
            {'max_results': 100, 'hashtags': ['tornado']}
        )
        
        assert job['job_id'].startswith('job_')
        assert job['status'] == JobStatus.PENDING.value
        assert job['config']['max_results'] == 100
        assert job['project_key'] == 'test-project-123'
    
    @pytest.mark.api
    def test_job_status_transitions(self, client, temp_project_dir):
        """Should update job status correctly"""
        from backend_api.services.job_service import JobService, JobType, JobStatus
        
        job = JobService.create_job('test-project-123', JobType.TWEET_COLLECTION, {})
        job_id = job['job_id']
        
        # Pending -> Running
        updated = JobService.update_job_status(
            'test-project-123', job_id, JobStatus.RUNNING,
            progress={'current': 0, 'total': 100, 'message': 'Starting...'}
        )
        assert updated['status'] == 'running'
        assert updated['started_at'] is not None
        
        # Running -> Completed
        completed = JobService.update_job_status(
            'test-project-123', job_id, JobStatus.COMPLETED,
            result={'tweets': [], 'counts': {'raw': 50, 'filtered': 25}}
        )
        assert completed['status'] == 'completed'
        assert completed['completed_at'] is not None
        assert completed['result']['counts']['raw'] == 50
    
    @pytest.mark.api
    def test_job_get(self, client, temp_project_dir):
        """Should retrieve job by ID"""
        from backend_api.services.job_service import JobService, JobType
        
        created = JobService.create_job('test-project-123', JobType.TWEET_COLLECTION, {'test': True})
        
        retrieved = JobService.get_job('test-project-123', created['job_id'])
        
        assert retrieved is not None
        assert retrieved['job_id'] == created['job_id']
        assert retrieved['config']['test'] is True
    
    @pytest.mark.api
    def test_job_get_nonexistent(self, client, temp_project_dir):
        """Should return None for non-existent job"""
        from backend_api.services.job_service import JobService
        
        result = JobService.get_job('test-project-123', 'nonexistent-job-id')
        assert result is None
    
    @pytest.mark.api
    def test_job_list(self, client, temp_project_dir):
        """Should list all jobs for a project"""
        from backend_api.services.job_service import JobService, JobType
        
        # Create multiple jobs
        JobService.create_job('test-project-123', JobType.TWEET_COLLECTION, {'batch': 1})
        JobService.create_job('test-project-123', JobType.TWEET_COLLECTION, {'batch': 2})
        JobService.create_job('test-project-123', JobType.TWEET_COLLECTION, {'batch': 3})
        
        jobs = JobService.list_jobs('test-project-123')
        
        assert len(jobs) >= 3
        # Should be sorted by created_at descending (newest first)
        assert jobs[0]['config']['batch'] == 3
    
    @pytest.mark.api
    def test_job_list_filter_by_status(self, client, temp_project_dir):
        """Should filter jobs by status"""
        from backend_api.services.job_service import JobService, JobType, JobStatus
        
        # Create jobs with different statuses
        job1 = JobService.create_job('test-project-123', JobType.TWEET_COLLECTION, {'test': 1})
        job2 = JobService.create_job('test-project-123', JobType.TWEET_COLLECTION, {'test': 2})
        
        # Complete one job
        JobService.update_job_status('test-project-123', job1['job_id'], JobStatus.COMPLETED)
        
        # Filter by pending
        pending_jobs = JobService.list_jobs('test-project-123', status=JobStatus.PENDING)
        completed_jobs = JobService.list_jobs('test-project-123', status=JobStatus.COMPLETED)
        
        assert any(j['job_id'] == job2['job_id'] for j in pending_jobs)
        assert any(j['job_id'] == job1['job_id'] for j in completed_jobs)
    
    @pytest.mark.api
    def test_job_get_active(self, client, temp_project_dir):
        """Should get only active (pending/running) jobs"""
        from backend_api.services.job_service import JobService, JobType, JobStatus
        
        # Create jobs with different statuses
        pending = JobService.create_job('test-project-123', JobType.TWEET_COLLECTION, {})
        running = JobService.create_job('test-project-123', JobType.TWEET_COLLECTION, {})
        completed = JobService.create_job('test-project-123', JobType.TWEET_COLLECTION, {})
        
        JobService.update_job_status('test-project-123', running['job_id'], JobStatus.RUNNING)
        JobService.update_job_status('test-project-123', completed['job_id'], JobStatus.COMPLETED)
        
        active = JobService.get_active_jobs('test-project-123')
        
        active_ids = [j['job_id'] for j in active]
        assert pending['job_id'] in active_ids
        assert running['job_id'] in active_ids
        assert completed['job_id'] not in active_ids
    
    @pytest.mark.api
    def test_job_cancel(self, client, temp_project_dir):
        """Should cancel a running job"""
        from backend_api.services.job_service import JobService, JobType, JobStatus
        
        job = JobService.create_job('test-project-123', JobType.TWEET_COLLECTION, {})
        JobService.update_job_status('test-project-123', job['job_id'], JobStatus.RUNNING)
        
        cancelled = JobService.cancel_job('test-project-123', job['job_id'])
        
        assert cancelled['status'] == 'cancelled'
        assert JobService.is_cancelled(job['job_id'])
    
    @pytest.mark.api
    def test_job_cancel_completed_fails(self, client, temp_project_dir):
        """Should not allow cancelling completed jobs"""
        from backend_api.services.job_service import JobService, JobType, JobStatus
        
        job = JobService.create_job('test-project-123', JobType.TWEET_COLLECTION, {})
        JobService.update_job_status('test-project-123', job['job_id'], JobStatus.COMPLETED)
        
        with pytest.raises(Exception) as exc:
            JobService.cancel_job('test-project-123', job['job_id'])
        
        assert 'cannot cancel' in str(exc.value).lower()

    @pytest.mark.api
    def test_terminal_status_not_overwritten(self, client, temp_project_dir):
        """Terminal statuses should not be downgraded by stale updates."""
        from backend_api.services.job_service import JobService, JobType, JobStatus

        job = JobService.create_job('test-project-123', JobType.TWEET_COLLECTION, {})
        JobService.update_job_status('test-project-123', job['job_id'], JobStatus.CANCELLED)

        stale_update = JobService.update_job_status(
            'test-project-123',
            job['job_id'],
            JobStatus.FAILED,
            error='late error'
        )

        assert stale_update is not None
        assert stale_update['status'] == JobStatus.CANCELLED.value

    @pytest.mark.api
    def test_is_cancelled_reads_persisted_status(self, client, temp_project_dir):
        """Cancellation checks should work even if in-memory flag is missing."""
        from backend_api.services import job_service

        job = job_service.JobService.create_job(
            'test-project-123',
            job_service.JobType.TWEET_COLLECTION,
            {}
        )
        job_service.JobService.update_job_status(
            'test-project-123',
            job['job_id'],
            job_service.JobStatus.RUNNING
        )
        job_service.JobService.cancel_job('test-project-123', job['job_id'])

        # Simulate another worker process without local cancel flag.
        job_service._job_cancel_flags.pop(job['job_id'], None)

        assert job_service.JobService.is_cancelled(
            job['job_id'],
            project_key='test-project-123'
        ) is True


class TestJobsAPI:
    """Test /api/jobs endpoints"""
    
    @pytest.mark.api
    def test_list_jobs_endpoint(self, client, temp_project_dir):
        """Should list jobs via API"""
        from backend_api.services.job_service import JobService, JobType
        
        # Create some jobs
        JobService.create_job('test-project-123', JobType.TWEET_COLLECTION, {})
        
        response = client.get('/api/jobs/test-project-123')
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert isinstance(data['jobs'], list)
    
    @pytest.mark.api
    def test_get_active_jobs_endpoint(self, client, temp_project_dir):
        """Should get active jobs via API"""
        response = client.get('/api/jobs/test-project-123/active')
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert isinstance(data['jobs'], list)
    
    @pytest.mark.api
    def test_get_job_status_endpoint(self, client, temp_project_dir):
        """Should get job status via API"""
        from backend_api.services.job_service import JobService, JobType
        
        job = JobService.create_job('test-project-123', JobType.TWEET_COLLECTION, {})
        
        response = client.get(f'/api/jobs/test-project-123/{job["job_id"]}')
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert data['job']['job_id'] == job['job_id']
    
    @pytest.mark.api
    def test_get_job_not_found(self, client, temp_project_dir):
        """Should return 404 for non-existent job"""
        response = client.get('/api/jobs/test-project-123/nonexistent-job')
        assert response.status_code == 404
    
    @pytest.mark.api
    def test_cancel_job_endpoint(self, client, temp_project_dir):
        """Should cancel job via API"""
        from backend_api.services.job_service import JobService, JobType, JobStatus
        
        job = JobService.create_job('test-project-123', JobType.TWEET_COLLECTION, {})
        JobService.update_job_status('test-project-123', job['job_id'], JobStatus.RUNNING)
        
        response = client.post(f'/api/jobs/test-project-123/{job["job_id"]}/cancel')
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert data['job']['status'] == 'cancelled'


class TestMapStateSave:
    """Test map state saving functionality"""
    
    @pytest.mark.api
    def test_save_map_state(self, client, temp_project_dir):
        """Should save map state"""
        response = client.post(
            '/api/maps/save-state',
            data=json.dumps({
                'project_key': 'test-project-123',
                'center': [35.5, -97.5],
                'zoom': 10,
                'basemap': 'OpenStreetMap',
                'display_filters': {
                    'min_likes': 50,
                    'location_class': ['exact', 'approximate'],
                    'show_media_only': False
                },
                'domain_visible': True,
                'tweets_visible': True
            }),
            content_type='application/json'
        )
        
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert 'state' in data
        assert data['state']['center'] == [35.5, -97.5]
        assert data['state']['zoom'] == 10

    @pytest.mark.api
    def test_put_map_persists_partial_state(self, client, temp_project_dir):
        """The compatibility PUT endpoint must not report a no-op success."""
        client.post(
            '/api/maps/save-state',
            data=json.dumps({
                'project_key': 'test-project-123',
                'center': [35.5, -97.5],
                'zoom': 8,
                'domain_visible': False,
            }),
            content_type='application/json',
        )

        response = client.put(
            '/api/maps/map_test-project-123',
            data=json.dumps({
                'project_key': 'test-project-123',
                'zoom': 12,
            }),
            content_type='application/json',
        )

        assert response.status_code == 200
        body = response.get_json()
        assert body['success'] is True
        assert body['map_id'] == 'map_test-project-123'
        assert body['state']['zoom'] == 12
        assert body['state']['center'] == [35.5, -97.5]
        assert body['state']['domain_visible'] is False
    
    @pytest.mark.api
    def test_save_map_state_no_project(self, client):
        """Should fail without project key"""
        response = client.post(
            '/api/maps/save-state',
            data=json.dumps({
                'center': [35.5, -97.5],
                'zoom': 10
            }),
            content_type='application/json'
        )
        
        assert response.status_code == 400
        data = response.get_json()
        assert data['success'] is False
    
    @pytest.mark.api
    def test_get_map_state(self, client, temp_project_dir):
        """Should retrieve saved map state"""
        # First save
        client.post(
            '/api/maps/save-state',
            data=json.dumps({
                'project_key': 'test-project-123',
                'center': [35.5, -97.5],
                'zoom': 12,
                'basemap': 'Esri.WorldImagery',
                'display_filters': {'min_likes': 100}
            }),
            content_type='application/json'
        )
        
        # Then retrieve
        response = client.get('/api/maps/state/test-project-123')
        
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert data['state'] is not None
        assert data['state']['zoom'] == 12
        assert data['state']['display_filters']['min_likes'] == 100
    
    @pytest.mark.api
    def test_get_map_state_not_found(self, client, temp_project_dir):
        """Should return null state when none saved"""
        # Make sure there's no saved state
        response = client.get('/api/maps/state/test-project-123')
        
        # Should succeed but return null state
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        # State might be null or might have defaults from map generation


class TestAsyncTweetCollection:
    """Test async tweet collection endpoint"""
    
    @pytest.mark.api
    def test_async_collect_returns_job_id(self, client, temp_project_dir, monkeypatch):
        """Should return job ID immediately for async collection"""
        from backend_api.services.job_service import JobService

        scheduled = {}

        def _capture_background_job(**kwargs):
            # This endpoint test only needs to verify that work is scheduled.
            # Starting the real daemon thread lets it outlive the fixture and
            # escape any short-lived API mock, which can trigger a live request
            # to twitterapi.io after the test suite has already completed.
            scheduled.update(kwargs)

        monkeypatch.setattr(JobService, 'run_in_background', _capture_background_job)
        _seed_executed_domain()
        response = client.post(
            '/api/tweets/collect/async',
            data=json.dumps({
                'config': {
                    'project_key': 'test-project-123',
                    'max_results': 10,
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
        assert 'job_id' in data
        assert data['job_id'].startswith('job_')
        assert scheduled['project_key'] == 'test-project-123'
        assert scheduled['job_id'] == data['job_id']
    
    @pytest.mark.api
    def test_async_collect_no_project_key(self, client):
        """Should fail without project key"""
        response = client.post(
            '/api/tweets/collect/async',
            data=json.dumps({
                'config': {
                    'max_results': 10,
                    'hashtags': ['tornado'],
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
        
        assert response.status_code == 400
        data = response.get_json()
        assert data['success'] is False
        assert 'project_key' in data['error'].lower()
    
    @pytest.mark.api
    def test_async_collect_no_config(self, client):
        """Should fail without config"""
        response = client.post(
            '/api/tweets/collect/async',
            data=json.dumps({}),
            content_type='application/json'
        )
        
        assert response.status_code == 400
        data = response.get_json()
        assert data['success'] is False


class TestTweetPlotting:
    """Test plotting tweets on the map"""
    
    @pytest.mark.api
    def test_plot_exact_location_tweets(self, client, sample_geojson, synthetic_plottable_tweets):
        """Should plot tweets with exact location"""
        # Create project
        project_response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'Plotting Test'}),
            content_type='application/json'
        )
        project = project_response.get_json()['project']
        
        # Filter to exact tweets only
        exact_tweets = [t for t in synthetic_plottable_tweets if t['location_class'] == 'exact']
        
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'project_key': project['key'],
                'domain_geojson': sample_geojson,
                'tweets': exact_tweets,
                'basemap': 'OpenStreetMap',
                'center': [35.4, -97.5],
                'zoom': 9
            }),
            content_type='application/json'
        )
        
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert data['map']['tweet_count'] == len(exact_tweets)
        
        # Verify GeoJSON contains tweet features
        geojson = data['map']['geojson']
        tweet_features = [f for f in geojson['features'] if f['properties'].get('layer_type') == 'tweet']
        assert len(tweet_features) == len(exact_tweets)
    
    @pytest.mark.api
    def test_plot_approximate_location_tweets(self, client, sample_geojson, synthetic_plottable_tweets):
        """Should plot tweets with approximate location"""
        project_response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'Approx Plotting Test'}),
            content_type='application/json'
        )
        project = project_response.get_json()['project']
        
        approx_tweets = [t for t in synthetic_plottable_tweets if t['location_class'] == 'approximate']
        
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'project_key': project['key'],
                'domain_geojson': sample_geojson,
                'tweets': approx_tweets,
                'center': [35.4, -97.5],
                'zoom': 9
            }),
            content_type='application/json'
        )
        
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert data['map']['tweet_count'] == len(approx_tweets)
    
    @pytest.mark.api
    def test_plot_unknown_location_tweets(self, client, sample_geojson, synthetic_plottable_tweets):
        """Should plot tweets with unknown location"""
        project_response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'Unknown Plotting Test'}),
            content_type='application/json'
        )
        project = project_response.get_json()['project']
        
        unknown_tweets = [t for t in synthetic_plottable_tweets if t['location_class'] == 'unknown']
        
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'project_key': project['key'],
                'domain_geojson': sample_geojson,
                'tweets': unknown_tweets,
                'center': [35.4, -97.5],
                'zoom': 9
            }),
            content_type='application/json'
        )
        
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
    
    @pytest.mark.api
    def test_plot_all_location_types(self, client, sample_geojson, synthetic_plottable_tweets):
        """Should plot tweets of all location types together"""
        project_response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'All Types Plotting Test'}),
            content_type='application/json'
        )
        project = project_response.get_json()['project']
        
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'project_key': project['key'],
                'domain_geojson': sample_geojson,
                'tweets': synthetic_plottable_tweets,
                'center': [35.4, -97.5],
                'zoom': 8
            }),
            content_type='application/json'
        )
        
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        
        # Should have plotted all tweets with valid coordinates
        tweets_with_coords = [t for t in synthetic_plottable_tweets if t.get('geo', {}).get('coordinates')]
        assert data['map']['tweet_count'] == len(tweets_with_coords)
    
    @pytest.mark.api
    def test_plot_tweet_colors_by_location_class(self, client, sample_geojson, synthetic_plottable_tweets):
        """Should assign correct colors based on location class"""
        project_response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'Color Test'}),
            content_type='application/json'
        )
        project = project_response.get_json()['project']
        
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'project_key': project['key'],
                'domain_geojson': sample_geojson,
                'tweets': synthetic_plottable_tweets,
                'center': [35.4, -97.5],
                'zoom': 8
            }),
            content_type='application/json'
        )
        
        data = response.get_json()
        geojson = data['map']['geojson']
        tweet_features = [f for f in geojson['features'] if f['properties'].get('layer_type') == 'tweet']
        
        for feature in tweet_features:
            loc_class = feature['properties'].get('location_class', 'unknown')
            color = feature['properties'].get('color')
            
            if loc_class == 'exact':
                assert color == 'green', f"Exact should be green, got {color}"
            elif loc_class == 'approximate':
                assert color == 'orange', f"Approximate should be orange, got {color}"
            else:
                assert color == 'red', f"Unknown should be red, got {color}"


class TestEdgeCases:
    """Test edge cases and boundary conditions"""
    
    @pytest.mark.api
    def test_plot_empty_tweets(self, client, sample_geojson):
        """Should handle empty tweet list"""
        project_response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'Empty Test'}),
            content_type='application/json'
        )
        project = project_response.get_json()['project']
        
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'project_key': project['key'],
                'domain_geojson': sample_geojson,
                'tweets': [],
                'center': [35.4, -97.5],
                'zoom': 8
            }),
            content_type='application/json'
        )
        
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert data['map']['tweet_count'] == 0
    
    @pytest.mark.api
    def test_plot_tweets_without_coordinates(self, client, sample_geojson):
        """Should skip tweets without coordinates"""
        project_response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'No Coords Test'}),
            content_type='application/json'
        )
        project = project_response.get_json()['project']
        
        tweets_without_coords = [
            {
                "id": "no-coords-1",
                "text": "No location data",
                "created_at": "2025-01-15T12:00:00Z",
                "author": {"username": "test", "name": "Test"},
                "public_metrics": {"like_count": 10},
                "location_class": "unknown"
                # No geo field
            },
            {
                "id": "no-coords-2",
                "text": "Empty geo",
                "created_at": "2025-01-15T12:00:00Z",
                "author": {"username": "test", "name": "Test"},
                "geo": {},  # Empty geo
                "location_class": "unknown"
            }
        ]
        
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'project_key': project['key'],
                'domain_geojson': sample_geojson,
                'tweets': tweets_without_coords,
                'center': [35.4, -97.5],
                'zoom': 8
            }),
            content_type='application/json'
        )
        
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert data['map']['tweet_count'] == 0  # Should skip both
    
    @pytest.mark.api
    def test_plot_mixed_valid_invalid_tweets(self, client, sample_geojson, synthetic_plottable_tweets):
        """Should plot valid tweets and skip invalid ones"""
        project_response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'Mixed Test'}),
            content_type='application/json'
        )
        project = project_response.get_json()['project']
        
        invalid_tweet = {
            "id": "invalid-1",
            "text": "Invalid",
            "created_at": "2025-01-15T12:00:00Z",
            "geo": {"coordinates": None},  # Invalid coordinates
            "location_class": "unknown"
        }
        
        mixed_tweets = synthetic_plottable_tweets + [invalid_tweet]
        
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'project_key': project['key'],
                'domain_geojson': sample_geojson,
                'tweets': mixed_tweets,
                'center': [35.4, -97.5],
                'zoom': 8
            }),
            content_type='application/json'
        )
        
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        # Should only plot the valid tweets
        valid_tweets_with_coords = len([t for t in synthetic_plottable_tweets if t.get('geo', {}).get('coordinates')])
        assert data['map']['tweet_count'] == valid_tweets_with_coords
    
    @pytest.mark.api
    def test_plot_edge_case_tweets(self, client, sample_geojson, edge_case_tweets):
        """Should handle edge case tweets"""
        project_response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'Edge Case Test'}),
            content_type='application/json'
        )
        project = project_response.get_json()['project']
        
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'project_key': project['key'],
                'domain_geojson': sample_geojson,
                'tweets': edge_case_tweets,
                'center': [35.4, -97.5],
                'zoom': 8
            }),
            content_type='application/json'
        )
        
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
    
    @pytest.mark.api
    def test_large_number_of_tweets(self, client, sample_geojson):
        """Should handle large number of tweets"""
        project_response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'Large Test'}),
            content_type='application/json'
        )
        project = project_response.get_json()['project']
        
        # Generate 500 tweets
        large_tweet_set = []
        for i in range(500):
            large_tweet_set.append({
                "id": f"large-tweet-{i}",
                "text": f"Test tweet {i}",
                "created_at": "2025-01-15T12:00:00Z",
                "author": {"username": f"user{i}", "name": f"User {i}"},
                "public_metrics": {"like_count": i % 100},
                "geo": {
                    "coordinates": {
                        "type": "Point",
                        "coordinates": [-97.5 + (i % 10) * 0.1, 35.0 + (i // 10) * 0.05]
                    }
                },
                "location_class": ["exact", "approximate", "unknown"][i % 3]
            })
        
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'project_key': project['key'],
                'domain_geojson': sample_geojson,
                'tweets': large_tweet_set,
                'center': [35.4, -97.5],
                'zoom': 8
            }),
            content_type='application/json'
        )
        
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        assert data['map']['tweet_count'] == 500


class TestDisplayFilters:
    """Test display filter functionality"""
    
    @pytest.mark.api
    def test_filter_by_min_likes(self, client, sample_geojson, synthetic_plottable_tweets):
        """Should filter tweets by minimum likes"""
        project_response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'Min Likes Test'}),
            content_type='application/json'
        )
        project = project_response.get_json()['project']
        
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'project_key': project['key'],
                'domain_geojson': sample_geojson,
                'tweets': synthetic_plottable_tweets,
                'display_filters': {
                    'min_likes': 1000  # Only very popular tweets
                },
                'center': [35.4, -97.5],
                'zoom': 8
            }),
            content_type='application/json'
        )
        
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        
        # Count tweets with 1000+ likes in synthetic data
        high_engagement = [t for t in synthetic_plottable_tweets 
                         if (t.get('public_metrics', {}).get('like_count', 0) or 0) >= 1000
                         and t.get('geo', {}).get('coordinates')]
        assert data['map']['tweet_count'] == len(high_engagement)
    
    @pytest.mark.api
    def test_filter_by_location_class(self, client, sample_geojson, synthetic_plottable_tweets):
        """Should filter tweets by location class"""
        project_response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'Location Class Test'}),
            content_type='application/json'
        )
        project = project_response.get_json()['project']
        
        response = client.post(
            '/api/maps/generate',
            data=json.dumps({
                'project_key': project['key'],
                'domain_geojson': sample_geojson,
                'tweets': synthetic_plottable_tweets,
                'display_filters': {
                    'location_class': ['exact']  # Only exact tweets
                },
                'center': [35.4, -97.5],
                'zoom': 8
            }),
            content_type='application/json'
        )
        
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        
        # Verify all plotted tweets are exact
        exact_with_coords = [t for t in synthetic_plottable_tweets 
                           if t.get('location_class') == 'exact'
                           and t.get('geo', {}).get('coordinates')]
        assert data['map']['tweet_count'] == len(exact_with_coords)


# Run tests
if __name__ == '__main__':
    pytest.main([__file__, '-v'])
