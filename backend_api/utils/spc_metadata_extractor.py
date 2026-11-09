"""
SPC Metadata Extractor Module
Extracts SPC (Storm Prediction Center) metadata from KML/KMZ feature properties.
Used for organizing and categorizing SPC outlook data in the domain editor.
"""
from typing import Optional, Tuple


def extract_categorical_risk_level(properties: dict) -> Optional[str]:
    """
    Extract the categorical risk level from feature properties.
    Returns the risk level name or None if not a categorical risk.
    
    Risk levels: General Thunder, Marginal, Slight, Enhanced, Moderate, High
    """
    # Check extended data for risk information
    for key, value in properties.items():
        if isinstance(value, str):
            value_lower = value.lower()
            
            # Look for categorical risk terms
            if 'general thunder' in value_lower:
                return 'General Thunder'
            elif 'marginal' in value_lower:
                return 'Marginal'
            elif 'slight' in value_lower:
                return 'Slight'
            elif 'enhanced' in value_lower:
                return 'Enhanced'
            elif 'moderate' in value_lower:
                return 'Moderate'
            elif 'high' in value_lower:
                return 'High'
    
    # Check description for risk information
    if 'description' in properties:
        desc = properties['description']
        if isinstance(desc, str):
            desc_lower = desc.lower()
            
            if 'general thunder' in desc_lower:
                return 'General Thunder'
            elif 'marginal' in desc_lower:
                return 'Marginal'
            elif 'slight' in desc_lower:
                return 'Slight'
            elif 'enhanced' in desc_lower:
                return 'Enhanced'
            elif 'moderate' in desc_lower:
                return 'Moderate'
            elif 'high' in desc_lower:
                return 'High'
    
    # Check name for risk information
    if 'name' in properties:
        name = properties['name']
        if isinstance(name, str):
            name_lower = name.lower()
            
            if 'general thunder' in name_lower:
                return 'General Thunder'
            elif 'marginal' in name_lower:
                return 'Marginal'
            elif 'slight' in name_lower:
                return 'Slight'
            elif 'enhanced' in name_lower:
                return 'Enhanced'
            elif 'moderate' in name_lower:
                return 'Moderate'
            elif 'high' in name_lower:
                return 'High'
    return None


def extract_hazard_type(properties: dict) -> Optional[str]:
    """
    Extract the hazard type from feature properties.
    Returns the hazard type name or None if not a hazard type.
    
    Hazard types: Tornado, Hail, Wind, Flood, Lightning
    """
    # Check extended data for hazard information
    for key, value in properties.items():
        if isinstance(value, str):
            value_lower = value.lower()
            
            # Look for hazard type terms
            if 'tornado' in value_lower or 'torn' in value_lower:
                return 'Tornado'
            elif 'hail' in value_lower:
                return 'Hail'
            elif 'wind' in value_lower:
                return 'Wind'
            elif 'flood' in value_lower:
                return 'Flood'
            elif 'lightning' in value_lower:
                return 'Lightning'
    
    # Check description for hazard information
    if 'description' in properties:
        desc = properties['description']
        if isinstance(desc, str):
            desc_lower = desc.lower()
            
            if 'tornado' in desc_lower or 'torn' in desc_lower:
                return 'Tornado'
            elif 'hail' in desc_lower:
                return 'Hail'
            elif 'wind' in desc_lower:
                return 'Wind'
            elif 'flood' in desc_lower:
                return 'Flood'
            elif 'lightning' in desc_lower:
                return 'Lightning'
    
    # Check name for hazard information
    if 'name' in properties:
        name = properties['name']
        if isinstance(name, str):
            name_lower = name.lower()
            
            if 'tornado' in name_lower or 'torn' in name_lower:
                return 'Tornado'
            elif 'hail' in name_lower:
                return 'Hail'
            elif 'wind' in name_lower:
                return 'Wind'
            elif 'flood' in name_lower:
                return 'Flood'
            elif 'lightning' in name_lower:
                return 'Lightning'
    return None


def extract_hazard_probability(properties: dict) -> Optional[str]:
    """
    Extract the probability percentage from hazard feature properties.
    Returns the probability percentage or None if not found.
    
    Probabilities: 2%, 5%, 10%, 15%, 30%, 45%, 60%
    """
    # Check extended data for probability information
    for key, value in properties.items():
        if isinstance(value, str):
            value_lower = value.lower()
            
            # Look for probability terms (check longer patterns first to avoid partial matches)
            if '60%' in value_lower or '60 %' in value_lower:
                return '60%'
            elif '45%' in value_lower or '45 %' in value_lower:
                return '45%'
            elif '30%' in value_lower or '30 %' in value_lower:
                return '30%'
            elif '15%' in value_lower or '15 %' in value_lower:
                return '15%'
            elif '10%' in value_lower or '10 %' in value_lower:
                return '10%'
            elif '5%' in value_lower or '5 %' in value_lower:
                return '5%'
            elif '2%' in value_lower or '2 %' in value_lower:
                return '2%'
    
    # Check description for probability information
    if 'description' in properties:
        desc = properties['description']
        if isinstance(desc, str):
            desc_lower = desc.lower()
            
            if '60%' in desc_lower or '60 %' in desc_lower:
                return '60%'
            elif '45%' in desc_lower or '45 %' in desc_lower:
                return '45%'
            elif '30%' in desc_lower or '30 %' in desc_lower:
                return '30%'
            elif '15%' in desc_lower or '15 %' in desc_lower:
                return '15%'
            elif '10%' in desc_lower or '10 %' in desc_lower:
                return '10%'
            elif '5%' in desc_lower or '5 %' in desc_lower:
                return '5%'
            elif '2%' in desc_lower or '2 %' in desc_lower:
                return '2%'
    
    # Check name for probability information
    if 'name' in properties:
        name = properties['name']
        if isinstance(name, str):
            name_lower = name.lower()
            
            if '60%' in name_lower or '60 %' in name_lower:
                return '60%'
            elif '45%' in name_lower or '45 %' in name_lower:
                return '45%'
            elif '30%' in name_lower or '30 %' in name_lower:
                return '30%'
            elif '15%' in name_lower or '15 %' in name_lower:
                return '15%'
            elif '10%' in name_lower or '10 %' in name_lower:
                return '10%'
            elif '5%' in name_lower or '5 %' in name_lower:
                return '5%'
            elif '2%' in name_lower or '2 %' in name_lower:
                return '2%'
    return None


