"""
Geospatial File Handler Module
Handles reading and processing various geospatial file formats.
Supports: Shapefiles (ZIP and individual), KML/KMZ, GeoJSON/JSON.
"""
import os
import tempfile
import json
import zipfile
import shutil
import logging
import re
from typing import Dict, List
import geopandas as gpd
import pandas as pd
from backend_api.utils.geojson_limits import validate_domain_geojson

logger = logging.getLogger(__name__)

# ZIP safety limits for uploaded archives.
MAX_ZIP_ENTRIES = 1000
MAX_ZIP_TOTAL_UNCOMPRESSED_BYTES = 200 * 1024 * 1024  # 200 MB
MAX_ZIP_COMPRESSION_RATIO = 100

# Import KML parsing functions from kml_parser
from backend_api.utils.kml_parser import parse_kml_content, extract_kmz_content, kml_to_geojson

_TIMESTAMP_TOKEN_RE = re.compile(r'_(\d{8})_(\d{4})(?=(_|\.))')

def _safe_extract_zip(filepath: str, extract_dir: str) -> tuple:
    """
    Safely extract ZIP archive contents with path traversal and zip-bomb checks.
    Returns (success, error_message).
    """
    try:
        with zipfile.ZipFile(filepath, 'r') as zip_ref:
            members = zip_ref.infolist()

            if len(members) > MAX_ZIP_ENTRIES:
                return False, f'Zip archive has too many files (max {MAX_ZIP_ENTRIES}).'

            total_uncompressed = 0
            base_extract = os.path.abspath(extract_dir)

            for info in members:
                name = info.filename

                # Skip empty names.
                if not name:
                    continue

                normalized = os.path.normpath(name)
                # Block absolute paths and directory traversal attempts.
                if os.path.isabs(normalized) or normalized.startswith('..') or '/../' in normalized.replace('\\', '/'):
                    return False, 'Zip archive contains unsafe paths.'

                # Basic zip-bomb checks.
                total_uncompressed += max(0, int(info.file_size or 0))
                if total_uncompressed > MAX_ZIP_TOTAL_UNCOMPRESSED_BYTES:
                    return False, 'Zip archive is too large after extraction.'

                compressed_size = int(info.compress_size or 0)
                if compressed_size > 0:
                    ratio = info.file_size / compressed_size
                    if ratio > MAX_ZIP_COMPRESSION_RATIO:
                        return False, 'Zip archive appears highly compressed and unsafe.'

                target_path = os.path.abspath(os.path.join(base_extract, normalized))
                if not (target_path == base_extract or target_path.startswith(base_extract + os.sep)):
                    return False, 'Zip archive contains files outside target directory.'

            for info in members:
                zip_ref.extract(info, extract_dir)

            return True, None
    except zipfile.BadZipFile:
        return False, 'Invalid or corrupt zip archive.'
    except Exception as e:
        logger.error(f"Error extracting zip archive safely: {e}")
        return False, f'Failed to extract zip archive: {e}'


def handle_shapefile_zip(filepath: str) -> tuple:
    """
    Extracts and processes all valid shapefiles in a zip archive.
    Returns a tuple of (GeoJSON FeatureCollection, error_message).
    If successful, error_message is None.
    """
    temp_dir = tempfile.mkdtemp()
    try:
        ok, extract_error = _safe_extract_zip(filepath, temp_dir)
        if not ok:
            return None, extract_error or 'Failed to extract zip archive.'

        shp_files = []
        for root, _, files in os.walk(temp_dir):
            for filename in files:
                if filename.lower().endswith('.shp'):
                    shp_files.append(os.path.join(root, filename))

        if not shp_files:
            return None, 'No .shp file found in zip archive.'
        all_gdfs = []
        parse_errors = []
        for shp_path in shp_files:
            directory = os.path.dirname(shp_path)
            shp_file = os.path.basename(shp_path)
            base = os.path.splitext(shp_file)[0]
            present_files = [f.lower() for f in os.listdir(directory)]
            shx_exists = f"{base.lower()}.shx" in present_files
            dbf_exists = f"{base.lower()}.dbf" in present_files
            if not (shx_exists and dbf_exists):
                logger.warning(f"[Shapefile] Skipping {shp_file}: missing .shx or .dbf")
                parse_errors.append(f'{shp_file}: missing .shx or .dbf')
                continue
            try:
                gdf = gpd.read_file(shp_path)
                if gdf.crs is None:
                    return None, f'Invalid shapefile {shp_file}: missing coordinate reference system (.prj).'
                if gdf.crs and gdf.crs.to_string() != 'EPSG:4326':
                    gdf = gdf.to_crs('EPSG:4326')
                if gdf is not None and not gdf.empty:
                    all_gdfs.append(gdf)
            except Exception as e:
                logger.error(f"[Shapefile] Error reading {shp_file}: {e}")
                parse_errors.append(f'{shp_file}: could not read shapefile')
                continue
        if parse_errors:
            return None, f'Invalid shapefile bundle; not all files could be parsed. First error: {parse_errors[0]}'
        if not all_gdfs:
            return None, 'No complete shapefiles could be read from zip archive.'
        gdf_all = gpd.GeoDataFrame(pd.concat(all_gdfs, ignore_index=True))
        geojson_data = json.loads(gdf_all.to_json())
        validate_domain_geojson(geojson_data, context='shapefile domain')
        return geojson_data, None
    finally:
        shutil.rmtree(temp_dir)


