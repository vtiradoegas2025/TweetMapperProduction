"""
SPC Color Mapping Module
Provides SPC (Storm Prediction Center) color schemes for categorical risks and hazard probabilities.
Used for styling features in domain editor when displaying SPC outlook data.
"""
from typing import Dict, Optional
import string


def get_spc_color_scheme() -> Dict[str, str]:
    """
    Returns the standard SPC color scheme mapping.
    Colors are based on SPC convective outlook and hazard probability conventions.
    """
    return {
        # Categorical risk levels
        'General Thunder': '#00ff00',  # Green
        'Marginal': '#00ffff',          # Cyan
        'Slight': '#ffff00',            # Yellow
        'Enhanced': '#ff9900',          # Orange
        'Moderate': '#ff0000',          # Red
        'High': '#cc00cc',              # Magenta
        
        # Hazard probabilities
        '2%': '#00ff00',                # Green
        '5%': '#00ffff',                 # Cyan
        '10%': '#ffff00',                # Yellow
        '15%': '#ff9900',                # Orange
        '30%': '#ff0000',                # Red
        '45%': '#cc00cc',                # Magenta
        '60%': '#9900cc',                # Purple
        
        # Significant probabilities
        'Significant Severe': '#ff0000', # Red
    }


def _normalize_hex_color(value: Optional[str]) -> Optional[str]:
    """
    Normalize a hex color value to #rrggbb when possible.
    """
    if not isinstance(value, str):
        return None

    raw = value.strip()
    if not raw:
        return None

    hex_value = raw[1:] if raw.startswith('#') else raw
    if len(hex_value) != 6:
        return None
    if any(ch not in string.hexdigits for ch in hex_value):
        return None
    return f"#{hex_value.lower()}"


def resolve_feature_color(properties: Dict, kml_styles: Optional[Dict] = None) -> str:
    """
    Determine feature color from properties and KML styles with SPC color priority.
    
    Priority order:
    1. Inline style color from placemark
    2. SPC-provided fill color from feature properties
    3. SPC-provided stroke color from feature properties
    4. SPC color based on categorical risk or hazard probability
    5. Style URL color from KML styles
    6. Default gray color
    
    Args:
        properties: Feature properties dict (may contain categorical_risk, hazard_type, etc.)
        kml_styles: Optional dict of KML style URLs to colors
        
    Returns:
        Hex color string (e.g., '#ff0000')
    """
    colors = get_spc_color_scheme()
    
    # First priority: inline style color from placemark
    inline_color = _normalize_hex_color(properties.get('inlineStyleColor'))
    if inline_color:
        return inline_color

    # Second priority: direct fill color from SPC ExtendedData
    fill_color = _normalize_hex_color(properties.get('fill'))
    if fill_color:
        return fill_color

    # Third priority: stroke color from SPC ExtendedData
    stroke_color = _normalize_hex_color(properties.get('stroke'))
    if stroke_color:
        return stroke_color
    
    # Fourth priority: SPC color based on categorical risk
    categorical_risk = properties.get('categorical_risk')
    if categorical_risk and categorical_risk in colors:
        return colors[categorical_risk]
    
    # Fifth priority: SPC color based on hazard probability
    hazard_probability = properties.get('hazard_probability')
    if hazard_probability and hazard_probability in colors:
        return colors[hazard_probability]
    
    significant_probability = properties.get('significant_probability')
    if significant_probability and significant_probability in colors:
        return colors[significant_probability]
    
    # Sixth priority: style URL color from KML styles
    if 'styleUrl' in properties and properties['styleUrl']:
        style_url = properties['styleUrl']
        if kml_styles and style_url in kml_styles:
            style_color = _normalize_hex_color(kml_styles[style_url])
            if style_color:
                return style_color
    
    # Default color if no style found
    return '#888888'