def extract_significant_hazard(properties: dict) -> Tuple[bool, Optional[str]]:
    """
    Extract if this is a significant hazard and what type.
    Returns tuple of (is_significant, hazard_type) or (False, None).
    """
    # Check for significant indicators
    significant_indicators = ['significant', 'sig', 'sig severe', 'sig tor', 'sig hail', 'sig wind']
    
    for key, value in properties.items():
        if isinstance(value, str):
            value_lower = value.lower()
            
            for indicator in significant_indicators:
                if indicator in value_lower:
                    
                    # Determine hazard type from the significant indicator
                    if 'sig tor' in value_lower or ('sig' in value_lower and 'tornado' in value_lower):
                        return (True, 'Tornado')
                    elif 'sig hail' in value_lower or ('sig' in value_lower and 'hail' in value_lower):
                        return (True, 'Hail')
                    elif 'sig wind' in value_lower or ('sig' in value_lower and 'wind' in value_lower):
                        return (True, 'Wind')
                    elif 'sig severe' in value_lower:
                        # For general significant severe, determine type from other properties
                        hazard_type = extract_hazard_type(properties)
                        return (True, hazard_type)
    
    # Check description and name
    for field in ['description', 'name']:
        if field in properties:
            field_value = properties[field]
            if isinstance(field_value, str):
                field_lower = field_value.lower()
                
                for indicator in significant_indicators:
                    if indicator in field_lower:
                        
                        if 'sig tor' in field_lower or ('sig' in field_lower and 'tornado' in field_lower):
                            return (True, 'Tornado')
                        elif 'sig hail' in field_lower or ('sig' in field_lower and 'hail' in field_lower):
                            return (True, 'Hail')
                        elif 'sig wind' in field_lower or ('sig' in field_lower and 'wind' in field_lower):
                            return (True, 'Wind')
                        elif 'sig severe' in field_lower:
                            hazard_type = extract_hazard_type(properties)
                            return (True, hazard_type)
    return (False, None)


def extract_significant_probability(properties: dict) -> Optional[str]:
    """
    Extract if this is a significant probability level (like "Significant Severe").
    Returns the significant probability name or None.
    """
    # Check for significant severe indicators
    significant_indicators = ['significant severe', 'sig severe']
    
    for key, value in properties.items():
        if isinstance(value, str):
            value_lower = value.lower()
            
            for indicator in significant_indicators:
                if indicator in value_lower:
                    return 'Significant Severe'
    
    # Check description and name
    for field in ['description', 'name']:
        if field in properties:
            field_value = properties[field]
            if isinstance(field_value, str):
                field_lower = field_value.lower()
                
                for indicator in significant_indicators:
                    if indicator in field_lower:
                        return 'Significant Severe'
    return None


def create_friendly_layer_name(folder_name: str, placemark_name: str) -> str:
    """
    Create a user-friendly layer name from folder and placemark names.
    Handles SPC-specific folder naming conventions (e.g., "day_1otlk_20250314_2000_cat").
    """
    # Extract date and type from folder name (e.g., "day_1otlk_20250314_2000_cat")
    if folder_name.startswith('day_1otlk_'):
        # Extract date
        date_match = folder_name.split('_')[2] if len(folder_name.split('_')) > 2 else ''
        if date_match:
            try:
                # Convert YYYYMMDD to readable format
                year = date_match[:4]
                month = date_match[4:6]
                day = date_match[6:8]
                date_str = f"{month}/{day}/{year}"
            except Exception:
                date_str = date_match
        
        # Extract type
        type_part = folder_name.split('_')[-1] if '_' in folder_name else ''
        type_mapping = {
            'cat': 'Convective Outlook',
            'torn': 'Tornado Probability',
            'sigtorn': 'Significant Tornado',
            'wind': 'Wind Probability',
            'sigwind': 'Significant Wind',
            'hail': 'Hail Probability',
            'sighail': 'Significant Hail'
        }
        type_name = type_mapping.get(type_part, type_part.title())
        
        # Create friendly name
        if placemark_name and placemark_name != 'Unnamed Placemark':
            return f"{date_str} - {type_name} - {placemark_name}"
        else:
            return f"{date_str} - {type_name}"
    
    # Fallback for other folder names
    if placemark_name and placemark_name != 'Unnamed Placemark':
        return f"{folder_name} - {placemark_name}"
    else:
        return folder_name

