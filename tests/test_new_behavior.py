"""
Tests for new backend behavior introduced in the current changeset:
  1. user_facing_tweet_error() shared helper
  2. Startup config validation (_validate_startup_config)
  3. Atomic file writes in TweetStorage._save_index and JobService.update_job_status
  4. Health endpoint degraded status when API key is missing
"""
import json
import os
import tempfile
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest


# ---------------------------------------------------------------------------
# 1. user_facing_tweet_error helper
# ---------------------------------------------------------------------------

class TestUserFacingTweetError:
    """Verify the shared error-mapping helper produces correct user messages."""

    @staticmethod
    def _call(msg: str) -> str:
        from backend_api.utils.error_handler import user_facing_tweet_error
        return user_facing_tweet_error(msg)

    def test_missing_api_key(self):
        result = self._call("TWITTERAPIIO_KEY is not set")
        assert 'missing or invalid' in result.lower()
        assert 'TWITTERAPIIO_KEY' in result

    def test_401_unauthorized(self):
        result = self._call("HTTP 401 Unauthorized")
        assert 'authentication failed' in result.lower()

    def test_unauthorized_word_only(self):
        result = self._call("Request returned Unauthorized")
        assert 'authentication failed' in result.lower()

    def test_403_forbidden(self):
        result = self._call("HTTP 403 Forbidden")
        assert 'access forbidden' in result.lower()

    def test_forbidden_word_only(self):
        result = self._call("Forbidden: insufficient permissions")
        assert 'access forbidden' in result.lower()

    def test_429_rate_limit(self):
        result = self._call("HTTP 429 Too Many Requests")
        assert 'rate limit' in result.lower()

    def test_rate_word_in_message(self):
        result = self._call("rate limit exceeded for endpoint")
        assert 'rate limit' in result.lower()

    def test_generic_error_preserves_message(self):
        result = self._call("Something completely unexpected happened")
        assert result == 'Tweet collection failed: Something completely unexpected happened'

    def test_empty_string(self):
        result = self._call("")
        assert 'Tweet collection failed' in result


# ---------------------------------------------------------------------------
# 2. Startup config validation
# ---------------------------------------------------------------------------

class TestStartupConfigValidation:
    """Verify _validate_startup_config returns correct warnings."""

    @staticmethod
    def _call() -> list:
        from backend_api.app import _validate_startup_config
        return _validate_startup_config()

    def test_missing_key_warns(self, monkeypatch):
        monkeypatch.delenv('TWITTERAPIIO_KEY', raising=False)
        warnings = self._call()
        assert any('not set' in w.lower() for w in warnings)

    def test_placeholder_key_warns(self, monkeypatch):
        monkeypatch.setenv('TWITTERAPIIO_KEY', 'replace-with-twitterapiio-key')
        warnings = self._call()
        assert any('placeholder' in w.lower() for w in warnings)

    def test_valid_key_no_warning(self, monkeypatch):
        monkeypatch.setenv('TWITTERAPIIO_KEY', 'abc123-real-key')
        warnings = self._call()
        assert len(warnings) == 0


# ---------------------------------------------------------------------------
# 3. Atomic file writes
# ---------------------------------------------------------------------------

class TestAtomicIndexSave:
    """TweetStorage._save_index should write atomically (no partial files on crash)."""

    def test_save_index_creates_valid_json(self, temp_project_dir):
        from backend_api.services.tweet_storage import TweetStorage

        index = {
            'active_collection_id': 'col_test',
            'collections': {'col_test': {'created_at': '2026-01-01T00:00:00Z'}},
        }
        TweetStorage._save_index('test-project-123', index)

        index_path = TweetStorage._get_index_path('test-project-123')
        assert index_path.exists()

        with open(index_path) as f:
            loaded = json.load(f)
        assert loaded['active_collection_id'] == 'col_test'

    def test_save_index_overwrites_cleanly(self, temp_project_dir):
        from backend_api.services.tweet_storage import TweetStorage

        TweetStorage._save_index('test-project-123', {'version': 1})
        TweetStorage._save_index('test-project-123', {'version': 2})

        index_path = TweetStorage._get_index_path('test-project-123')
        with open(index_path) as f:
            loaded = json.load(f)
        assert loaded['version'] == 2

    def test_save_index_leaves_no_temp_files(self, temp_project_dir):
        from backend_api.services.tweet_storage import TweetStorage

        TweetStorage._save_index('test-project-123', {'clean': True})
        index_path = TweetStorage._get_index_path('test-project-123')
        parent = index_path.parent

        temp_files = [f for f in parent.iterdir() if f.name.startswith('.index.')]
        assert temp_files == []


