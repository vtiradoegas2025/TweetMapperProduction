"""
KML/KMZ Parser Module
Extracted from domain_web_editor.py for use in backend API
Handles core KML/KMZ parsing and GeoJSON conversion.
"""
import zipfile
# Parse untrusted KML through defusedxml, which hardens against entity-expansion
# ("billion laughs") and quadratic-blowup DoS. stdlib ElementTree does not
# expand external entities by default but is still vulnerable to those, and on
# the single-worker deployment a parse blowup is a whole-process outage. ET is
# only the parse entry point is needed here.
from defusedxml.ElementTree import fromstring as _safe_xml_fromstring
import logging

from backend_api.utils.spc_metadata_extractor import (
    extract_categorical_risk_level,
    extract_hazard_type,
    extract_hazard_probability,
    extract_significant_hazard,
    extract_significant_probability,
    create_friendly_layer_name
)
from backend_api.utils.spc_color_mapping import resolve_feature_color

logger = logging.getLogger(__name__)

# Zip-bomb guards for direct .kmz extraction. A .kmz IS a zip archive, so it
# must be held to the same limits as the .zip upload path (_safe_extract_zip in
# geospatial_file_handler) — otherwise a small, highly-compressed .kmz can
# decompress to many GB in memory. Kept in sync with that module's constants.
MAX_KMZ_ENTRIES = 1000
MAX_KMZ_MEMBER_UNCOMPRESSED_BYTES = 200 * 1024 * 1024  # 200 MB
MAX_KMZ_COMPRESSION_RATIO = 100


def _first_not_none(*elements):
    """Return the first matched XML element without testing its truth value.

    ElementTree/lxml elements historically evaluated false when they had no
    children. That behavior is deprecated, so ``find(...) or find(...)`` can
    skip a valid leaf node today and will change meaning in future releases.
    """
    return next((element for element in elements if element is not None), None)


def _extract_style_color(style_elem, ns):
    """
    Extract best available color from a Style element.

    Returns:
        tuple(hex_color_or_none, priority)
        priority:
            3 = PolyStyle color with fill enabled (preferred for polygons)
            2 = PolyStyle color (fill flag missing/unknown)
            1 = LineStyle color fallback
            0 = no color
    """
    if style_elem is None:
        return None, 0

    # Prefer filled polygon color when available.
    polystyle = _first_not_none(
        style_elem.find('.//kml:PolyStyle', ns),
        style_elem.find('.//PolyStyle'),
        style_elem.find('.//{*}PolyStyle'),
    )
    if polystyle is not None:
        color_elem = _first_not_none(
            polystyle.find('kml:color', ns),
            polystyle.find('color'),
            polystyle.find('{*}color'),
        )
        fill_elem = _first_not_none(
            polystyle.find('kml:fill', ns),
            polystyle.find('fill'),
            polystyle.find('{*}fill'),
        )
        if color_elem is not None and color_elem.text:
            hex_color = convert_kml_color_to_hex(color_elem.text)
            if hex_color:
                fill_value = (fill_elem.text or '').strip() if fill_elem is not None else ''
                if fill_value == '1':
                    return hex_color, 3
                return hex_color, 2

    # Fallback to line color when no polygon fill color is available.
    linestyle = _first_not_none(
        style_elem.find('.//kml:LineStyle', ns),
        style_elem.find('.//LineStyle'),
        style_elem.find('.//{*}LineStyle'),
    )
    if linestyle is not None:
        color_elem = _first_not_none(
            linestyle.find('kml:color', ns),
            linestyle.find('color'),
            linestyle.find('{*}color'),
        )
        if color_elem is not None and color_elem.text:
            hex_color = convert_kml_color_to_hex(color_elem.text)
            if hex_color:
                return hex_color, 1

    return None, 0


def _extract_inline_placemark_color(placemark, ns):
    """
    Extract the most representative inline style color from a Placemark.

    Some SPC placemarks include multiple Style elements where the first is a
    boundary line style and a later style contains the filled polygon color.
    """
    best_color = None
    best_priority = 0

    style_elems = (
        placemark.findall('kml:Style', ns)
        or placemark.findall('Style')
        or placemark.findall('{*}Style')
    )

    for style_elem in style_elems:
        color, priority = _extract_style_color(style_elem, ns)
        if color and priority > best_priority:
            best_color = color
            best_priority = priority

    return best_color


