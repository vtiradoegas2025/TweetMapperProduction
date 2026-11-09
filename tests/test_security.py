"""
Security Validation Tests

Tests for security vulnerabilities:
- Path traversal attacks
- Input validation
- Error information disclosure
- Injection attacks

Run with: pytest tests/test_security.py -v -m security
"""
import pytest
import json
import io


class TestPathTraversal:
    """Test path traversal protection"""
    
    @pytest.mark.security
    def test_project_key_path_traversal_dots(self, client):
        """Should reject project keys with path traversal attempts"""
        malicious_keys = [
            '../../../etc/passwd',
            '..\\..\\..\\windows\\system32',
            'test/../../../etc/passwd',
            'test/../../secret',
            '....//....//etc/passwd',
        ]
        
        for key in malicious_keys:
            response = client.get(f'/api/projects/{key}')
            # Should either return 404 (not found) or 400 (bad request)
            # Should NOT return 500 or attempt to read the file
            assert response.status_code in [400, 404], f"Path traversal not blocked for: {key}"
    
    @pytest.mark.security
    def test_project_key_null_bytes(self, client):
        """Should handle null bytes in project key"""
        response = client.get('/api/projects/test%00malicious')
        assert response.status_code in [400, 404]
    
    @pytest.mark.security
    def test_domain_export_path_traversal(self, client, sample_geojson):
        """Should not allow path traversal in export"""
        response = client.post(
            '/api/domains/export',
            data=json.dumps({
                'geojson': sample_geojson,
                'project_key': '../../../tmp/malicious'
            }),
            content_type='application/json'
        )
        # Should be handled safely
        assert response.status_code != 200 or 'error' in response.get_json()


class TestInputValidation:
    """Test input validation"""
    
    @pytest.mark.security
    def test_oversized_json_payload(self, client):
        """Should handle oversized JSON payloads"""
        large_payload = {'data': 'x' * (1024 * 1024 * 10)}  # 10MB string
        response = client.post(
            '/api/projects',
            data=json.dumps(large_payload),
            content_type='application/json'
        )
        # Should reject oversized/invalid payloads without server error
        assert response.status_code in [400, 413]
    
    @pytest.mark.security
    def test_malformed_json(self, client):
        """Should handle malformed JSON gracefully"""
        response = client.post(
            '/api/projects',
            data='{"name": "test", invalid json',
            content_type='application/json'
        )
        assert response.status_code == 400
    
    @pytest.mark.security
    def test_unicode_in_project_name(self, client):
        """Should handle unicode in project names"""
        response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'Tëst Prõjéct 测试 🌪️'}),
            content_type='application/json'
        )
        # Should accept unicode or reject gracefully
        assert response.status_code in [201, 400]
    
    @pytest.mark.security
    def test_special_chars_in_project_key(self, client):
        """Should handle special characters in project keys"""
        special_keys = [
            'test<script>alert(1)</script>',
            "test'; DROP TABLE projects;--",
            'test&key=value',
            'test|ls -la',
        ]
        
        for key in special_keys:
            response = client.get(f'/api/projects/{key}')
            # Should handle safely (not execute anything)
            assert response.status_code in [400, 404]
    
    @pytest.mark.security
    def test_geojson_type_validation(self, client, temp_project_dir):
        """Should validate GeoJSON structure"""
        invalid_geojson = {
            'type': 'NotAFeatureCollection',
            'features': 'not an array'
        }
        
        response = client.post(
            '/api/domains/save-layers',
            data=json.dumps({
                'selected': invalid_geojson,
                'project_key': 'test-project-123'
            }),
            content_type='application/json'
        )
        # Invalid client payload should not surface as server error
        assert response.status_code == 400


class TestErrorDisclosure:
    """Test that errors don't leak sensitive information"""
    
    @pytest.mark.security
    def test_error_no_stack_trace(self, client):
        """Error responses should not contain stack traces"""
        response = client.post(
            '/api/domains/upload',
            data={'file': (io.BytesIO(b'not a valid file'), 'test.invalid')},
            content_type='multipart/form-data'
        )
        
        data = response.get_json()
        error_msg = str(data.get('error', ''))
        
        # Should not contain stack trace indicators
        assert 'Traceback' not in error_msg
        assert 'File "' not in error_msg
        assert 'line ' not in error_msg.lower() or 'at line' not in error_msg.lower()
    
    @pytest.mark.security
    def test_error_no_file_paths(self, client):
        """Error responses should not expose full file paths"""
        response = client.get('/api/projects/nonexistent-with-special-chars-!@#')
        
        data = response.get_json()
        error_msg = str(data.get('error', ''))
        
        # Should not contain absolute paths
        assert '/Users/' not in error_msg
        assert '/home/' not in error_msg
        assert 'C:\\' not in error_msg
        assert '/var/' not in error_msg


