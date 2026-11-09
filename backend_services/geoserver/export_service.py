"""
GeoServer Export Service
High-level service for exporting deployment maps and tweets to GeoServer.
"""
import logging
import tempfile
import os
from typing import Dict, List, Optional, Any
from .geoserver_client import GeoServerClient
from .config import GeoServerConfig

logger = logging.getLogger(__name__)


class GeoServerExportService:
    """High-level service for exporting data to GeoServer"""
    
    def __init__(self, config: Optional[GeoServerConfig] = None):
        """
        Initialize export service
        
        Args:
            config: GeoServerConfig instance (creates default if None)
        """
        self.config = config or GeoServerConfig()
        if not self.config.is_configured():
            logger.warning("GeoServer not configured - export service will not function")
            self.client = None
        else:
            self.client = GeoServerClient(self.config)
    
    def export_deployment_map(self, 
                             geojson_data: Dict[str, Any],
                             layer_name: str,
                             title: Optional[str] = None,
                             description: Optional[str] = None) -> Dict[str, Any]:
        """
        Export a deployment map layer to GeoServer
        
        Args:
            geojson_data: GeoJSON FeatureCollection dictionary
            layer_name: Name for the layer in GeoServer
            title: Optional layer title
            description: Optional layer description
            
        Returns:
            Dictionary with export status and layer URL
        """
        if not self.client:
            return {
                'success': False,
                'error': 'GeoServer not configured'
            }
        
        try:
            # Write GeoJSON to temporary file
            import json
            with tempfile.NamedTemporaryFile(mode='w', suffix='.geojson', delete=False) as f:
                json.dump(geojson_data, f)
                temp_path = f.name
            
            try:
                # Upload to GeoServer
                success = self.client.upload_vector_layer(
                    temp_path,
                    layer_name,
                    title=title or f"TweetMapper Deployment Map: {layer_name}",
                    description=description or f"Deployment map layer exported from TweetMapper"
                )
                
                if success:
                    layer_url = self.client.get_layer_url(layer_name)
                    return {
                        'success': True,
                        'layer_name': layer_name,
                        'layer_url': layer_url,
                        'wms_url': layer_url
                    }
                else:
                    return {
                        'success': False,
                        'error': 'Failed to upload layer to GeoServer'
                    }
            finally:
                # Clean up temp file
                try:
                    os.unlink(temp_path)
                except Exception:
                    pass
                    
        except Exception as e:
            logger.error(f"Error exporting deployment map: {e}")
            return {
                'success': False,
                'error': str(e)
            }
    
    def export_tweets(self,
                     tweets: List[Dict[str, Any]],
                     layer_name: str,
                     title: Optional[str] = None,
                     description: Optional[str] = None) -> Dict[str, Any]:
        """
        Export tweets to GeoServer as a vector layer
        
        Args:
            tweets: List of tweet dictionaries with geo information
            layer_name: Name for the layer in GeoServer
            title: Optional layer title
            description: Optional layer description
            
        Returns:
            Dictionary with export status and layer URL
        """
        if not self.client:
            return {
                'success': False,
                'error': 'GeoServer not configured'
            }
        
        try:
            # Convert tweets to GeoJSON FeatureCollection with flat
            # properties that map to clean GeoServer attribute columns.
            features = []
            for tweet in tweets:
                geo = tweet.get('geo') or {}
                coords_data = geo.get('coordinates') or {}
                lonlat = coords_data.get('coordinates') if isinstance(coords_data, dict) else None

                if not (isinstance(lonlat, list) and len(lonlat) == 2):
                    continue

                author = tweet.get('author') or {}
                metrics = tweet.get('public_metrics') or {}
                media = tweet.get('media') or []
                media_types = [m.get('type', '') for m in media if isinstance(m, dict)]

                features.append({
                    'type': 'Feature',
                    'geometry': {
                        'type': 'Point',
                        'coordinates': lonlat,
                    },
                    'properties': {
                        'id': tweet.get('id', ''),
                        'text': tweet.get('text', ''),
                        'username': author.get('username', ''),
                        'author_name': author.get('name', ''),
                        'verified': bool(author.get('verified', False)),
                        'created_at': tweet.get('created_at', ''),
                        'location_class': tweet.get('location_class', 'unknown'),
                        'coordinate_source': geo.get('coordinate_source', ''),
                        'likes': int(metrics.get('like_count', 0)),
                        'retweets': int(metrics.get('retweet_count', 0)),
                        'replies': int(metrics.get('reply_count', 0)),
                        'quotes': int(metrics.get('quote_count', 0)),
                        'media_count': len(media),
                        'media_types': ','.join(sorted(set(media_types))) if media_types else '',
                        'has_photo': 'photo' in media_types,
                        'has_video': 'video' in media_types,
                        'media_url': media[0].get('url', '') if media else '',
                    },
                })

            if not features:
                return {
                    'success': False,
                    'error': 'No tweets with valid coordinates to export'
                }

            geojson_data = {
                'type': 'FeatureCollection',
                'features': features,
            }
            
            # Export using deployment map export method
            return self.export_deployment_map(
                geojson_data,
                layer_name,
                title=title or f"TweetMapper Tweets: {layer_name}",
                description=(
                    description
                    or f"Exported tweets from TweetMapper ({len(features)} tweets)"
                )
            )
            
        except Exception as e:
            logger.error(f"Error exporting tweets: {e}")
            return {
                'success': False,
                'error': str(e)
            }