def parse_kml_content(kml_content):
    """
    Parse KML content and extract placemarks with their geometries, styling, and folder structure
    """
    try:
        root = _safe_xml_fromstring(kml_content)
        placemarks = []
        kml_styles = {}
        folder_structure = {}

        # Try with standard KML namespace
        ns = {'kml': 'http://www.opengis.net/kml/2.2'}
        
        # First, extract all styles and style maps
        kml_styles = extract_kml_styles(root, ns)
        logger.debug(f"[KML] Extracted {len(kml_styles)} styles")
        
        # Extract folder structure and placemarks
        document = _first_not_none(
            root.find('kml:Document', ns), root.find('Document'), root.find('{*}Document')
        )
        if document is not None:
            placemarks, folder_structure = extract_folder_structure(document, ns)
        else:
            # If no Document, extract from root
            placemarks, folder_structure = extract_folder_structure(root, ns)
        
        logger.debug(f"[KML] Found {len(placemarks)} placemarks with folder structure")
        return placemarks, kml_styles, folder_structure
    except Exception as e:
        logger.error(f"Error parsing KML content: {e}")
        return [], {}, {}


def extract_folder_structure(element, ns, parent_path=""):
    """
    Recursively extract folder structure and placemarks
    """
    placemarks = []
    folder_structure = {}
    
    for child in element:
        if child.tag.endswith('Folder'):
            folder_name = get_element_name(child, ns)
            current_path = f"{parent_path}/{folder_name}" if parent_path else folder_name
            
            # Store folder info
            folder_structure[current_path] = {
                'name': folder_name,
                'path': current_path,
                'type': 'folder'
            }
            
            # Recursively extract from this folder
            child_placemarks, child_folders = extract_folder_structure(child, ns, current_path)
            placemarks.extend(child_placemarks)
            folder_structure.update(child_folders)
            
        elif child.tag.endswith('Placemark'):
            placemark_data = extract_placemark_data(child, ns, parent_path)
            if placemark_data:
                placemarks.append(placemark_data)
    
    return placemarks, folder_structure


def extract_placemark_data(placemark, ns, parent_path=""):
    """
    Extract data from a placemark
    """
    placemark_data = {}

    # Extract name
    name_elem = _first_not_none(
        placemark.find('kml:name', ns), placemark.find('name'), placemark.find('{*}name')
    )
    placemark_data['name'] = name_elem.text if name_elem is not None else 'Unnamed Placemark'

    # Extract description
    desc_elem = _first_not_none(
        placemark.find('kml:description', ns), placemark.find('description'), placemark.find('{*}description')
    )
    placemark_data['description'] = desc_elem.text if desc_elem is not None else ''
    
    # Extract style URL
    style_url_elem = _first_not_none(
        placemark.find('kml:styleUrl', ns), placemark.find('styleUrl'), placemark.find('{*}styleUrl')
    )
    if style_url_elem is not None:
        placemark_data['styleUrl'] = style_url_elem.text
    else:
        # Try inline StyleMap under Placemark to resolve a normal styleUrl
        try:
            stylemap_elem = _first_not_none(
                placemark.find('kml:StyleMap', ns), placemark.find('StyleMap'), placemark.find('{*}StyleMap')
            )
            if stylemap_elem is not None:
                pairs = stylemap_elem.findall('.//kml:Pair', ns) or stylemap_elem.findall('.//Pair') or stylemap_elem.findall('.//{*}Pair')
                for pair in pairs:
                    key_elem = _first_not_none(
                        pair.find('kml:key', ns), pair.find('key'), pair.find('{*}key')
                    )
                    url_elem = _first_not_none(
                        pair.find('kml:styleUrl', ns), pair.find('styleUrl'), pair.find('{*}styleUrl')
                    )
                    if key_elem is not None and url_elem is not None and key_elem.text == 'normal':
                        placemark_data['styleUrl'] = url_elem.text
                        break
        except Exception:
            pass

    # Extract inline Style color from Placemark-level Style blocks.
    # Prefer filled polygon colors over boundary-only line colors.
    try:
        inline_color = _extract_inline_placemark_color(placemark, ns)
        if inline_color:
            placemark_data['inlineStyleColor'] = inline_color
    except Exception:
        pass
        
    # Extract ExtendedData for feature attributes (used for organization/grouping, not color mapping)
    extended_data = extract_extended_data(placemark, ns)
    if extended_data:
        placemark_data['extendedData'] = extended_data
    
    # Store folder path
    if parent_path:
        placemark_data['folder_path'] = parent_path
    
    # Extract geometry
    geometry = extract_geometry(placemark, ns)
    if geometry:
        placemark_data['geometry'] = geometry
        return placemark_data
    
    return None


