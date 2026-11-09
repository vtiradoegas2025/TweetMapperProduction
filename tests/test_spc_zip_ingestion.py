import io
import zipfile
from pathlib import Path

import pytest

from backend_api.utils import geospatial_file_handler as gfh
from backend_api.utils.spc_color_mapping import resolve_feature_color


def _simple_kml(label2: str, fill: str, stroke: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <Placemark>
      <ExtendedData>
        <Data name="LABEL2"><value>{label2}</value></Data>
        <Data name="fill"><value>{fill}</value></Data>
        <Data name="stroke"><value>{stroke}</value></Data>
      </ExtendedData>
      <Polygon>
        <outerBoundaryIs>
          <LinearRing>
            <coordinates>
              -97.5,35.0 -97.0,35.0 -97.0,35.5 -97.5,35.5 -97.5,35.0
            </coordinates>
          </LinearRing>
        </outerBoundaryIs>
      </Polygon>
    </Placemark>
  </Document>
</kml>
"""


class TestSpcZipRouting:
    @pytest.mark.api
    def test_domains_upload_accepts_spc_kml_zip_and_selects_preferred_files(self, client):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as zf:
            # Preferred: timestamped + nolyr.
            zf.writestr(
                'day1otlk_20260305_1300_torn.nolyr.kml',
                _simple_kml('5% Tornado Risk', '#112233', '#445566'),
            )
            # Should be ignored (alias duplicate of timestamped file).
            zf.writestr(
                'day1otlk_torn.nolyr.kml',
                _simple_kml('5% Tornado Risk', '#abcdef', '#123456'),
            )
            # Should be ignored when nolyr exists.
            zf.writestr(
                'day1otlk_20260305_1300_torn.lyr.kml',
                _simple_kml('5% Tornado Risk', '#654321', '#abcdef'),
            )
            # Another selected file to verify multi-file merge behavior.
            zf.writestr(
                'day1otlk_20260305_1300_hail.nolyr.kml',
                _simple_kml('15% Hail Risk', '#334455', '#556677'),
            )
        archive.seek(0)

        response = client.post(
            '/api/domains/upload',
            data={'file': (archive, 'day1otlk_20260305_1300-kml.zip')},
            content_type='multipart/form-data',
        )
        assert response.status_code == 200
        data = response.get_json()
        assert data['success'] is True

        features = data['geojson']['features']
        assert len(features) == 2

        props_by_source = {
            feature['properties']['source_file']: feature['properties']
            for feature in features
        }
        assert set(props_by_source.keys()) == {
            'day1otlk_20260305_1300_torn.nolyr.kml',
            'day1otlk_20260305_1300_hail.nolyr.kml',
        }

        torn_props = props_by_source['day1otlk_20260305_1300_torn.nolyr.kml']
        assert torn_props['hazard_type'] == 'Tornado'
        assert torn_props['hazard_probability'] == '5%'
        # Color should come from SPC fill, not the legacy probability palette.
        assert torn_props['color'] == '#112233'

        hail_props = props_by_source['day1otlk_20260305_1300_hail.nolyr.kml']
        assert hail_props['hazard_type'] == 'Hail'
        assert hail_props['hazard_probability'] == '15%'
        assert hail_props['color'] == '#334455'

    def test_handle_geospatial_zip_prefers_shapefile_when_present(self, tmp_path: Path, monkeypatch):
        archive_path = tmp_path / 'mixed.zip'
        with zipfile.ZipFile(archive_path, 'w', zipfile.ZIP_DEFLATED) as zf:
            zf.writestr('sample.shp', 'placeholder')
            zf.writestr('sample.kml', _simple_kml('5% Tornado Risk', '#112233', '#445566'))

        calls = {'shapefile': 0, 'kml': 0}

        def _fake_shapefile_handler(path: str):
            calls['shapefile'] += 1
            return {'type': 'FeatureCollection', 'features': []}, None

        def _fake_kml_handler(path: str):
            calls['kml'] += 1
            return {'type': 'FeatureCollection', 'features': []}, None

        monkeypatch.setattr(gfh, 'handle_shapefile_zip', _fake_shapefile_handler)
        monkeypatch.setattr(gfh, 'handle_kml_zip', _fake_kml_handler)

        geojson_data, error = gfh.handle_geospatial_zip(str(archive_path))
        assert error is None
        assert geojson_data['type'] == 'FeatureCollection'
        assert calls == {'shapefile': 1, 'kml': 0}

    def test_handle_geospatial_zip_rejects_unsupported_archive(self, tmp_path: Path):
        archive_path = tmp_path / 'unsupported.zip'
        with zipfile.ZipFile(archive_path, 'w', zipfile.ZIP_DEFLATED) as zf:
            zf.writestr('readme.txt', 'not geospatial')

        geojson_data, error = gfh.handle_geospatial_zip(str(archive_path))
        assert geojson_data is None
        assert error == 'No supported geospatial files found in zip archive.'


class TestSpcColorPrecedence:
    def test_prefers_fill_color_over_probability_palette(self):
        props = {'hazard_probability': '5%', 'fill': '#C5A392'}
        assert resolve_feature_color(props) == '#c5a392'

    def test_uses_stroke_color_when_fill_is_missing(self):
        props = {'hazard_probability': '5%', 'stroke': '#8B4726'}
        assert resolve_feature_color(props) == '#8b4726'

    def test_falls_back_to_probability_palette_without_fill_or_stroke(self):
        props = {'hazard_probability': '5%'}
        assert resolve_feature_color(props) == '#00ffff'
