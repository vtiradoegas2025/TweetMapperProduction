"""Search termination, geolocation, and exact-domain collection contracts."""
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest
from shapely.geometry import Point

from backend_api.utils.domain_bounds import resolve_project_domain
from backend_services.twitter_api_io_v2.client import TwitterApiIOClient, TweetSearchError, _normalize_tweet
from backend_services.twitter_api_io_v2.domain_collector_v2 import apply_collection_filters
from backend_services.twitter_api_io_v2.query_builder import build_query
from backend_services.twitter_api_io_v2.text_geolocation import extract_location_from_text

WINDOW = (datetime(2024, 5, 25, tzinfo=timezone.utc), datetime(2024, 5, 26, tzinfo=timezone.utc))
BOUNDS = {'west': -99, 'east': -94, 'south': 34, 'north': 38}


def search(monkeypatch, pages, limit=100, **kwargs):
    monkeypatch.setenv('TWITTERAPIIO_KEY', 'dummy')
    client = TwitterApiIOClient()
    client._request = Mock(side_effect=pages)
    return client, lambda: client.search_tweets('weather', WINDOW, max_results=limit, **kwargs)


def test_terminal_page_cursor_does_not_cause_an_extra_paid_request(monkeypatch):
    client, run = search(monkeypatch, [{'tweets': [{'id': 'one'}], 'has_next_page': False, 'next_cursor': 'terminal'}])
    assert [t['id'] for t in run()] == ['one']
    assert client._request.call_count == 1


def test_selected_time_window_scopes_all_raw_or_branches(monkeypatch):
    monkeypatch.setenv('TWITTERAPIIO_KEY', 'dummy')
    client = TwitterApiIOClient()
    client._request = Mock(return_value={'tweets': [], 'has_next_page': False})
    client.search_tweets('hail OR tornado', WINDOW)
    query = client._request.call_args.kwargs['params']['query']
    assert query == f'(hail OR tornado) since_time:{int(WINDOW[0].timestamp())} until_time:{int(WINDOW[1].timestamp())}'


def test_overlapping_pages_dedupe_before_spending_result_limit(monkeypatch):
    batches = []
    client, run = search(monkeypatch, [
        {'tweets': [{'id': 'one'}, {'id': 'one'}], 'has_next_page': True, 'next_cursor': 'second'},
        {'tweets': [{'id': 'one'}, {'id': 'two'}], 'has_next_page': False},
    ], limit=2, on_batch=lambda batch, total: batches.append(([t['id'] for t in batch], total)))
    assert [t['id'] for t in run()] == ['one', 'two']
    assert batches == [(['one'], 1), (['two'], 2)]
    assert client._request.call_count == 2


def test_cyclic_cursor_stops_and_exposes_partial_rows(monkeypatch):
    client, run = search(monkeypatch, [
        {'tweets': [{'id': 'one'}], 'next_cursor': 'repeat'},
        {'tweets': [{'id': 'two'}], 'next_cursor': 'repeat'},
    ])
    with pytest.raises(TweetSearchError, match='repeated a cursor') as exc:
        run()
    assert [t['id'] for t in exc.value.partial_tweets] == ['one', 'two']
    assert client._request.call_count == 2


@pytest.mark.parametrize('page,message', [
    ({'status': 'error', 'message': 'quota exceeded'}, 'quota exceeded'),
    ({'error': {'code': 400}}, 'search failed'),
    ({'tweets': {}, 'has_next_page': False}, 'tweet list'),
    ({'tweets': [], 'has_next_page': True}, 'without a pagination cursor'),
    ({'tweets': [], 'has_next_page': 'false'}, 'invalid pagination flag'),
])
def test_provider_failures_never_masquerade_as_successful_empty_search(monkeypatch, page, message):
    _, run = search(monkeypatch, [page])
    with pytest.raises(TweetSearchError, match=message):
        run()


def test_failed_later_page_preserves_earlier_rows(monkeypatch):
    _, run = search(monkeypatch, [{'tweets': [{'id': 'one'}], 'next_cursor': 'two'}, RuntimeError('provider timeout')])
    with pytest.raises(TweetSearchError, match='provider timeout') as exc:
        run()
    assert [t['id'] for t in exc.value.partial_tweets] == ['one']


def test_endless_empty_pages_have_a_bounded_request_budget(monkeypatch):
    client, run = search(monkeypatch, [{'tweets': [], 'next_cursor': str(n)} for n in range(10)])
    with pytest.raises(TweetSearchError, match='no new tweets for three pages'):
        run()
    assert client._request.call_count == 3


def test_empty_page_with_a_valid_cursor_can_precede_real_results(monkeypatch):
    _, run = search(monkeypatch, [{'tweets': [], 'next_cursor': 'next'}, {'tweets': [{'id': 'one'}], 'has_next_page': False}])
    assert [t['id'] for t in run()] == ['one']


@pytest.mark.parametrize('raw', [
    {'geo': {'place': {'geo': None}}},
    {'place': {'bounding_box': {'coordinates': [[]]}}},
    {'text': {'not': 'text'}, 'geo': []},
    {'geo': {'coordinates': {'coordinates': [True, 35]}}},
    {'place': {'bbox': [-1000, -500, 800, 570]}},
    {'place': {'bbox': [-94, 38, -99, 34]}},
])
def test_malformed_geo_never_crashes_the_search_or_fabricates_a_valid_point(raw):
    tweet = _normalize_tweet({'id': 'bad-geo', **raw})
    assert tweet['geo'].get('coordinates') is None


