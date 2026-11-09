"""
GeoServer REST API Client
Provides low-level interface for interacting with GeoServer REST API.
"""
import requests
import logging
import json
import re
import tempfile
from pathlib import Path
from urllib.parse import quote
from typing import Optional
from .config import GeoServerConfig

logger = logging.getLogger(__name__)


class GeoServerClient:
    """Low-level client for GeoServer REST API operations"""
    
    def __init__(self, config: Optional[GeoServerConfig] = None):
        """
        Initialize GeoServer client
        
        Args:
            config: GeoServerConfig instance (creates default if None)
        """
        self.config = config or GeoServerConfig()
        
        if not self.config.is_configured():
            raise ValueError("GeoServer not properly configured. Check environment variables.")
        
        # Create session with authentication
        self.session = requests.Session()
        self.session.auth = (self.config.username, self.config.password)
        self.session.headers.update({
            'Content-Type': 'application/json',
            'Accept': 'application/json'
        })
        
        # Test connection
        self._test_connection()
        
        logger.info(f"Initialized GeoServer Client for {self.config.url}")
    
    def _test_connection(self):
        """Test connection to GeoServer"""
        try:
            response = self.session.get(
                f"{self.config.url}/rest/about/status",
                timeout=10
            )
            
            if response.status_code == 200:
                logger.info("Successfully connected to GeoServer")
            else:
                logger.warning(f"GeoServer connection test failed: {response.status_code}")
                
        except Exception as e:
            logger.error(f"Failed to connect to GeoServer: {e}")
            raise ConnectionError(f"Cannot connect to GeoServer: {e}")
    
    def create_workspace(self, workspace_name: Optional[str] = None) -> bool:
        """Create a workspace in GeoServer"""
        workspace_name = workspace_name or self.config.workspace
        
        try:
            # Check if workspace exists
            response = self.session.get(
                f"{self.config.url}/rest/workspaces/{workspace_name}",
                timeout=self.config.timeout
            )
            
            if response.status_code == 200:
                logger.info(f"Workspace '{workspace_name}' already exists")
                return True
            
            # Create workspace
            workspace_data = {
                "workspace": {
                    "name": workspace_name
                }
            }
            
            response = self.session.post(
                f"{self.config.url}/rest/workspaces",
                json=workspace_data,
                timeout=self.config.timeout
            )
            
            if response.status_code in [201, 200]:
                logger.info(f"Created workspace '{workspace_name}'")
                return True
            else:
                logger.error(f"Failed to create workspace: {response.status_code} - {response.text}")
                return False
                
        except Exception as e:
            logger.error(f"Error creating workspace: {e}")
            return False
    
    def upload_vector_layer(self,
                            geojson_path: str,
                            layer_name: str,
                            title: Optional[str] = None,
                            description: Optional[str] = None) -> bool:
        """Publish a GeoJSON source using GeoServer's raw GeoPackage upload.

        GeoPackage preserves long field names, long tweet text, and mixed
        geometries. Each layer has its own store so publishing one collection
        cannot replace another collection's backing file. The file endpoint
        creates/configures the store; a partial, connection-less GeoJSON store
        must not be pre-created.
        """
        try:
            if not re.fullmatch(r"[\w]+", layer_name or ""):
                raise ValueError("Invalid GeoServer layer name")
            with tempfile.TemporaryDirectory(prefix="tm_geoserver_") as tmp:
                package = Path(tmp) / f"{layer_name}.gpkg"
                _write_geopackage(geojson_path, package, layer_name)
                if not self.create_workspace():
                    return False

                workspace = quote(self.config.workspace, safe='')
                store = quote(f"{self.config.datastore}_{layer_name}", safe='')
                store_url = f"{self.config.url}/rest/workspaces/{workspace}/datastores/{store}"
                with package.open('rb') as source:
                    response = self.session.put(
                        f"{store_url}/file.gpkg",
                        data=source,
                        headers={'Content-Type': 'application/geopackage+sqlite3'},
                        params={'configure': 'all', 'update': 'overwrite'},
                        timeout=self.config.timeout,
                    )
                if response.status_code not in (200, 201):
                    logger.error("GeoServer GeoPackage upload failed: %s - %s", response.status_code, response.text)
                    return False

            # Title/abstract belong to the feature type, not LayerInfo. Treat
            # configuration errors as failures so callers cannot record a
            # successful publication for a missing or renamed resource.
            response = self.session.put(
                f"{store_url}/featuretypes/{quote(layer_name, safe='')}",
                params={'recalculate': 'nativebbox,latlonbbox'},
                json={'featureType': {
                    'title': title or layer_name,
                    'abstract': description or f"TweetMapper layer: {layer_name}",
                    'srs': 'EPSG:4326',
                    'enabled': True,
                }},
                timeout=self.config.timeout,
            )
            if response.status_code not in (200, 201):
                logger.error("GeoServer feature type configuration failed: %s - %s", response.status_code, response.text)
                return False
            logger.info("Published GeoServer layer %s:%s", self.config.workspace, layer_name)
            return True
        except Exception as exc:
            logger.error("Error uploading vector layer %s: %s", layer_name, exc)
            return False

    def get_layer_url(self, layer_name: str) -> str:
        """Get the WMS/WFS URL for a layer"""
        return f"{self.config.url}/{quote(self.config.workspace, safe='')}/wms?LAYERS={quote(self.config.workspace + ':' + layer_name, safe='')}"