def _normalize_relpath(path: str) -> str:
    """Normalize archive member paths for deterministic comparisons."""
    return path.replace('\\', '/')


def _strip_timestamp_token(value: str) -> str:
    """Strip one SPC issuance timestamp token from a filename/path."""
    return _TIMESTAMP_TOKEN_RE.sub('', value, count=1)


def _extract_timestamp_value(filename: str) -> str:
    """Return YYYYMMDDHHMM from SPC filename token, or empty string."""
    match = _TIMESTAMP_TOKEN_RE.search(filename)
    if not match:
        return ''
    return f"{match.group(1)}{match.group(2)}"


def _variant_family_key(rel_path: str) -> str:
    """
    Group SPC layered and non-layered variants into a single family.
    Example:
      day1otlk_20260305_1300_torn.nolyr.kml -> day1otlk_torn.kml
      day1otlk_torn.lyr.kml -> day1otlk_torn.kml
    """
    normalized = _strip_timestamp_token(_normalize_relpath(rel_path).lower())
    normalized = normalized.replace('.nolyr.kml', '.kml')
    normalized = normalized.replace('.lyr.kml', '.kml')
    normalized = normalized.replace('.nolyr.kmz', '.kmz')
    normalized = normalized.replace('.lyr.kmz', '.kmz')
    return normalized


def _canonical_file_key(rel_path: str) -> str:
    """
    Normalize timestamped and alias SPC filenames to deduplicate equivalents.
    """
    return _strip_timestamp_token(_normalize_relpath(rel_path).lower())


def _select_spc_kml_members(kml_members: List[str]) -> List[str]:
    """
    Select the preferred SPC members from a KML/KMZ zip archive.

    Selection rules:
    1) Prefer .nolyr variants over .lyr siblings.
    2) Prefer timestamped filenames over alias filenames.
    """
    if not kml_members:
        return []

    normalized_members = sorted({_normalize_relpath(member) for member in kml_members})

    members_by_variant: Dict[str, List[str]] = {}
    for rel_path in normalized_members:
        members_by_variant.setdefault(_variant_family_key(rel_path), []).append(rel_path)

    variant_selected: List[str] = []
    for variant_key in sorted(members_by_variant):
        candidates = sorted(members_by_variant[variant_key])
        nolyr_candidates = [
            member for member in candidates
            if '.nolyr.' in os.path.basename(member).lower()
        ]
        variant_selected.extend(nolyr_candidates if nolyr_candidates else candidates)

    members_by_canonical: Dict[str, List[str]] = {}
    for rel_path in variant_selected:
        members_by_canonical.setdefault(_canonical_file_key(rel_path), []).append(rel_path)

    final_members: List[str] = []
    for canonical_key in sorted(members_by_canonical):
        candidates = members_by_canonical[canonical_key]

        def _candidate_rank(candidate: str) -> tuple:
            base = os.path.basename(candidate).lower()
            ts_value = _extract_timestamp_value(base)
            has_timestamp = 1 if ts_value else 0
            return has_timestamp, ts_value, base

        best_candidate = max(candidates, key=_candidate_rank)
        final_members.append(best_candidate)

    return sorted(final_members)


