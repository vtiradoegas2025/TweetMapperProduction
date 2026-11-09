"""Provider/file contract regressions found during the maintainer handoff."""
import json
import sqlite3
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import geopandas as gpd
import pytest
import requests
from shapely.geometry import Point, shape

from backend_api.utils.domain_bounds import build_domain_geometry
from backend_api.utils.kml_parser import kml_to_geojson, parse_kml_content
from backend_services.dat_noaa.client import DATClient
from backend_services.geoserver.geoserver_client import GeoServerClient, _write_geopackage
from backend_services.nexrad.client import NEXRADArchiveClient
from backend_services.twitter_api_io_v2.client import _normalize_tweet
from backend_services.twitter_api_io_v2.domain_collector_v2 import apply_collection_filters


def test_provider_engagement_survives_normalization_and_collection_filter():
    tweet = _normalize_tweet({
        'id': 'provider-tweet', 'text': 'Norman, OK tornado',
        'likeCount': 150, 'retweetCount': 25, 'replyCount': 7, 'quoteCount': 4,
    })
    assert tweet['public_metrics'] == {
        'like_count': 150, 'retweet_count': 25, 'reply_count': 7, 'quote_count': 4,
    }
    kept, counts = apply_collection_filters([tweet], {
        'min_likes': 100,
        'domain_bounds': {'west': -99, 'south': 34, 'east': -96, 'north': 37},
    })
    assert [t['id'] for t in kept] == ['provider-tweet']
    assert counts['dropped_likes'] == 0


def test_normalized_zero_counter_is_preserved_and_malformed_counter_falls_back():
    tweet = _normalize_tweet({
        'likeCount': 150, 'replyCount': '7', 'retweetCount': 'invalid',
        'public_metrics': {'like_count': 0, 'reply_count': None},
    })
    assert tweet['public_metrics'] == {
        'like_count': 0, 'retweet_count': 0, 'reply_count': 7, 'quote_count': 0,
    }


def _polygon(outer, hole=None):
    inner = (f'<innerBoundaryIs><LinearRing><coordinates>{hole}</coordinates>'
             '</LinearRing></innerBoundaryIs>') if hole else ''
    return (f'<Polygon><outerBoundaryIs><LinearRing><coordinates>{outer}</coordinates>'
            f'</LinearRing></outerBoundaryIs>{inner}</Polygon>')


def _parse_geometry(content, namespace='http://www.opengis.net/kml/2.2'):
    parsed = parse_kml_content(
        f'<kml xmlns="{namespace}"><Document><Placemark><name>Domain</name>'
        f'{content}</Placemark></Document></kml>'
    )
    return kml_to_geojson(*parsed)


@pytest.mark.parametrize('namespace', ['http://www.opengis.net/kml/2.2', 'http://earth.google.com/kml/2.2'])
def test_kml_nested_multigeometry_preserves_polygons_and_holes(namespace):
    first = _polygon('-99,34 -96,34 -96,37 -99,37 -99,34', '-98,35 -97,35 -97,36 -98,36 -98,35')
    second = _polygon('-95,34 -94,34 -94,35 -95,35 -95,34')
    fc = _parse_geometry(f'<MultiGeometry>{first}<MultiGeometry>{second}</MultiGeometry></MultiGeometry>', namespace)
    geometry = fc['features'][0]['geometry']
    assert geometry['type'] == 'MultiPolygon'
    actual = shape(geometry)
    assert not actual.covers(Point(-97.5, 35.5))
    assert actual.covers(Point(-94.5, 34.5))
    prepared = build_domain_geometry(fc)
    assert not prepared.covers(Point(-97.5, 35.5))
    assert prepared.covers(Point(-94.5, 34.5))


def test_kml_mixed_geometries_keep_polygon_and_point_without_weakening_domain():
    polygon = _polygon('-99,34 -96,34 -96,37 -99,37 -99,34', '-98,35 -97,35 -97,36 -98,36 -98,35')
    fc = _parse_geometry(f'<MultiGeometry>{polygon}<Point><coordinates>-95,35</coordinates></Point></MultiGeometry>')
    geometry = fc['features'][0]['geometry']
    assert geometry['type'] == 'GeometryCollection'
    assert [g['type'] for g in geometry['geometries']] == ['Polygon', 'Point']
    prepared = build_domain_geometry(fc)
    assert prepared is not None
    assert not prepared.covers(Point(-97.5, 35.5))
    assert not prepared.covers(Point(-95, 35))


@pytest.mark.parametrize('start,end,expected', [
    ('2024-05-25T19:00:00-05:00', '2024-05-25T20:00:00-05:00', ['2024/05/26/KTLX/']),
    ('2024-05-26T00:00:00+02:00', '2024-05-26T01:00:00+02:00', ['2024/05/25/KTLX/']),
    ('2024-05-25T18:30:00-05:00', '2024-05-25T19:30:00-05:00', ['2024/05/25/KTLX/', '2024/05/26/KTLX/']),
])
def test_radar_lists_utc_archive_days_for_offset_windows(start, end, expected):
    client = NEXRADArchiveClient()
    client._list_prefix = Mock(return_value=[])
    client.list_volumes('KTLX', datetime.fromisoformat(start), datetime.fromisoformat(end))
    assert [call.args[0] for call in client._list_prefix.call_args_list] == expected