def get_element_name(element, ns):
    """Get the name of an element"""
    name_elem = _first_not_none(
        element.find('kml:name', ns), element.find('name'), element.find('{*}name')
    )
    return name_elem.text if name_elem is not None else 'Unnamed'


def extract_geometry(placemark, ns):
    """Read every KML geometry, preserving polygon holes and MultiGeometry.

    Namespace-independent child traversal supports both OGC and older Google
    Earth documents. Reading descendants with ``find`` loses sibling polygons
    and can let a point or outline overwrite the polygon it accompanies.
    """
    def local_name(element):
        return element.tag.rsplit('}', 1)[-1]

    def positions(element):
        coords = next((child for child in element.iter()
                       if local_name(child) == 'coordinates'), None)
        if coords is None or not coords.text:
            return []
        out = []
        for token in coords.text.split():
            parts = token.split(',')
            if len(parts) < 2:
                raise ValueError('Invalid KML coordinate position')
            out.append([float(parts[0]), float(parts[1])])
        return out

    def read(element):
        kind = local_name(element)
        if kind == 'Polygon':
            outer = next((c for c in element if local_name(c) == 'outerBoundaryIs'), None)
            # Retain compatibility with simple Polygon/coordinates documents.
            exterior = positions(outer if outer is not None else element)
            if not exterior:
                return None
            holes = [positions(c) for c in element if local_name(c) == 'innerBoundaryIs']
            return {'type': 'Polygon', 'coordinates': [exterior] + [h for h in holes if h]}
        if kind in ('LineString', 'LinearRing'):
            coords = positions(element)
            return {'type': 'LineString', 'coordinates': coords} if coords else None
        if kind == 'Point':
            coords = positions(element)
            return {'type': 'Point', 'coordinates': coords[0]} if coords else None
        if kind in ('Placemark', 'MultiGeometry'):
            geometries = [g for child in element if (g := read(child)) is not None]
            if not geometries:
                return None
            if len(geometries) == 1:
                return geometries[0]
            # Homogeneous groups have a native GeoJSON Multi* representation.
            # Flatten nested homogeneous groups without discarding any member.
            for single, multi in (('Polygon', 'MultiPolygon'), ('LineString', 'MultiLineString'), ('Point', 'MultiPoint')):
                if all(g['type'] in (single, multi) for g in geometries):
                    coordinates = []
                    for g in geometries:
                        coordinates.extend([g['coordinates']] if g['type'] == single else g['coordinates'])
                    return {'type': multi, 'coordinates': coordinates}
            return {'type': 'GeometryCollection', 'geometries': geometries}
        return None

    return read(placemark)


