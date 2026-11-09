import pytest

from backend_api.utils.kml_parser import kml_to_geojson, parse_kml_content


def _single_feature_props(kml_content: str):
    placemarks, styles, folders = parse_kml_content(kml_content)
    geojson = kml_to_geojson(placemarks, styles, folders)
    assert geojson["features"], "Expected at least one parsed feature"
    return geojson["features"][0]["properties"]


class TestKmlInlineStyleSelection:
    @pytest.mark.api
    def test_prefers_filled_polystyle_over_boundary_linestyle(self):
        kml = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://earth.google.com/kml/2.2">
  <Document>
    <Folder>
      <name>style_test</name>
      <Placemark>
        <name>5 %</name>
        <Style>
          <LineStyle><color>ff0000ff</color></LineStyle>
          <PolyStyle><fill>0</fill></PolyStyle>
        </Style>
        <Style>
          <LineStyle><color>ffffffff</color></LineStyle>
          <PolyStyle><fill>1</fill><color>c126478b</color></PolyStyle>
        </Style>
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
    </Folder>
  </Document>
</kml>
"""
        props = _single_feature_props(kml)
        assert props["inlineStyleColor"] == "#8b4726"
        assert props["color"] == "#8b4726"

    @pytest.mark.api
    def test_fill_zero_polystyle_does_not_override_fill_enabled_polystyle(self):
        kml = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://earth.google.com/kml/2.2">
  <Document>
    <Folder>
      <name>style_test</name>
      <Placemark>
        <name>Risk Area</name>
        <Style>
          <PolyStyle><fill>0</fill><color>c10000ff</color></PolyStyle>
        </Style>
        <Style>
          <PolyStyle><fill>1</fill><color>c100ff00</color></PolyStyle>
        </Style>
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
    </Folder>
  </Document>
</kml>
"""
        props = _single_feature_props(kml)
        assert props["inlineStyleColor"] == "#00ff00"
        assert props["color"] == "#00ff00"

    @pytest.mark.api
    def test_keeps_linestyle_fallback_when_no_polystyle_color_exists(self):
        kml = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://earth.google.com/kml/2.2">
  <Document>
    <Folder>
      <name>style_test</name>
      <Placemark>
        <name>Boundary</name>
        <Style>
          <LineStyle><color>ff0000ff</color></LineStyle>
          <PolyStyle><fill>0</fill></PolyStyle>
        </Style>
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
    </Folder>
  </Document>
</kml>
"""
        props = _single_feature_props(kml)
        assert props["inlineStyleColor"] == "#ff0000"
        assert props["color"] == "#ff0000"
