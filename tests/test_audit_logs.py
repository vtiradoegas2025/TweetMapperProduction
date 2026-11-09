"""
Audit log service tests.
"""
from datetime import datetime, timedelta, timezone

import pytest

from backend_api.services.audit_log_service import AuditLogService


class TestAuditLogService:
    @pytest.mark.api
    def test_record_and_read_event(self, temp_project_dir):
        AuditLogService.record_event(
            project_key='test-project-123',
            event={
                'request_id': 'req-1',
                'event_type': 'action',
                'operation': 'maps.save_state',
                'http_method': 'POST',
                'path': '/api/maps/save-state',
                'status_code': 200,
                'duration_ms': 123,
                'actor': '127.0.0.1',
                'message': 'Saved map state',
                'details': {'project_source': 'body'},
            },
        )

        events = AuditLogService.read_events('test-project-123')
        assert len(events) == 1
        event = events[0]
        assert event['project_key'] == 'test-project-123'
        assert event['operation'] == 'maps.save_state'
        assert event['event_type'] == 'action'
        assert event['status_code'] == 200
        assert event['details']['project_source'] == 'body'
        assert event['event_id']
        assert event['timestamp'].endswith('Z')

    @pytest.mark.api
    def test_details_redaction_excludes_payload_and_secrets(self, temp_project_dir):
        AuditLogService.record_event(
            project_key='test-project-123',
            event={
                'operation': 'tweets.collect_tweets',
                'http_method': 'POST',
                'path': '/api/tweets/collect',
                'status_code': 500,
                'event_type': 'error',
                'message': 'Collection failed',
                'details': {
                    'geojson': {'type': 'FeatureCollection'},
                    'tweets': [{'id': '1', 'text': 'should-not-be-kept'}],
                    'password': 'super-secret',
                    'token': 'abc123',
                    'safe_count': 20,
                    'safe_flag': True,
                    'nested': {
                        'media': ['x'],
                        'status_code': 500,
                    },
                },
            },
        )

        event = AuditLogService.read_events('test-project-123')[0]
        details = event['details']
        assert 'geojson' not in details
        assert 'tweets' not in details
        assert 'password' not in details
        assert 'token' not in details
        assert details['safe_count'] == 20
        assert details['safe_flag'] is True
        assert details['nested']['status_code'] == 500
        assert 'media' not in details['nested']

    @pytest.mark.api
    def test_time_window_filtering(self, temp_project_dir):
        now = datetime.now(timezone.utc)
        early = (now - timedelta(hours=2)).isoformat().replace('+00:00', 'Z')
        late = (now - timedelta(minutes=5)).isoformat().replace('+00:00', 'Z')
        since = (now - timedelta(hours=1)).isoformat().replace('+00:00', 'Z')

        AuditLogService.record_event(
            project_key='test-project-123',
            event={
                'timestamp': early,
                'operation': 'projects.update_project',
                'http_method': 'PUT',
                'path': '/api/projects/test-project-123',
                'status_code': 200,
                'event_type': 'action',
            },
        )
        AuditLogService.record_event(
            project_key='test-project-123',
            event={
                'timestamp': late,
                'operation': 'export.export_project_bundle',
                'http_method': 'GET',
                'path': '/api/export/project/test-project-123/bundle',
                'status_code': 200,
                'event_type': 'action',
            },
        )

        filtered = AuditLogService.read_events('test-project-123', since=since)
        assert len(filtered) == 1
        assert filtered[0]['operation'] == 'export.export_project_bundle'

    @pytest.mark.api
    def test_retention_prunes_old_log_files_by_date(self, temp_project_dir):
        logs_dir = temp_project_dir / 'logs'
        logs_dir.mkdir(parents=True, exist_ok=True)
        old_file = logs_dir / 'audit_20000101.jsonl'
        old_file.write_text('{"timestamp":"2000-01-01T00:00:00Z"}\n', encoding='utf-8')

        AuditLogService.record_event(
            project_key='test-project-123',
            event={
                'operation': 'maps.generate_map',
                'http_method': 'POST',
                'path': '/api/maps/generate',
                'status_code': 200,
                'event_type': 'action',
            },
            retention_days=30,
            max_total_bytes=50 * 1024 * 1024,
        )

        assert not old_file.exists()
        assert len(AuditLogService.list_log_files('test-project-123')) >= 1

    @pytest.mark.api
    def test_retention_prunes_oldest_files_when_size_exceeded(self, temp_project_dir):
        logs_dir = temp_project_dir / 'logs'
        logs_dir.mkdir(parents=True, exist_ok=True)

        old_1 = logs_dir / 'audit_20200101.jsonl'
        old_2 = logs_dir / 'audit_20200102.jsonl'
        old_1.write_text('x' * 1200, encoding='utf-8')
        old_2.write_text('y' * 1200, encoding='utf-8')

        AuditLogService.record_event(
            project_key='test-project-123',
            event={
                'operation': 'export.export_project_logs',
                'http_method': 'GET',
                'path': '/api/export/project/test-project-123/logs',
                'status_code': 200,
                'event_type': 'action',
            },
            retention_days=3650,
            max_total_bytes=1500,
        )

        assert not old_1.exists()
        remaining = AuditLogService.list_log_files('test-project-123')
        assert remaining
        total_size = sum(path.stat().st_size for path in remaining)
        assert total_size <= 1500 or len(remaining) == 1