def extract_kml_styles(root, ns):
    """
    Extract all styles and style maps from KML content.
    Handles styles with IDs, 'unnamed' IDs, or no IDs.
    """
    styles = {}
    
    # Extract Style elements
    style_elements = root.findall('.//kml:Style', ns) or root.findall('.//Style') or root.findall('.//{*}Style')
    
    for style in style_elements:
        style_id = style.get('id') or 'unnamed'  # Default to 'unnamed' if no ID
        
        # Extract color from PolyStyle (preferred over LineStyle for fill colors)
        polystyle = _first_not_none(
            style.find('.//kml:PolyStyle', ns), style.find('.//PolyStyle'), style.find('.//{*}PolyStyle')
        )
        if polystyle is not None:
            color_elem = _first_not_none(
                polystyle.find('kml:color', ns), polystyle.find('color'), polystyle.find('{*}color')
            )
            if color_elem is not None and color_elem.text:
                hex_color = convert_kml_color_to_hex(color_elem.text)
                if hex_color:
                    styles[f"#{style_id}"] = hex_color
        
        # Extract color from LineStyle (only if PolyStyle didn't provide a color)
        if f"#{style_id}" not in styles:
            linestyle = _first_not_none(
                style.find('.//kml:LineStyle', ns), style.find('.//LineStyle'), style.find('.//{*}LineStyle')
            )
            if linestyle is not None:
                color_elem = _first_not_none(
                    linestyle.find('kml:color', ns), linestyle.find('color'), linestyle.find('{*}color')
                )
                if color_elem is not None and color_elem.text:
                    hex_color = convert_kml_color_to_hex(color_elem.text)
                    if hex_color:
                        styles[f"#{style_id}"] = hex_color
    
    # Extract StyleMap elements and resolve their references
    stylemap_elements = root.findall('.//kml:StyleMap', ns) or root.findall('.//StyleMap') or root.findall('.//{*}StyleMap')
    
    for stylemap in stylemap_elements:
        stylemap_id = stylemap.get('id') or 'unnamed'  # Default to 'unnamed' if no ID
        
        # Look for normal state (usually the one we want)
        pairs = stylemap.findall('.//kml:Pair', ns) or stylemap.findall('.//Pair') or stylemap.findall('.//{*}Pair')
        for pair in pairs:
            key_elem = _first_not_none(
                pair.find('kml:key', ns), pair.find('key'), pair.find('{*}key')
            )
            style_url_elem = _first_not_none(
                pair.find('kml:styleUrl', ns), pair.find('styleUrl'), pair.find('{*}styleUrl')
            )
            
            if key_elem is not None and style_url_elem is not None:
                key = key_elem.text
                style_url = style_url_elem.text
                
                # If this is the normal state and we have the referenced style
                if key == 'normal' and style_url in styles:
                    styles[f"#{stylemap_id}"] = styles[style_url]
    
    return styles


def extract_extended_data(placemark, ns):
    """
    Extract ExtendedData from a placemark
    """
    extended_data = {}
    
    ext_data_elem = _first_not_none(
        placemark.find('kml:ExtendedData', ns), placemark.find('ExtendedData'), placemark.find('{*}ExtendedData')
    )
    if ext_data_elem is not None:
        data_elements = ext_data_elem.findall('.//kml:Data', ns) or ext_data_elem.findall('.//Data') or ext_data_elem.findall('.//{*}Data')
        
        for data_elem in data_elements:
            name = data_elem.get('name')
            value_elem = _first_not_none(
                data_elem.find('kml:value', ns), data_elem.find('value'), data_elem.find('{*}value')
            )
            if name and value_elem is not None:
                extended_data[name] = value_elem.text
    
    return extended_data


def convert_kml_color_to_hex(kml_color):
    """
    Convert KML color format (ABGR) to hex color
    KML uses ABGR format: AABBGGRR
    """
    if not kml_color or len(kml_color) != 8:
        return None
    
    try:
        # Parse ABGR format
        blue = int(kml_color[2:4], 16)
        green = int(kml_color[4:6], 16)
        red = int(kml_color[6:8], 16)
        
        # Convert to RGB hex
        rgb_hex = f"#{red:02x}{green:02x}{blue:02x}"
        return rgb_hex
    except Exception:
        return None