def test_root_exact_coordinates_take_precedence_over_a_place_centroid():
    tweet = _normalize_tweet({'id': 'one', 'coordinates': {'type': 'Point', 'coordinates': [-97.5, 35.5, 100]},
                              'geo': {'place': {'bbox': [-99, 34, -94, 38]}}})
    assert tweet['geo']['coordinates']['coordinates'] == [-97.5, 35.5]
    assert tweet['geo']['coordinate_source'] == 'exact'


def test_string_false_verification_is_not_a_verified_account():
    tweet = _normalize_tweet({'id': 'one', 'author': {'verified': 'false'},
                              'geo': {'coordinates': {'coordinates': [-97.5, 35.5]}}})
    kept, counts = apply_collection_filters([tweet], {'domain_bounds': BOUNDS, 'verified_only': True})
    assert kept == []
    assert counts['dropped_unverified'] == 1


@pytest.mark.parametrize('text', ['norman, ok', 'Damage Near Norman, OK', 'Tornado near norman, oklahoma tonight'])
def test_city_case_and_surrounding_sentence_do_not_hide_supported_locations(text):
    geo = extract_location_from_text(text)
    assert geo['coordinates']['coordinates'] == [-97.44, 35.22]
    assert geo['coordinate_source'] == 'text_city'


def test_relative_location_keeps_its_offset_with_lowercase_full_state_name():
    geo = extract_location_from_text('3 miles northeast of norman, oklahoma')
    lon, lat = geo['coordinates']['coordinates']
    assert lon > -97.44 and lat > 35.22
    assert geo['coordinate_source'] == 'text_city'


def test_city_gazetteer_does_not_assign_a_city_to_the_wrong_state():
    assert extract_location_from_text('Chowchilla, TX') is None
    assert extract_location_from_text('Joplin, OK') is None
    assert extract_location_from_text('Chowchilla, CA')['coordinates']['coordinates'] == [-120.2419783, 37.1161043]
    assert extract_location_from_text('Cache, OK')['coordinates']['coordinates'] == [-98.63, 34.63]


@pytest.mark.parametrize('text', ["35°75'N 97°20'W", "35°20'90\"N 97°20'W", "95°20'N 97°20'W"])
def test_invalid_dms_coordinates_do_not_create_exact_map_pins(text):
    assert extract_location_from_text(text) is None


@pytest.mark.parametrize('text', ['LAT: 35.22 LON: -97.44', 'lng: -97.44 lat: 35.22'])
def test_explicit_coordinate_labels_are_case_insensitive_and_support_both_orders(text):
    assert extract_location_from_text(text)['coordinates']['coordinates'] == [-97.44, 35.22]


def test_shared_filters_geolocate_normalized_legacy_text_and_normalize_blocked_handles():
    raw = {'id': 'legacy', 'text': 'norman, ok', 'author': {'username': 'Blocked'}, 'geo': {}}
    kept, counts = apply_collection_filters([raw], {'domain_bounds': BOUNDS, 'blocked_users': [' @BLOCKED ']})
    assert not kept and counts['dropped_blocked_users'] == 1
    assert raw['geo']['coordinate_source'] == 'text_city'


def test_bad_rows_and_nonfinite_points_do_not_abort_good_rows_or_pass_domain_checks():
    rows = [None, {'id': 'invalid', 'geo': {'coordinates': {'coordinates': [float('nan'), 35]}}},
            {'id': 'good', 'geo': {'coordinates': {'coordinates': [-97.5, 35.5]}},
             'author': [], 'public_metrics': {'like_count': 'invalid'}}]
    kept, counts = apply_collection_filters(rows, {'domain_bounds': BOUNDS})
    assert [t['id'] for t in kept] == ['good']
    assert counts['dropped_invalid_tweets'] == 1
    assert counts['dropped_invalid_coordinates'] == 1


def test_query_builder_trims_hashtags_before_prefixing():
    assert build_query(['  tornado  ', ' #hail ']) == '(#tornado OR #hail)'


def test_collection_resolver_requires_execution_and_rejects_corrupt_legacy_polygon(monkeypatch):
    from backend_api.services.domain_service import DomainService
    draft = {'geojson': {'type': 'FeatureCollection', 'features': [{
        'type': 'Feature', 'properties': {}, 'geometry': {'type': 'Polygon',
        'coordinates': [[[-99, 34], [-94, 34], [-94, 38], [-99, 38], [-99, 34]]]},
    }]}}
    monkeypatch.setattr(DomainService, 'get_domain', lambda _: draft)
    assert resolve_project_domain('project', require_executed=True) == (None, None)
    draft['executed_at'] = '2024-05-25T00:00:00Z'
    bounds, geometry = resolve_project_domain('project', require_executed=True)
    assert bounds == BOUNDS
    assert geometry.covers(Point(-97.5, 35.5))
    draft['geojson']['features'][0]['geometry']['coordinates'] = [[[-99, 34], [-94, 38], [-94, 34], [-99, 38], [-99, 34]]]
    assert resolve_project_domain('project', require_executed=True) == (None, None)