def _write_geopackage(geojson_path: str, output_path: Path, layer_name: str) -> None:
    """Convert the source without DBF field/text truncation or dropped geometry."""
    import geopandas as gpd
    from shapely.geometry import shape
    from backend_api.utils.geojson_limits import validate_geojson_limits

    with open(geojson_path, encoding='utf-8') as source:
        geojson = json.load(source)
    validate_geojson_limits(geojson, context='GeoServer publication')
    if not isinstance(geojson, dict) or geojson.get('type') != 'FeatureCollection':
        raise ValueError('GeoServer source must be a GeoJSON FeatureCollection')
    features = geojson.get('features')
    if not isinstance(features, list) or not features:
        raise ValueError('No features to publish')
    clean = []
    geometries = []
    for feature in features:
        if not isinstance(feature, dict) or not feature.get('geometry'):
            raise ValueError('Every published feature must have a geometry')
        props = feature.get('properties') or {}
        geometries.append(shape(feature['geometry']))
        clean.append({
                key: value if value is None or isinstance(value, (str, int, float, bool))
                else json.dumps(value, ensure_ascii=False)
                for key, value in props.items()
        })
    property_names = {name for row in clean for name in row}
    if len({name.lower() for name in property_names}) != len(property_names):
        raise ValueError('GeoPackage attribute names must be unique ignoring case')
    geometry_column = 'tm_geometry'
    while geometry_column.lower() in {name.lower() for name in property_names}:
        geometry_column += '_'
    frame = gpd.GeoDataFrame(
        [dict(row, **{geometry_column: geom}) for row, geom in zip(clean, geometries)],
        geometry=geometry_column, crs='EPSG:4326',
    )
    if frame.geometry.is_empty.any():
        raise ValueError('Empty geometry cannot be published')
    # Avoid consuming user attributes called fid/geom as driver metadata.
    used_names = {str(name).lower() for name in frame.columns}
    def reserved_name(base):
        while base.lower() in used_names:
            base += '_'
        used_names.add(base.lower())
        return base
    frame.to_file(
        output_path, driver='GPKG', layer=layer_name, index=False,
        engine='pyogrio', geometry_type='Unknown',
        layer_options={'FID': reserved_name('tm_fid'), 'GEOMETRY_NAME': reserved_name('tm_geom')},
    )