class TestFileUploadSecurity:
    """Test file upload security"""
    
    @pytest.mark.security
    def test_reject_executable_upload(self, client):
        """Should reject executable file uploads"""
        dangerous_files = [
            ('test.exe', b'MZ executable'),
            ('test.sh', b'#!/bin/bash\nrm -rf /'),
            ('test.py', b'import os; os.system("rm -rf /")'),
            ('test.php', b'<?php system($_GET["cmd"]); ?>'),
        ]
        
        for filename, content in dangerous_files:
            response = client.post(
                '/api/domains/upload',
                data={'file': (io.BytesIO(content), filename)},
                content_type='multipart/form-data'
            )
            # Should reject non-geospatial files
            assert response.status_code in [400, 500], f"Should reject {filename}"
    
    @pytest.mark.security
    def test_filename_sanitization(self, client, temp_project_dir):
        """Should sanitize filenames on upload"""
        malicious_names = [
            '../../../etc/passwd.kmz',
            'test; rm -rf /.kmz',
            'test<script>.kmz',
        ]
        
        for filename in malicious_names:
            # Create a minimal valid KMZ-like content
            response = client.post(
                '/api/domains/upload',
                data={
                    'file': (io.BytesIO(b'PK fake kmz'), filename),
                    'project_key': 'test-project-123'
                },
                content_type='multipart/form-data'
            )
            # Should reject invalid payloads without internal server error
            assert response.status_code == 400


class TestCORS:
    """Test CORS configuration"""
    
    @pytest.mark.security
    def test_cors_preflight(self, client):
        """Should handle CORS preflight requests"""
        response = client.options(
            '/api/projects',
            headers={
                'Origin': 'http://localhost:3000',
                'Access-Control-Request-Method': 'POST',
                'Access-Control-Request-Headers': 'Content-Type'
            }
        )
        # Should respond to OPTIONS
        assert response.status_code in [200, 204]


class TestRateLimiting:
    """Test fallback rate limiting behavior."""
    
    @pytest.mark.security
    def test_fallback_limiter_enforces_route_limit(self):
        """Fallback limiter should return 429 when threshold is exceeded."""
        from flask import Flask, jsonify
        from backend_api.extensions import _FallbackLimiter

        app = Flask(__name__)
        app.config['TESTING'] = False
        limiter = _FallbackLimiter(default_limits=[])
        limiter.init_app(app)

        @app.errorhandler(429)
        def _handle_rate_limit(err):
            return jsonify({'success': False, 'error': str(err)}), 429

        @app.route('/limited')
        @limiter.limit("2 per second")
        def limited():
            return jsonify({'success': True})

        with app.test_client() as client:
            assert client.get('/limited').status_code == 200
            assert client.get('/limited').status_code == 200
            third = client.get('/limited')
            assert third.status_code == 429
            assert third.get_json()['success'] is False

    @pytest.mark.security
    def test_fallback_limiter_default_limit_respects_exempt(self):
        """Default limits should apply, but exempt routes must bypass them."""
        from flask import Flask, jsonify
        from backend_api.extensions import _FallbackLimiter

        app = Flask(__name__)
        app.config['TESTING'] = False
        limiter = _FallbackLimiter(default_limits=["2 per second"])
        limiter.init_app(app)

        @app.errorhandler(429)
        def _handle_rate_limit(err):
            return jsonify({'success': False, 'error': str(err)}), 429

        @app.route('/limited-default')
        def limited_default():
            return jsonify({'success': True})

        @app.route('/healthz')
        @limiter.exempt
        def healthz():
            return jsonify({'status': 'ok'})

        with app.test_client() as client:
            assert client.get('/limited-default').status_code == 200
            assert client.get('/limited-default').status_code == 200
            assert client.get('/limited-default').status_code == 429

            # Exempt route should not be affected by default limits.
            assert client.get('/healthz').status_code == 200
            assert client.get('/healthz').status_code == 200


# Run security tests
if __name__ == '__main__':
    pytest.main([__file__, '-v', '-m', 'security'])
