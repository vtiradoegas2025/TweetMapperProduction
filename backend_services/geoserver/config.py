"""
GeoServer Configuration Management
Loads and validates GeoServer settings from environment variables.
"""
import os
import logging

logger = logging.getLogger(__name__)


class GeoServerConfig:
    """Manages GeoServer configuration from environment variables"""
    
    def __init__(self):
        """Initialize configuration from environment variables"""
        self.url = os.getenv('GEOSERVER_URL', '').rstrip('/')
        self.username = os.getenv('GEOSERVER_USER', '')
        self.password = os.getenv('GEOSERVER_PASSWORD', '')
        self.workspace = os.getenv('GEOSERVER_WORKSPACE', 'tweetmapper')
        self.datastore = os.getenv('GEOSERVER_DATASTORE', 'tweetmapper_store')
        self.timeout = int(os.getenv('GEOSERVER_TIMEOUT', '300'))
        
        # Validate required settings
        if not self.url:
            logger.warning("GEOSERVER_URL not set - GeoServer integration disabled")
        if not self.username:
            logger.warning("GEOSERVER_USER not set - GeoServer integration disabled")
        if not self.password:
            logger.warning("GEOSERVER_PASSWORD not set - GeoServer integration disabled")
    
    def is_configured(self) -> bool:
        """Check if GeoServer is properly configured"""
        return bool(self.url and self.username and self.password)
    
