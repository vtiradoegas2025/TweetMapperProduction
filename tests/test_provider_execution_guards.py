"""All new provider requests must use an executed domain, including after edits."""
from unittest.mock import Mock

import pytest

from backend_api.services.domain_service import DomainService

PROJECT = 'test-project-123'
START = '2024-05-25T18:00:00Z'
END = '2024-05-25T19:00:00Z'


def domain(west=0, hole=False):
    rings = [[[west, 0], [west + 4, 0], [west + 4, 4], [west, 4], [west, 0]]]
    if hole:
        rings.append([[west + 1, 1], [west + 3, 1], [west + 3, 3], [west + 1, 3], [west + 1, 1]])
    return {'type': 'FeatureCollection', 'features': [{'type': 'Feature', 'properties': {},
             'geometry': {'type': 'Polygon', 'coordinates': rings}}]}


@pytest.mark.parametrize('method,path', [
    ('post', '/api/damage/{key}/sync'), ('post', '/api/radar/{key}/render'),
    ('get', '/api/radar/{key}/sites'), ('get', '/api/warnings/{key}'),
])
@pytest.mark.parametrize('previously_executed', [False, True])
def test_provider_routes_reject_unexecuted_or_changed_draft_before_network(
    client, temp_project_dir, monkeypatch, method, path, previously_executed,
):
    import backend_api.services.damage_service as damage
    import backend_api.services.radar_service as radar
    from backend_api.services.warning_service import WarningService
    from backend_api.services.job_service import JobService

    if previously_executed:
        DomainService.export_domain(domain(), project_key=PROJECT)
    DomainService.set_domain(PROJECT, {'geojson': domain(west=10)})
    dat, nexrad, warnings, launch = Mock(), Mock(), Mock(), Mock()
    monkeypatch.setattr(damage, 'DATClient', dat)
    monkeypatch.setattr(radar, 'NEXRADArchiveClient', nexrad)
    monkeypatch.setattr(WarningService, '_fetch_kml', warnings)
    monkeypatch.setattr(JobService, 'run_in_background', launch)
    response = getattr(client, method)(path.format(key=PROJECT),
                                      **({'json': {'start': START, 'end': END}} if method == 'post'
                                         else {'query_string': {'start': START, 'end': END}}))
    assert response.status_code == 400
    assert 'Execute a domain' in response.get_json()['error']
    for external in (dat, nexrad, warnings, launch):
        external.assert_not_called()


def test_provider_service_entrypoints_also_reject_drafts(temp_project_dir):
    from backend_api.services.damage_service import DamageService, DamageSyncError
    from backend_api.services.radar_service import RadarService, RadarRenderError
    from backend_api.services.warning_service import WarningService, WarningArchiveError
    DomainService.set_domain(PROJECT, {'geojson': domain()})
    upstream = Mock()
    with pytest.raises(DamageSyncError, match='Execute a domain'):
        DamageService.sync(PROJECT, client=upstream)
    with pytest.raises(RadarRenderError, match='Execute a domain'):
        RadarService.render_loop(PROJECT, client=upstream)
    with pytest.raises(RadarRenderError, match='Execute a domain'):
        RadarService.candidate_sites(PROJECT)
    with pytest.raises(WarningArchiveError, match='Execute a domain'):
        WarningService.get_warnings(PROJECT)
    assert upstream.mock_calls == []


def test_warning_cache_changes_when_polygon_hole_changes_with_identical_bbox(temp_project_dir, monkeypatch):
    from backend_api.services.warning_service import WarningService
    fetch = Mock(return_value='''<kml xmlns="http://www.opengis.net/kml/2.2"><Document><Placemark>
    <name>OUN.SV.W.1 Severe Thunderstorm Warning</name><Polygon><outerBoundaryIs><LinearRing>
    <coordinates>1.5,1.5 2.5,1.5 2.5,2.5 1.5,2.5 1.5,1.5</coordinates>
    </LinearRing></outerBoundaryIs></Polygon></Placemark></Document></kml>''')
    monkeypatch.setattr(WarningService, '_fetch_kml', fetch)
    monkeypatch.setattr(WarningService, '_cache', {})
    DomainService.export_domain(domain(), project_key=PROJECT)
    assert WarningService.get_warnings(PROJECT, start=START, end=END)['count'] == 1
    DomainService.export_domain(domain(hole=True), project_key=PROJECT)
    assert WarningService.get_warnings(PROJECT, start=START, end=END)['count'] == 0
    # Each interval includes both events issued during it and events already
    # active at its start. A changed polygon hole needs a new pair of queries.
    assert fetch.call_count == 4
    assert sorted(call.args[0]['timeopt'] for call in fetch.call_args_list) == ['1', '1', '2', '2']


def test_radar_candidate_cache_changes_when_executed_bounds_change(temp_project_dir, monkeypatch):
    import backend_api.services.radar_service as radar
    nearest = Mock(side_effect=[[{'icao': 'KTLX'}], [{'icao': 'KLSX'}]])
    upstream = Mock()
    upstream.count_volumes.return_value = 1
    monkeypatch.setattr(radar, 'nearest_sites', nearest)
    monkeypatch.setattr(radar, 'NEXRADArchiveClient', Mock(return_value=upstream))
    monkeypatch.setattr(radar.RadarService, '_sites_cache', {})
    DomainService.export_domain(domain(), project_key=PROJECT)
    first = radar.RadarService.candidate_sites(PROJECT, start=START, end=END)
    DomainService.export_domain(domain(west=10), project_key=PROJECT)
    second = radar.RadarService.candidate_sites(PROJECT, start=START, end=END)
    assert first['default_site'] == 'KTLX'
    assert second['default_site'] == 'KLSX'
    assert nearest.call_count == 2