def handle_kml_zip(filepath: str) -> tuple:
    """
    Extract and process SPC-style zip archives containing KML/KMZ files.
    Returns a tuple of (GeoJSON FeatureCollection, error_message).
    """
    temp_dir = tempfile.mkdtemp()
    try:
        ok, extract_error = _safe_extract_zip(filepath, temp_dir)
        if not ok:
            return None, extract_error or 'Failed to extract zip archive.'

        kml_members: List[str] = []
        for root, _, files in os.walk(temp_dir):
            for filename in files:
                lower = filename.lower()
                if lower.endswith('.kml') or lower.endswith('.kmz'):
                    full_path = os.path.join(root, filename)
                    kml_members.append(os.path.relpath(full_path, temp_dir))

        if not kml_members:
            return None, 'No .kml or .kmz files found in zip archive.'

        selected_members = _select_spc_kml_members(kml_members)

        merged_features: List[dict] = []
        merged_folders: Dict[str, dict] = {}
        parse_errors: List[str] = []

        for rel_path in selected_members:
            full_path = os.path.join(temp_dir, rel_path)
            geojson_data, error = handle_kmz_kml(full_path)
            if error or not geojson_data:
                parse_errors.append(f"{rel_path}: {error or 'Unable to parse'}")
                continue

            features = geojson_data.get('features', [])
            for feature in features:
                if not isinstance(feature, dict):
                    continue
                properties = feature.get('properties')
                if not isinstance(properties, dict):
                    properties = {}
                    feature['properties'] = properties
                properties.setdefault('source_file', os.path.basename(rel_path))
                merged_features.append(feature)

            folder_structure = geojson_data.get('folder_structure')
            if isinstance(folder_structure, dict):
                for folder_key, folder_value in folder_structure.items():
                    merged_folders.setdefault(folder_key, folder_value)

        if not merged_features:
            if parse_errors:
                return None, f'Could not parse any KML/KMZ files from zip archive. First error: {parse_errors[0]}'
            return None, 'No valid placemarks found in KML/KMZ files in zip archive.'
        if parse_errors:
            return None, f'Invalid KML/KMZ bundle; not all selected files could be parsed. First error: {parse_errors[0]}'

        return {
            'type': 'FeatureCollection',
            'features': merged_features,
            'folder_structure': merged_folders,
        }, None
    finally:
        shutil.rmtree(temp_dir)


def handle_geospatial_zip(filepath: str) -> tuple:
    """
    Route zip archives to the correct parser:
    - Shapefile zip when .shp is present
    - KML/KMZ zip when only KML/KMZ members are present
    """
    try:
        with zipfile.ZipFile(filepath, 'r') as zip_ref:
            members = [info.filename.lower() for info in zip_ref.infolist() if info.filename]
    except zipfile.BadZipFile:
        return None, 'Invalid or corrupt zip archive.'
    except Exception as e:
        logger.error(f"Error inspecting zip archive: {e}")
        return None, f'Failed to inspect zip archive: {e}'

    has_shapefile = any(name.endswith('.shp') for name in members)
    has_kml_or_kmz = any(name.endswith('.kml') or name.endswith('.kmz') for name in members)

    if has_shapefile:
        return handle_shapefile_zip(filepath)
    if has_kml_or_kmz:
        return handle_kml_zip(filepath)
    return None, 'No supported geospatial files found in zip archive.'


def handle_kmz_kml(filepath: str) -> tuple:
    """
    Handles KMZ or KML file, parses placemarks, and returns GeoJSON with styling and folder structure.
    Returns a tuple of (GeoJSON FeatureCollection, error_message).
    If successful, error_message is None.
    """
    ext = filepath.rsplit('.', 1)[1].lower()
    if ext == 'kmz':
        kml_content = extract_kmz_content(filepath)
        if kml_content is None:
            return None, 'Could not extract KML from KMZ file.'
    else:
        with open(filepath, 'r', encoding='utf-8') as f:
            kml_content = f.read()
    placemarks, kml_styles, folder_structure = parse_kml_content(kml_content)
    if not placemarks:
        return None, 'No valid placemarks found in KML/KMZ file.'
    geojson_data = kml_to_geojson(placemarks, kml_styles, folder_structure)
    validate_domain_geojson(geojson_data, context='KML domain')
    return geojson_data, None


def handle_geojson(filepath: str) -> tuple:
    """
    Handles GeoJSON or JSON file, validates and returns as GeoJSON.
    Returns a tuple of (GeoJSON FeatureCollection, error_message).
    If successful, error_message is None.
    """
    with open(filepath, 'r', encoding='utf-8') as f:
        data = json.load(f)
    # Basic validation
    validate_domain_geojson(data, context='uploaded domain')
    return data, None