def extract_kmz_content(kmz_path):
    """
    Extract doc.kml from a KMZ file and return its content.

    Enforces the same zip-bomb guards as the .zip upload path
    (_safe_extract_zip): entry-count, uncompressed-size, and compression-ratio
    limits, plus a bounded read that refuses to decompress past the cap even if
    the archive's header under-reports the real size. Returns None on any
    failure (the caller maps that to a user-facing "could not extract" error).
    """
    try:
        with zipfile.ZipFile(kmz_path, 'r') as z:
            infos = z.infolist()
            if len(infos) > MAX_KMZ_ENTRIES:
                raise ValueError(
                    f"KMZ archive has too many entries (max {MAX_KMZ_ENTRIES})."
                )

            # Look for doc.kml (or any .kml) in the archive.
            kml_members = [i for i in infos if i.filename.lower().endswith('.kml')]
            if not kml_members:
                raise ValueError("No KML file found in KMZ archive")

            # ZIP member order is arbitrary; an auxiliary KML must not replace
            # the document the user actually uploaded. Prefer root doc.kml.
            info = min(kml_members, key=lambda i: (
                i.filename.lower().strip('/') != 'doc.kml',
                i.filename.replace('\\', '/').rsplit('/', 1)[-1].lower() != 'doc.kml',
                i.filename.lower(),
            ))

            # Zip-bomb guards on the member we are about to read fully into
            # memory. file_size / compress_size come from the zip header.
            if int(info.file_size or 0) > MAX_KMZ_MEMBER_UNCOMPRESSED_BYTES:
                raise ValueError("KML member in KMZ is too large to extract.")
            compressed_size = int(info.compress_size or 0)
            if compressed_size > 0 and (info.file_size / compressed_size) > MAX_KMZ_COMPRESSION_RATIO:
                raise ValueError("KMZ member appears highly compressed and unsafe.")

            # Bounded read: cap the decompressed bytes regardless of the header.
            with z.open(info) as f:
                data = f.read(MAX_KMZ_MEMBER_UNCOMPRESSED_BYTES + 1)
            if len(data) > MAX_KMZ_MEMBER_UNCOMPRESSED_BYTES:
                raise ValueError("KML member in KMZ exceeded the extraction cap.")
            return data.decode('utf-8')

    except Exception as e:
        logger.error(f"Error extracting KMZ content: {e}")
        return None


def kml_to_geojson(placemarks, kml_styles=None, folder_structure=None):
    """
    Convert parsed placemarks to GeoJSON format with styling information and improved naming
    """
    features = []
    
    for placemark in placemarks:
        if 'geometry' in placemark:
            properties = {
                'name': placemark['name'],
                'description': placemark['description']
            }
            
            # Add style URL if present
            if 'styleUrl' in placemark:
                properties['styleUrl'] = placemark['styleUrl']
            # Add inline Placemark-level style color if present
            if 'inlineStyleColor' in placemark:
                properties['inlineStyleColor'] = placemark['inlineStyleColor']
            
            # Add extended data if present
            if 'extendedData' in placemark:
                properties.update(placemark['extendedData'])
            
            # Add folder path if present
            if 'folder_path' in placemark:
                properties['folder_path'] = placemark['folder_path']
                
                # Create a more user-friendly layer name
                folder_name = placemark['folder_path'].split('/')[-1] if '/' in placemark['folder_path'] else placemark['folder_path']
                friendly_name = create_friendly_layer_name(folder_name, placemark['name'])
                properties['layer_name'] = friendly_name
            
            # Extract categorical risk level for separate layer control
            risk_level = extract_categorical_risk_level(properties)
            if risk_level:
                properties['categorical_risk'] = risk_level
            
            # Extract hazard type for separate layer control
            hazard_type = extract_hazard_type(properties)
            if hazard_type:
                properties['hazard_type'] = hazard_type
            
            # Extract significant hazard information
            is_significant, sig_hazard_type = extract_significant_hazard(properties)
            if is_significant:
                properties['is_significant'] = True
                properties['significant_hazard_type'] = sig_hazard_type
            
            # Extract hazard probability for separate layer control
            hazard_probability = extract_hazard_probability(properties)
            if hazard_probability:
                properties['hazard_probability'] = hazard_probability
            
            # Extract significant probability for separate layer control
            significant_probability = extract_significant_probability(properties)
            if significant_probability:
                properties['significant_probability'] = significant_probability
            
            # Determine color based on SPC color mapping and KML styling
            color = resolve_feature_color(properties, kml_styles)
            if color:
                properties['color'] = color

            feature = {
                'type': 'Feature',
                'geometry': placemark['geometry'],
                'properties': properties
            }
            features.append(feature)
    
    return {
        'type': 'FeatureCollection',
        'features': features,
        'folder_structure': folder_structure or {}
    }
