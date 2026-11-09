"""
Query Builder for twitterAPI.io searches
Composes a keyword query from hashtags, extra terms, and location keywords.
Uses AND logic to combine weather terms with location keywords.
"""
import logging
from typing import List, Optional

logger = logging.getLogger(__name__)


def build_query(
    hashtags: List[str], 
    extra_terms: Optional[List[str]] = None,
    location_keywords: Optional[List[str]] = None
) -> str:
    """
    Build a query with proper AND/OR logic:
    - Weather terms (hashtags + extra_terms): OR'd together
    - Location keywords: OR'd together, then AND'd with weather terms
    
    Twitter search treats space-separated groups as implicit AND.
    Example: "(#tornado OR #hail) (Illinois OR Indiana)"
    
    Returns empty string if no valid tokens found.
    Caller should validate and handle empty queries appropriately.
    """
    # Build weather tokens (hashtags + extra terms)
    weather_tokens: List[str] = []

    for h in hashtags or []:
        if h and h.strip():
            h = h.strip()
            token = h if h.startswith("#") else f"#{h}"
            weather_tokens.append(token.strip())

    for t in extra_terms or []:
        t = (t or "").strip()
        if not t:
            continue
        # Wrap multi-word phrases in quotes
        if " " in t:
            weather_tokens.append(f"\"{t}\"")
        else:
            weather_tokens.append(t)

    # Build location tokens
    location_tokens: List[str] = []
    for loc in location_keywords or []:
        loc = (loc or "").strip()
        if not loc:
            continue
        # Wrap multi-word locations in quotes
        if " " in loc:
            location_tokens.append(f"\"{loc}\"")
        else:
            location_tokens.append(loc)

    # Build the final query
    if not weather_tokens and not location_tokens:
        logger.warning("build_query: No valid terms provided - query will be empty")
        return ""
    
    # Create weather group
    if len(weather_tokens) == 0:
        weather_group = ""
    elif len(weather_tokens) == 1:
        weather_group = weather_tokens[0]
    else:
        weather_group = f"({' OR '.join(weather_tokens)})"
    
    # Create location group
    if len(location_tokens) == 0:
        location_group = ""
    elif len(location_tokens) == 1:
        location_group = location_tokens[0]
    else:
        location_group = f"({' OR '.join(location_tokens)})"
    
    # Combine with implicit AND (space-separated)
    if weather_group and location_group:
        query = f"{weather_group} {location_group}"
        logger.info(f"build_query: Combined query with AND logic: {query}")
        return query
    elif weather_group:
        return weather_group
    else:
        return location_group


