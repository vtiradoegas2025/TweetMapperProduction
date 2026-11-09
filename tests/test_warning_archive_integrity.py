"""Warning context includes existing events and reports its real time coverage."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from backend_api.services.domain_service import DomainService
from backend_api.services.warning_service import WarningArchiveError, WarningService

KEY = 'test-project-123'
START, END = '2024-05-25T23:00:00Z', '2024-05-26T00:00:00Z'


def document(*placemarks):
    return '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>' + ''.join(placemarks) + '</Document></kml>'


def warning(identifier='1', begin='2024-05-25T22:30:00Z', end='2024-05-25T23:30:00Z', span=True):
    validity = f'<TimeSpan><begin>{begin}</begin><end>{end}</end></TimeSpan>' if span else ''
    return f'''<Placemark><name>OUN.TO.W.{identifier} Tornado Warning</name>{validity}
    <description><![CDATA[Issued: {begin} <br/> Expires: {end} <br/> Status: NEW <br/> Geometry Type: P]]></description>
    <Polygon><outerBoundaryIs><LinearRing><coordinates>
    -98,35 -97,35 -97,36 -98,36 -98,35
    </coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark>'''


@pytest.fixture(autouse=True)
def prepared(temp_project_dir, monkeypatch):
    area = {'type': 'FeatureCollection', 'features': [{'type': 'Feature', 'properties': {}, 'geometry': {
        'type': 'Polygon', 'coordinates': [[[-99, 34], [-96, 34], [-96, 37], [-99, 37], [-99, 34]]]}}]}
    DomainService.export_domain(area, {'start_time': START, 'end_time': END}, KEY)
    monkeypatch.setattr(WarningService, '_cache', {})
    monkeypatch.setattr(WarningService, '_inflight', {})


def test_interval_includes_warnings_already_active_at_start_and_deduplicates(monkeypatch):
    existing, during = warning(), warning('2', '2024-05-25T23:10:00Z', '2024-05-25T23:50:00Z')
    fetch = Mock(side_effect=lambda params: document(existing) if params['timeopt'] == '2' else document(existing, during))
    monkeypatch.setattr(WarningService, '_fetch_kml', fetch)
    result = WarningService.get_warnings(KEY)
    assert result['count'] == 2
    assert {call.args[0]['timeopt'] for call in fetch.call_args_list} == {'1', '2'}
    assert all(call.args[0]['addsvs'] == '1' for call in fetch.call_args_list)
    assert result['window']['unknown_validity_count'] == 0
    assert result['warnings']['features'][0]['properties']['valid_from']


def test_timespan_excludes_geometry_outside_selected_event_even_if_description_overlaps(monkeypatch):
    raw = warning().replace('2024-05-25T22:30:00Z</begin>', '2024-05-25T21:00:00Z</begin>')
    raw = raw.replace('2024-05-25T23:30:00Z</end>', '2024-05-25T22:00:00Z</end>')
    monkeypatch.setattr(WarningService, '_fetch_kml', lambda params: document(raw))
    assert WarningService.get_warnings(KEY)['count'] == 0


def test_point_window_uses_only_one_query_and_excludes_expiration_boundary(monkeypatch):
    fetch = Mock(return_value=document(warning(end=START), warning('2')))
    monkeypatch.setattr(WarningService, '_fetch_kml', fetch)
    result = WarningService.get_warnings(KEY, start=START, end=START)
    assert result['count'] == 1
    assert result['window']['mode'] == 'point'
    assert fetch.call_count == 1 and fetch.call_args.args[0]['timeopt'] == '2'


@pytest.mark.parametrize('start,end', [('bad', END), (START, 'bad'), (END, START)])
def test_invalid_or_reversed_window_never_calls_provider(monkeypatch, start, end):
    fetch = Mock()
    monkeypatch.setattr(WarningService, '_fetch_kml', fetch)
    with pytest.raises(WarningArchiveError):
        WarningService.get_warnings(KEY, start=start, end=end)
    fetch.assert_not_called()


def test_coverage_limit_is_explicit_and_cache_keeps_each_requested_range(monkeypatch):
    fetch = Mock(return_value=document())
    monkeypatch.setattr(WarningService, '_fetch_kml', fetch)
    first = WarningService.get_warnings(KEY, start=START, end='2024-06-01T00:00:00Z')
    second = WarningService.get_warnings(KEY, start=START, end='2024-06-02T00:00:00Z')
    assert first['window']['truncated'] and second['window']['truncated']
    assert first['window']['end'] == '2024-05-28T23:00:00Z'
    assert first['window']['requested_end'] == '2024-06-01T00:00:00Z'
    assert second['window']['requested_end'] == '2024-06-02T00:00:00Z'
    assert fetch.call_count == 2


def test_html_upstream_error_is_not_a_successful_no_warnings_result(monkeypatch):
    monkeypatch.setattr(WarningService, '_fetch_kml', lambda params: '<html><body>Archive unavailable</body></html>')
    with pytest.raises(WarningArchiveError, match='invalid KML'):
        WarningService.get_warnings(KEY)


def test_incoherent_polygon_time_metadata_fails_as_unavailable(monkeypatch):
    monkeypatch.setattr(WarningService, '_fetch_kml', lambda params: document(warning(begin='not-a-time')))
    with pytest.raises(WarningArchiveError, match='validity'):
        WarningService.get_warnings(KEY)


def test_ten_users_share_one_cold_warning_fetch_pair(monkeypatch):
    fetch = Mock(return_value=document(warning()))
    monkeypatch.setattr(WarningService, '_fetch_kml', fetch)
    with ThreadPoolExecutor(max_workers=10) as pool:
        values = list(pool.map(lambda _: WarningService.get_warnings(KEY), range(10)))
    assert all(value['count'] == 1 for value in values)
    assert fetch.call_count == 2


def test_identical_warning_labels_keep_their_own_polygon_timespans(monkeypatch):
    first = warning()
    followup = warning().replace('2024-05-25T22:30:00Z</begin>', '2024-05-25T23:40:00Z</begin>')
    followup = followup.replace('2024-05-25T23:30:00Z</end>', '2024-05-25T23:55:00Z</end>')
    monkeypatch.setattr(WarningService, '_fetch_kml', lambda params: document(first, followup))
    result = WarningService.get_warnings(KEY, start=START, end=START)
    assert result['count'] == 1
    assert result['warnings']['features'][0]['properties']['valid_from'] == '2024-05-25T22:30:00Z'
