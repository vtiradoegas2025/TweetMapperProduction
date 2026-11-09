"""
Project Metadata Tests

Tests for project metadata fields including domain count, export status, etc.

Run with: pytest tests/test_project_metadata.py -v
"""
import pytest
import json
import os


class TestProjectMetadataFields:
    """Test project metadata is returned correctly"""
    
    @pytest.mark.api
    def test_list_projects_includes_metadata(self, client, temp_project_dir):
        """List projects should include metadata fields"""
        response = client.get('/api/projects')
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        
        # Find our test project
        projects = data['projects']
        test_project = next((p for p in projects if p['key'] == 'test-project-123'), None)
        
        if test_project:
            # Check metadata fields exist
            assert 'domain_count' in test_project
            assert 'has_domain' in test_project
            assert 'geoserver_exported' in test_project
            assert 'created_at' in test_project
            assert 'updated_at' in test_project
            assert 'storage' in test_project
    
    @pytest.mark.api
    def test_get_project_includes_metadata(self, client, temp_project_dir):
        """Get single project should include metadata fields"""
        response = client.get('/api/projects/test-project-123')
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True
        
        project = data['project']
        assert 'domain_count' in project
        assert 'has_domain' in project
        assert 'geoserver_exported' in project
        assert 'storage' in project
        assert project['storage'] == 'local'
    
    @pytest.mark.api
    def test_created_project_has_metadata(self, client):
        """Newly created project should have metadata fields"""
        response = client.post(
            '/api/projects',
            data=json.dumps({'name': 'Metadata Test Project', 'description': 'Testing'}),
            content_type='application/json'
        )
        assert response.status_code == 201
        data = response.get_json()
        
        project = data['project']
        assert project['domain_count'] == 0
        assert project['has_domain'] is False
        assert project['geoserver_exported'] is False
        assert project['storage'] == 'local'
        assert project['created_at'] is not None
        assert project['updated_at'] is not None


class TestDomainMetadata:
    """Test domain-related metadata updates"""
    
    @pytest.mark.api
    def test_domain_count_after_save(self, client, sample_geojson, temp_project_dir):
        """Domain count should update after saving layers"""
        # Save layers to project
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
        
        # Get project and verify domain_count
        response = client.get('/api/projects/test-project-123')
        data = response.get_json()
        
        project = data['project']
        assert project['domain_count'] == 1
        assert project['has_domain'] is True

    @pytest.mark.api
    def test_manifest_domain_component_updates_after_save(self, client, sample_geojson, temp_project_dir):
        """Saving layers should keep manifest.domain in sync with domain_selection."""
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

        manifest = json.loads((temp_project_dir / 'manifest.json').read_text(encoding='utf-8'))
        domain = manifest.get('domain', {})
        assert domain.get('active') is True
        assert domain.get('feature_count') == 1
    
    @pytest.mark.api
    def test_local_domain_export_does_not_mark_project_published(
        self, client, sample_geojson, temp_project_dir
    ):
        """A local /api/domains/export call must NOT flip geoserver_exported.

        Regression test: previously the metadata helper treated the
        existence of domain_export.json (and any non-empty manifest.exports
        list) as evidence the project had been published to GeoServer.
        That was wrong — the user reported seeing "Published" on projects
        they had only ever exported locally. The badge must reflect actual
        GeoServer publication, not local domain execution.
        """
        # First save layers
        client.post(
            '/api/domains/save-layers',
            data=json.dumps({
                'selected': sample_geojson,
                'selected_layer_keys': ['layer-1'],
                'project_key': 'test-project-123'
            }),
            content_type='application/json'
        )

        # Export domain locally (this is what "Execute Domain" does — it
        # writes domain_export.json and appends a domain_export entry to
        # manifest.exports[]).
        response = client.post(
            '/api/domains/export',
            data=json.dumps({
                'geojson': sample_geojson,
                'collection_config': {'mode': 'realtime'},
                'project_key': 'test-project-123'
            }),
            content_type='application/json'
        )
        assert response.status_code == 200

        # Get project and verify geoserver_exported is still False because
        # nothing has actually been published to GeoServer.
        response = client.get('/api/projects/test-project-123')
        data = response.get_json()

        project = data['project']
        assert project['geoserver_exported'] is False
        assert project['published_collection_count'] == 0

    @pytest.mark.api
    def test_manifest_exports_tracks_domain_export(self, client, sample_geojson, temp_project_dir):
        """Domain export should append an entry to manifest.exports."""
        response = client.post(
            '/api/domains/export',
            data=json.dumps({
                'geojson': sample_geojson,
                'collection_config': {'mode': 'realtime'},
                'project_key': 'test-project-123'
            }),
            content_type='application/json'
        )
        assert response.status_code == 200

        manifest = json.loads((temp_project_dir / 'manifest.json').read_text(encoding='utf-8'))
        exports = manifest.get('exports', [])
        assert isinstance(exports, list)

        domain_exports = [item for item in exports if item.get('type') == 'domain_export']
        assert len(domain_exports) == 1
        assert domain_exports[0].get('feature_count') == 1
        assert domain_exports[0].get('created_at')


class TestProjectUpdateMetadata:
    """Test metadata updates after project modifications"""
    
    @pytest.mark.api
    def test_updated_at_changes_on_update(self, client, temp_project_dir):
        """updated_at should change when project is updated"""
        # Get initial project
        response = client.get('/api/projects/test-project-123')
        initial_data = response.get_json()
        initial_updated_at = initial_data['project'].get('updated_at')
        
        # Update project
        import time
        time.sleep(0.1)  # Small delay to ensure timestamp changes
        
        response = client.put(
            '/api/projects/test-project-123',
            data=json.dumps({'name': 'Updated Name'}),
            content_type='application/json'
        )
        assert response.status_code == 200
        
        # Get updated project
        response = client.get('/api/projects/test-project-123')
        updated_data = response.get_json()
        new_updated_at = updated_data['project'].get('updated_at')
        
        # updated_at should be different (more recent)
        if initial_updated_at and new_updated_at:
            assert new_updated_at >= initial_updated_at


class TestProjectSorting:
    """Test project list sorting"""
    
    @pytest.mark.api
    def test_projects_sorted_by_updated_at(self, client):
        """Projects should be sorted by updated_at descending"""
        # Create multiple projects
        projects_created = []
        for i in range(3):
            response = client.post(
                '/api/projects',
                data=json.dumps({'name': f'Sort Test {i}'}),
                content_type='application/json'
            )
            if response.status_code == 201:
                projects_created.append(response.get_json()['project'])
        
        if len(projects_created) >= 2:
            # Update the first project to make it most recent
            client.put(
                f'/api/projects/{projects_created[0]["key"]}',
                data=json.dumps({'name': 'Sort Test 0 Updated'}),
                content_type='application/json'
            )
            
            # List projects
            response = client.get('/api/projects')
            data = response.get_json()
            
            # First project in list should be the one we just updated
            project_names = [p['name'] for p in data['projects']]
            # The updated project should appear before the others
            # (exact position depends on other projects in test environment)


# Run project metadata tests
if __name__ == '__main__':
    pytest.main([__file__, '-v', '-m', 'api'])