class TestAtomicJobUpdate:
    """JobService.update_job_status should write atomically."""

    def test_update_job_creates_valid_json(self, temp_project_dir):
        from backend_api.services.job_service import JobService, JobStatus, JobType

        job = JobService.create_job('test-project-123', JobType.TWEET_COLLECTION, {})
        job_id = job['job_id']

        updated = JobService.update_job_status(
            'test-project-123', job_id, JobStatus.RUNNING,
            progress={'tweets_collected': 10}
        )
        assert updated is not None
        assert updated['status'] == 'running'
        assert updated['progress']['tweets_collected'] == 10

        # Verify file on disk is valid JSON
        job_path = JobService._get_job_path('test-project-123', job_id)
        with open(job_path) as f:
            on_disk = json.load(f)
        assert on_disk['status'] == 'running'

    def test_update_ignores_transition_from_terminal(self, temp_project_dir):
        from backend_api.services.job_service import JobService, JobStatus, JobType

        job = JobService.create_job('test-project-123', JobType.TWEET_COLLECTION, {})
        job_id = job['job_id']

        # Move to completed
        JobService.update_job_status('test-project-123', job_id, JobStatus.COMPLETED)

        # Try to move back to running — should be ignored
        result = JobService.update_job_status('test-project-123', job_id, JobStatus.RUNNING)
        assert result['status'] == 'completed'

    def test_update_leaves_no_temp_files(self, temp_project_dir):
        from backend_api.services.job_service import JobService, JobStatus, JobType

        job = JobService.create_job('test-project-123', JobType.TWEET_COLLECTION, {})
        job_id = job['job_id']
        JobService.update_job_status('test-project-123', job_id, JobStatus.RUNNING)

        job_path = JobService._get_job_path('test-project-123', job_id)
        parent = job_path.parent
        temp_files = [f for f in parent.iterdir() if f.suffix == '.tmp']
        assert temp_files == []


# ---------------------------------------------------------------------------
# 4. Health endpoint reflects API key status
# ---------------------------------------------------------------------------

class TestHealthEndpointConfig:
    """Health endpoint should reflect startup config warnings."""

    @pytest.mark.api
    def test_health_degraded_without_api_key(self, client, monkeypatch):
        monkeypatch.delenv('TWITTERAPIIO_KEY', raising=False)
        response = client.get('/health')
        data = response.get_json()
        assert response.status_code == 200
        assert data['twitter_api_configured'] is False

    @pytest.mark.api
    def test_health_shows_twitter_configured_with_key(self, monkeypatch):
        monkeypatch.setenv('TWITTERAPIIO_KEY', 'real-key-abc')
        # Need a fresh app since startup validation runs at create_app time
        import tempfile, shutil
        temp_dir = tempfile.mkdtemp()
        monkeypatch.setenv('TWEETMAPPER_PROJECTS_DIR', temp_dir)
        monkeypatch.setenv('FLASK_SECRET_KEY', 'test-key')
        monkeypatch.setenv('FLASK_DEBUG', 'False')

        try:
            from backend_api.app import create_app
            app = create_app()
            app.config['TESTING'] = True
            with app.test_client() as c:
                response = c.get('/health')
                data = response.get_json()
                assert data['status'] == 'ok'
                assert data['twitter_api_configured'] is True
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# 5. File lock timeout
# ---------------------------------------------------------------------------

class TestFileLockTimeout:
    """file_lock context manager should raise TimeoutError when lock is held."""

    def test_lock_acquired_successfully(self, tmp_path):
        from backend_api.services.tweet_storage import file_lock
        with file_lock(tmp_path, timeout=1.0):
            # Should not raise
            assert (tmp_path / '.lock').exists()

    def test_lock_timeout_raises(self, tmp_path):
        import fcntl
        from backend_api.services.tweet_storage import file_lock

        lock_file_path = tmp_path / '.lock'
        lock_file_path.touch()

        # Hold the lock from outside the context manager
        holder = open(lock_file_path, 'w')
        fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        try:
            with pytest.raises(TimeoutError, match='Could not acquire file lock'):
                with file_lock(tmp_path, timeout=0.3):
                    pass  # Should never reach here
        finally:
            fcntl.flock(holder.fileno(), fcntl.LOCK_UN)
            holder.close()
