"""ArcGIS transfer-limit responses must not silently omit survey evidence."""
import pytest

from backend_services.dat_noaa.client import DATClient


def feature(oid):
    return {'type': 'Feature', 'properties': {'objectid': oid},
            'geometry': {'type': 'Point', 'coordinates': [-97, 35]}}


def test_short_transfer_limited_spatial_pages_continue_by_requested_page_size(monkeypatch):
    from backend_services.dat_noaa.client import PAGE_SIZE
    source = DATClient()
    rows = [feature(oid) for oid in range(1, 6)]
    offsets = []

    def request(layer, operation, params):
        offset = params['resultOffset']
        offsets.append(offset)
        index = offset // PAGE_SIZE * 2
        return {'type': 'FeatureCollection', 'features': rows[index:index + 2],
                'exceededTransferLimit': index + 2 < len(rows)}

    monkeypatch.setattr(source, '_request', request)
    result = source.query_features(0, max_features=10)
    assert [row['properties']['objectid'] for row in result['features']] == [1, 2, 3, 4, 5]
    assert offsets == [0, PAGE_SIZE, PAGE_SIZE * 2]
    assert not result.get('truncated')


def test_empty_transfer_limited_spatial_page_continues_until_source_reports_complete(monkeypatch):
    from backend_services.dat_noaa.client import PAGE_SIZE
    source = DATClient()
    calls = []

    def request(layer, operation, params):
        calls.append(params['resultOffset'])
        return {'features': [] if len(calls) == 1 else [feature(7)],
                'exceededTransferLimit': len(calls) == 1}

    monkeypatch.setattr(source, '_request', request)
    result = source.query_features(0, max_features=10)
    assert calls == [0, PAGE_SIZE]
    assert result['features'] == [feature(7)]
    assert not result.get('truncated')


def test_never_ending_empty_pages_are_bounded_and_marked_incomplete(monkeypatch):
    import backend_services.dat_noaa.client as provider
    monkeypatch.setattr(provider, 'MAX_QUERY_PAGES', 3)
    source = DATClient()
    offsets = []
    def request(layer, operation, params):
        offsets.append(params['resultOffset'])
        return {'features': [], 'exceededTransferLimit': True}
    monkeypatch.setattr(source, '_request', request)
    result = source.query_features(0, max_features=10)
    assert len(offsets) == 3
    assert result.get('truncated') is True


def test_cancelled_partial_query_is_marked_incomplete(monkeypatch):
    source = DATClient()
    states = iter([False, True])
    monkeypatch.setattr(source, '_request', lambda *args: {
        'features': [feature(1)], 'exceededTransferLimit': True})
    result = source.query_features(0, max_features=10, cancel_check=lambda: next(states))
    assert len(result['features']) == 1
    assert result.get('truncated') is True


def test_attachment_paging_preserves_all_photos_and_original_metadata(monkeypatch):
    from backend_services.dat_noaa.client import PAGE_SIZE
    source = DATClient()
    offsets = []
    photos = [{'id': photo_id, 'name': f'{photo_id}.jpg', 'size': 12,
               'contentType': 'image/jpeg', 'globalId': f'source-photo-{photo_id}'}
              for photo_id in (21, 22, 23)]
    def request(layer, operation, params):
        assert operation == 'queryAttachments'
        offsets.append(params['resultOffset'])
        index = params['resultOffset'] // PAGE_SIZE * 2
        return {'attachmentGroups': [{'parentObjectId': 7,
                                     'attachmentInfos': photos[index:index + 2]}],
                'exceededTransferLimit': index + 2 < len(photos)}
    monkeypatch.setattr(source, '_request', request)
    result = source.attachments(0, [7])
    assert offsets == [0, PAGE_SIZE]
    assert [photo['id'] for photo in result[7]] == [21, 22, 23]
    assert result[7][2]['source_metadata'] == photos[2]


def test_attachment_source_ignoring_offset_cannot_duplicate_photos_or_claim_complete(monkeypatch):
    source = DATClient()
    monkeypatch.setattr(source, '_request', lambda *args: {
        'attachmentGroups': [{'parentObjectId': 7, 'attachmentInfos': [{'id': 21}]}],
        'exceededTransferLimit': True})
    with pytest.raises(RuntimeError, match='repeated attachment'):
        source.attachments(0, [7])


def test_never_ending_empty_attachment_pages_are_bounded(monkeypatch):
    import backend_services.dat_noaa.client as provider
    monkeypatch.setattr(provider, 'MAX_QUERY_PAGES', 3)
    source = DATClient()
    calls = []
    def request(*args):
        calls.append(1)
        return {'attachmentGroups': [], 'exceededTransferLimit': True}
    monkeypatch.setattr(source, '_request', request)
    with pytest.raises(RuntimeError, match='page limit'):
        source.attachments(0, [7])
    assert len(calls) == 3
