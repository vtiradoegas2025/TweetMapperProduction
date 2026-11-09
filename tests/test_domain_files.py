"""
Domain Files Tests

Tests for domain files listing in project metadata.

Run with: pytest tests/test_domain_files.py -v
"""
import pytest
import json
import os
from pathlib import Path


@pytest.fixture
def project_with_domain_files(app):
    """Create a project with domain files for testing"""
    import shutil
    
    projects_dir = Path(os.environ.get('TWEETMAPPER_PROJECTS_DIR', '/tmp'))
    project_dir = projects_dir / 'domain-files-test'
    project_dir.mkdir(parents=True, exist_ok=True)
    
    # Create domain_files directory with test files
    domain_files_dir = project_dir / 'domain_files'
    domain_files_dir.mkdir(exist_ok=True)
    
    # Create test KMZ file (just a dummy file for testing)
    kmz_path = domain_files_dir / 'tornado_outlook.kmz'
    kmz_path.write_bytes(b'PK\x03\x04' + b'\x00' * 100)  # Minimal ZIP header
    
    # Create test KML file
    kml_path = domain_files_dir / 'hail_risk.kml'
    kml_content = '''<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <name>Test KML</name>
  </Document>
</kml>'''
    kml_path.write_text(kml_content)
    
    # Create another file
    geojson_path = domain_files_dir / 'wind_zones.geojson'
    geojson_path.write_text('{"type": "FeatureCollection", "features": []}')
    
    # Create manifest
    manifest = {
        "key": "domain-files-test",
        "name": "Domain Files Test Project",
        "description": "Testing domain files listing",
        "created_at": "2025-01-01T00:00:00Z",
        "updated_at": "2025-01-01T00:00:00Z"
    }
    
    with open(project_dir / 'manifest.json', 'w') as f:
        json.dump(manifest, f)
    
    yield project_dir
    
    # Cleanup handled by app fixture


class TestDomainFilesListing:
    """Test domain files are returned in project metadata"""
    
    @pytest.mark.api
    def test_project_includes_domain_files(self, client, project_with_domain_files):
        """Get project should include domain_files array"""
        response = client.get('/api/projects/domain-files-test')
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        
        project = data['project']
        assert 'domain_files' in project
        assert isinstance(project['domain_files'], list)
    
    @pytest.mark.api
    def test_domain_files_contains_uploaded_files(self, client, project_with_domain_files):
        """domain_files should list all files in domain_files directory"""
        response = client.get('/api/projects/domain-files-test')
        data = response.get_json()
        project = data['project']
        
        domain_files = project['domain_files']
        file_names = [f['name'] for f in domain_files]
        
        assert 'tornado_outlook.kmz' in file_names
        assert 'hail_risk.kml' in file_names
        assert 'wind_zones.geojson' in file_names
    
    @pytest.mark.api
    def test_domain_file_has_required_fields(self, client, project_with_domain_files):
        """Each domain file should have name, size, size_formatted, modified_at, extension"""
        response = client.get('/api/projects/domain-files-test')
        data = response.get_json()
        project = data['project']
        
        for file_info in project['domain_files']:
            assert 'name' in file_info
            assert 'size' in file_info
            assert 'size_formatted' in file_info
            assert 'modified_at' in file_info
            assert 'extension' in file_info
            
            # Type checks
            assert isinstance(file_info['name'], str)
            assert isinstance(file_info['size'], int)
            assert isinstance(file_info['size_formatted'], str)
            assert isinstance(file_info['extension'], str)
    
    @pytest.mark.api
    def test_domain_file_extension_is_correct(self, client, project_with_domain_files):
        """File extension should be correctly extracted"""
        response = client.get('/api/projects/domain-files-test')
        data = response.get_json()
        project = data['project']
        
        for file_info in project['domain_files']:
            if file_info['name'] == 'tornado_outlook.kmz':
                assert file_info['extension'] == '.kmz'
            elif file_info['name'] == 'hail_risk.kml':
                assert file_info['extension'] == '.kml'
            elif file_info['name'] == 'wind_zones.geojson':
                assert file_info['extension'] == '.geojson'
    
    @pytest.mark.api
    def test_domain_file_size_formatted(self, client, project_with_domain_files):
        """Size should be formatted in human-readable format"""
        response = client.get('/api/projects/domain-files-test')
        data = response.get_json()
        project = data['project']
        
        for file_info in project['domain_files']:
            size_formatted = file_info['size_formatted']
            # Should end with B, KB, MB, or GB
            assert any(size_formatted.endswith(suffix) for suffix in ['B', 'KB', 'MB', 'GB'])


class TestDomainFilesEmptyDirectory:
    """Test behavior when no domain files exist"""
    
    @pytest.mark.api
    def test_empty_domain_files_array(self, client, temp_project_dir):
        """Should return empty array when no domain files exist"""
        response = client.get('/api/projects/test-project-123')
        data = response.get_json()
        project = data['project']
        
        assert 'domain_files' in project
        assert project['domain_files'] == []
    
    @pytest.mark.api
    def test_new_project_has_empty_domain_files(self, client):
        """Newly created project should have empty domain_files"""
        response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'New Project for Domain Files Test'}),
            content_type='application/json'
        )
        assert response.status_code == 201
        data = response.get_json()
        project = data['project']
        
        # New project may or may not have domain_files in response
        # but when fetched, it should be empty
        if 'domain_files' in project:
            assert project['domain_files'] == []


class TestDomainFilesInProjectList:
    """Test domain files appear in project list"""
    
    @pytest.mark.api
    def test_list_projects_includes_domain_files(self, client, project_with_domain_files):
        """List projects should include domain_files for each project"""
        response = client.get('/api/projects')
        assert response.status_code == 200
        data = response.get_json()
        
        # Find our test project
        test_project = next(
            (p for p in data['projects'] if p['key'] == 'domain-files-test'),
            None
        )
        
        if test_project:
            assert 'domain_files' in test_project
            assert len(test_project['domain_files']) == 3


class TestDomainFilesSorting:
    """Test domain files are sorted correctly"""
    
    @pytest.mark.api
    def test_domain_files_sorted_by_modified(self, client, project_with_domain_files):
        """Domain files should be sorted by modified date (most recent first)"""
        response = client.get('/api/projects/domain-files-test')
        data = response.get_json()
        project = data['project']
        
        domain_files = project['domain_files']
        if len(domain_files) > 1:
            # Check that dates are in descending order
            dates = [f['modified_at'] for f in domain_files]
            assert dates == sorted(dates, reverse=True)


# Run domain files tests
if __name__ == '__main__':
    pytest.main([__file__, '-v', '-m', 'api'])