def test_radar_returns_scan_on_next_utc_day():
    client = NEXRADArchiveClient()
    key = '2024/05/26/KTLX/KTLX20240526_003000_V06'
    client._list_prefix = lambda prefix: [key] if prefix == '2024/05/26/KTLX/' else []
    found = client.list_volumes('KTLX', datetime.fromisoformat('2024-05-25T19:00:00-05:00'),
                                datetime.fromisoformat('2024-05-25T20:00:00-05:00'))
    assert [k for k, _ in found] == [key]


@pytest.mark.parametrize('total,cap,truncated', [(1000, 500, True), (500, 500, False), (250, 500, False)])
def test_damage_reports_rows_discarded_from_final_page(total, cap, truncated):
    client = DATClient()
    client._request = Mock(return_value={'features': [{'id': i} for i in range(total)]})
    result = client.query_features(0, max_features=cap)
    assert len(result['features']) == min(total, cap)
    assert bool(result.get('truncated')) is truncated


def test_damage_reports_truncation_with_partial_last_page_after_pagination():
    client = DATClient()
    client._request = Mock(side_effect=[{'features': [{'id': i} for i in range(2000)]},
                                       {'features': [{'id': 2000 + i} for i in range(100)]}])
    result = client.query_features(0, max_features=2050)
    assert len(result['features']) == 2050
    assert result['truncated'] is True
    assert client._request.call_args.args[2]['resultOffset'] == 2000


def _source_file(tmp_path):
    source = tmp_path / 'source.geojson'
    source.write_text(json.dumps({'type': 'FeatureCollection', 'features': [
        {'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [-97, 35]},
         'properties': {'id': 'tweet-1', 'fid': 'provider-id', 'geometry': 'original attribute',
                        'tm_fid': 'user field', 'text': 'Weather ☔ | storm\n' * 100,
                        'long_attribute_name': {'nested': ['data']}}},
        {'type': 'Feature', 'geometry': {'type': 'Polygon', 'coordinates': [[[-97, 35], [-96, 35], [-96, 36], [-97, 35]]]},
         'properties': {'id': 'polygon-1', 'text': 'area'}},
    ]}), encoding='utf-8')
    return source


def test_geopackage_preserves_full_attributes_and_mixed_geometry(tmp_path):
    source = _source_file(tmp_path)
    output = tmp_path / 'layer.gpkg'
    _write_geopackage(str(source), output, 'published_layer')
    result = gpd.read_file(output, layer='published_layer')
    assert result.geom_type.tolist() == ['Point', 'Polygon']
    with sqlite3.connect(output) as database:
        row = database.execute('SELECT text, fid, geometry, tm_fid, long_attribute_name FROM published_layer WHERE id=?', ('tweet-1',)).fetchone()
    assert row == ('Weather ☔ | storm\n' * 100, 'provider-id', 'original attribute', 'user field', '{"nested": ["data"]}')


@pytest.mark.parametrize('metadata_status', [200, 404])
def test_geoserver_sends_raw_package_and_checks_feature_type(tmp_path, metadata_status):
    client = GeoServerClient.__new__(GeoServerClient)
    client.config = SimpleNamespace(url='https://example.invalid/geoserver', workspace='tweetmapper',
                                    datastore='tm_store', timeout=30)
    client.session = requests.Session()
    client.session.headers.update({'Content-Type': 'application/json'})
    client.create_workspace = Mock(return_value=True)
    observed = []

    def send(request, **kwargs):
        if request.url.split('?')[0].endswith('/file.gpkg'):
            assert request.headers['Content-Type'] == 'application/geopackage+sqlite3'
            assert request.body.read(16) == b'SQLite format 3\x00'
            assert '/datastores/tm_store_published_layer/' in request.url
            assert 'configure=all' in request.url
            assert 'update=overwrite' in request.url
            status = 201
        else:
            assert '/featuretypes/published_layer' in request.url
            payload = json.loads(request.body)
            assert payload['featureType']['title'] == 'A title'
            status = metadata_status
        observed.append(request)
        response = requests.Response()
        response.status_code = status
        response._content = b'{}'
        return response

    client.session.send = send
    assert client.upload_vector_layer(str(_source_file(tmp_path)), 'published_layer', title='A title') is (metadata_status == 200)
    assert len(observed) == 2
    assert 'LAYERS=tweetmapper%3Apublished_layer' in client.get_layer_url('published_layer')
    # Local package files are always cleaned after success or metadata failure.
    assert observed[0].body.closed


def test_geoserver_rejects_empty_source_before_remote_mutation(tmp_path):
    source = tmp_path / 'empty.geojson'
    source.write_text('{"type":"FeatureCollection","features":[]}')
    client = GeoServerClient.__new__(GeoServerClient)
    client.create_workspace = Mock()
    assert client.upload_vector_layer(str(source), 'layer') is False
    client.create_workspace.assert_not_called()
