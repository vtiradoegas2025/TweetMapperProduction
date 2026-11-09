"""
Text-based geolocation extraction for tweet text.

Extracts geographic coordinates from tweet captions using:
1. Decimal coordinate pairs  (e.g. "35.22, -97.45")
2. DMS coordinate pairs      (e.g. "35°13'N 97°27'W")
3. City, State patterns       (e.g. "Norman, OK" or "Moore, Oklahoma")

Returns (lon, lat, source) or None.  source is one of:
  - "text_coords"  → decimal/DMS coordinates found in text  (exact)
  - "text_city"    → city+state pattern geocoded via lookup  (approximate)
"""
from __future__ import annotations

import re
from typing import Dict, Optional, Tuple

# ---------------------------------------------------------------------------
# 1. Decimal coordinate extraction
# ---------------------------------------------------------------------------

# Matches pairs like  "35.22, -97.45"  or  "35.22 / -97.45"
# Guards: require >=2 decimal digits to avoid matching "35 MPH" or "1.0 inch"
_DECIMAL_PAIR = re.compile(
    r'(?<![.\d])'                       # not preceded by digit/dot
    r'(-?\d{1,3}\.\d{2,6})'            # first number
    r'\s*[,/;\s]\s*'                    # separator
    r'(-?\d{1,3}\.\d{2,6})'            # second number
    r'(?![.\d])'                        # not followed by digit/dot
)

# Explicit lat/lon labels:  "Lat: 35.22 Lon: -97.45"
_LATLON_LABEL = re.compile(
    r'[Ll]at(?:itude)?[:\s]+(-?\d{1,3}\.\d{2,6})'
    r'\s*[,;/\s]+\s*'
    r'(?:lon(?:g(?:itude)?)?|lng)[:\s]+(-?\d{1,3}\.\d{2,6})',
    re.IGNORECASE,
)
_LONLAT_LABEL = re.compile(
    r'(?:lon(?:g(?:itude)?)?|lng)[:\s]+(-?\d{1,3}\.\d{2,6})'
    r'\s*[,;/\s]+\s*lat(?:itude)?[:\s]+(-?\d{1,3}\.\d{2,6})',
    re.IGNORECASE,
)


def _extract_decimal_coords(text: str) -> Optional[Tuple[float, float]]:
    """Return (lon, lat) from decimal coordinate text, or None."""
    # Try explicit labels first (unambiguous order)
    m = _LATLON_LABEL.search(text)
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            return (lon, lat)

    m = _LONLAT_LABEL.search(text)
    if m:
        lon, lat = float(m.group(1)), float(m.group(2))
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            return (lon, lat)

    # Generic pair — determine order heuristically
    m = _DECIMAL_PAIR.search(text)
    if m:
        a, b = float(m.group(1)), float(m.group(2))
        # US-centric: latitude 24-50, longitude -130 to -65
        if 24 <= a <= 50 and -130 <= b <= -65:
            return (b, a)   # (lon, lat)
        if 24 <= b <= 50 and -130 <= a <= -65:
            return (a, b)   # already (lon, lat)
        # General fallback: smaller magnitude is likely lat
        if -90 <= a <= 90 and -180 <= b <= 180 and abs(a) < abs(b):
            return (b, a)
        if -90 <= b <= 90 and -180 <= a <= 180 and abs(b) < abs(a):
            return (a, b)
    return None


# ---------------------------------------------------------------------------
# 2. DMS coordinate extraction
# ---------------------------------------------------------------------------

# Matches  35°13'12"N  or  35°13'N  or  35° 13' 12" N
_DMS_COMPONENT = (
    r"(\d{1,3})\s*[°]\s*"
    r"(\d{1,2})\s*[''']\s*"
    r"(?:(\d{1,2}(?:\.\d+)?)\s*[\"″\"]?\s*)?"
    r"([NSEWnsew])"
)
_DMS_PAIR = re.compile(
    _DMS_COMPONENT + r"\s*[,;/\s]+\s*" + _DMS_COMPONENT
)


def _dms_to_decimal(deg: str, mins: str, secs: Optional[str], direction: str) -> float:
    d = int(deg) + int(mins) / 60.0
    if secs:
        d += float(secs) / 3600.0
    if direction.upper() in ("S", "W"):
        d = -d
    return d


def _extract_dms_coords(text: str) -> Optional[Tuple[float, float]]:
    """Return (lon, lat) from DMS coordinate text, or None."""
    m = _DMS_PAIR.search(text)
    if not m:
        return None
    if any(int(m.group(i)) >= 60 for i in (2, 6)):
        return None
    if any(m.group(i) and float(m.group(i)) >= 60 for i in (3, 7)):
        return None
    val1 = _dms_to_decimal(m.group(1), m.group(2), m.group(3), m.group(4))
    val2 = _dms_to_decimal(m.group(5), m.group(6), m.group(7), m.group(8))
    dir1, dir2 = m.group(4).upper(), m.group(8).upper()

    if dir1 in ("N", "S") and dir2 in ("E", "W") and abs(val1) <= 90 and abs(val2) <= 180:
        return (val2, val1)  # (lon, lat)
    if dir1 in ("E", "W") and dir2 in ("N", "S") and abs(val2) <= 90 and abs(val1) <= 180:
        return (val1, val2)  # (lon, lat)
    return None


# ---------------------------------------------------------------------------
# 3. City, State lookup
# ---------------------------------------------------------------------------

# US state abbreviations + full names → standard 2-letter code
_STATE_ABBREVS: Dict[str, str] = {
    "AL": "AL", "ALABAMA": "AL", "AK": "AK", "ALASKA": "AK",
    "AZ": "AZ", "ARIZONA": "AZ", "AR": "AR", "ARKANSAS": "AR",
    "CA": "CA", "CALIFORNIA": "CA", "CO": "CO", "COLORADO": "CO",
    "CT": "CT", "CONNECTICUT": "CT", "DE": "DE", "DELAWARE": "DE",
    "FL": "FL", "FLORIDA": "FL", "GA": "GA", "GEORGIA": "GA",
    "HI": "HI", "HAWAII": "HI", "ID": "ID", "IDAHO": "ID",
    "IL": "IL", "ILLINOIS": "IL", "IN": "IN", "INDIANA": "IN",
    "IA": "IA", "IOWA": "IA", "KS": "KS", "KANSAS": "KS",
    "KY": "KY", "KENTUCKY": "KY", "LA": "LA", "LOUISIANA": "LA",
    "ME": "ME", "MAINE": "ME", "MD": "MD", "MARYLAND": "MD",
    "MA": "MA", "MASSACHUSETTS": "MA", "MI": "MI", "MICHIGAN": "MI",
    "MN": "MN", "MINNESOTA": "MN", "MS": "MS", "MISSISSIPPI": "MS",
    "MO": "MO", "MISSOURI": "MO", "MT": "MT", "MONTANA": "MT",
    "NE": "NE", "NEBRASKA": "NE", "NV": "NV", "NEVADA": "NV",
    "NH": "NH", "NEW HAMPSHIRE": "NH", "NJ": "NJ", "NEW JERSEY": "NJ",
    "NM": "NM", "NEW MEXICO": "NM", "NY": "NY", "NEW YORK": "NY",
    "NC": "NC", "NORTH CAROLINA": "NC", "ND": "ND", "NORTH DAKOTA": "ND",
    "OH": "OH", "OHIO": "OH", "OK": "OK", "OKLAHOMA": "OK",
    "OR": "OR", "OREGON": "OR", "PA": "PA", "PENNSYLVANIA": "PA",
    "RI": "RI", "RHODE ISLAND": "RI", "SC": "SC", "SOUTH CAROLINA": "SC",
    "SD": "SD", "SOUTH DAKOTA": "SD", "TN": "TN", "TENNESSEE": "TN",
    "TX": "TX", "TEXAS": "TX", "UT": "UT", "UTAH": "UT",
    "VT": "VT", "VERMONT": "VT", "VA": "VA", "VIRGINIA": "VA",
    "WA": "WA", "WASHINGTON": "WA", "WV": "WV", "WEST VIRGINIA": "WV",
    "WI": "WI", "WISCONSIN": "WI", "WY": "WY", "WYOMING": "WY",
    "DC": "DC", "DISTRICT OF COLUMBIA": "DC",
}

# Curated US cities focused on severe-weather-prone regions (Tornado Alley,
# Dixie Alley, Gulf Coast, Plains, Midwest).  ~300 cities covering the areas
# TweetMapper operates in most.  Format: (state, city_lower) → (lon, lat).
_US_CITIES: Dict[Tuple[str, str], Tuple[float, float]] = {
    # Oklahoma
    ("OK", "oklahoma city"): (-97.52, 35.47), ("OK", "tulsa"): (-95.99, 36.15),
    ("OK", "norman"): (-97.44, 35.22), ("OK", "moore"): (-97.49, 35.34),
    ("OK", "edmond"): (-97.48, 35.65), ("OK", "lawton"): (-98.39, 34.60),
    ("OK", "broken arrow"): (-95.79, 36.06), ("OK", "enid"): (-97.88, 36.40),
    ("OK", "stillwater"): (-97.06, 36.12), ("OK", "yukon"): (-97.76, 35.51),
    ("OK", "el reno"): (-97.95, 35.53), ("OK", "chickasha"): (-97.94, 35.05),
    ("OK", "shawnee"): (-96.93, 35.33), ("OK", "woodward"): (-99.39, 36.43),
    ("OK", "ponca city"): (-97.07, 36.71), ("OK", "ada"): (-96.68, 34.77),
    ("OK", "duncan"): (-97.96, 34.50), ("OK", "bartlesville"): (-95.98, 36.75),
    ("OK", "muskogee"): (-95.37, 35.75), ("OK", "ardmore"): (-97.13, 34.17),
    ("OK", "altus"): (-99.33, 34.64), ("OK", "weatherford"): (-98.71, 35.53),
    ("OK", "guthrie"): (-97.42, 35.88), ("OK", "bethany"): (-97.63, 35.52),
    ("OK", "mustang"): (-97.72, 35.38), ("OK", "midwest city"): (-97.40, 35.45),
    ("OK", "del city"): (-97.44, 35.44), ("OK", "blanchard"): (-97.66, 35.14),
    ("OK", "newcastle"): (-97.60, 35.25), ("OK", "bridge creek"): (-97.75, 35.24),
    ("OK", "piedmont"): (-97.75, 35.64), ("OK", "tuttle"): (-97.81, 35.29),
    ("OK", "binger"): (-98.35, 35.31), ("OK", "minco"): (-97.95, 35.31),
    ("OK", "union city"): (-97.94, 35.39), ("OK", "amber"): (-97.88, 35.16),
    ("OK", "cyril"): (-98.07, 34.90), ("OK", "anadarko"): (-98.24, 35.07),
    ("OK", "calumet"): (-98.10, 35.60), ("OK", "hinton"): (-98.36, 35.47),
    ("OK", "geary"): (-98.32, 35.63), ("OK", "watonga"): (-98.41, 35.85),
    ("OK", "clinton"): (-98.97, 35.52), ("OK", "elk city"): (-99.40, 35.41),
    ("OK", "sayre"): (-99.64, 35.29), ("OK", "mangum"): (-99.50, 34.87),
    ("OK", "hobart"): (-99.09, 35.03), ("OK", "carnegie"): (-98.60, 35.10),
    ("OK", "cordell"): (-98.99, 35.29), ("OK", "thomas"): (-98.75, 35.74),
    ("OK", "taloga"): (-98.96, 36.04), ("OK", "seiling"): (-98.93, 36.15),
    ("OK", "leedey"): (-99.34, 35.87), ("OK", "cheyenne"): (-99.67, 35.61),
    ("OK", "maysville"): (-97.41, 34.82), ("OK", "purcell"): (-97.36, 34.98),
    ("OK", "pauls valley"): (-97.22, 34.74), ("OK", "sulphur"): (-96.97, 34.51),
    ("OK", "davis"): (-97.13, 34.50), ("OK", "tishomingo"): (-96.68, 34.24),
    ("OK", "durant"): (-96.39, 33.99), ("OK", "atoka"): (-96.13, 34.39),
    ("OK", "mcalester"): (-95.77, 34.93), ("OK", "wilburton"): (-95.31, 34.92),
    ("OK", "poteau"): (-94.62, 35.05), ("OK", "sallisaw"): (-94.79, 35.46),
    ("OK", "tahlequah"): (-94.97, 35.92), ("OK", "pryor"): (-95.32, 36.31),
    ("OK", "claremore"): (-95.62, 36.31), ("OK", "wagoner"): (-95.37, 35.96),
    ("OK", "okmulgee"): (-95.96, 35.62), ("OK", "hennessey"): (-97.90, 36.11),
    ("OK", "kingfisher"): (-97.93, 35.86), ("OK", "perry"): (-97.29, 36.29),
    ("OK", "tonkawa"): (-97.31, 36.68), ("OK", "blackwell"): (-97.28, 36.80),
    ("OK", "medford"): (-97.73, 36.81), ("OK", "alva"): (-98.67, 36.80),
    ("OK", "fairview"): (-98.48, 36.27), ("OK", "canton"): (-98.59, 36.05),
    ("OK", "okeene"): (-98.32, 36.12), ("OK", "vici"): (-99.30, 36.15),
    ("OK", "gage"): (-99.76, 36.32), ("OK", "buffalo"): (-99.63, 36.84),
    ("OK", "boise city"): (-102.51, 36.73), ("OK", "guymon"): (-101.48, 36.69),
    ("OK", "beaver"): (-100.52, 36.82), ("OK", "frederick"): (-99.01, 34.39),
    ("OK", "snyder"): (-98.95, 34.66), ("OK", "cache"): (-98.63, 34.63),
    ("OK", "tecumseh"): (-96.94, 35.26), ("OK", "chandler"): (-96.88, 35.70),
    ("OK", "stroud"): (-96.66, 35.75), ("OK", "cushing"): (-96.77, 35.98),
    ("OK", "drumright"): (-96.60, 36.00), ("OK", "sapulpa"): (-96.11, 36.00),
    # Texas
    ("TX", "dallas"): (-96.80, 32.78), ("TX", "houston"): (-95.37, 29.76),
    ("TX", "san antonio"): (-98.49, 29.42), ("TX", "austin"): (-97.74, 30.27),
    ("TX", "fort worth"): (-97.33, 32.75), ("TX", "arlington"): (-97.11, 32.74),
    ("TX", "lubbock"): (-101.85, 33.58), ("TX", "amarillo"): (-101.83, 35.22),
    ("TX", "waco"): (-97.15, 31.55), ("TX", "abilene"): (-99.73, 32.45),
    ("TX", "wichita falls"): (-98.49, 33.91), ("TX", "denton"): (-97.13, 33.21),
    ("TX", "midland"): (-102.08, 31.99), ("TX", "odessa"): (-102.37, 31.85),
    ("TX", "killeen"): (-97.73, 31.12), ("TX", "plano"): (-96.70, 33.02),
    ("TX", "garland"): (-96.64, 32.91), ("TX", "irving"): (-96.95, 32.81),
    ("TX", "frisco"): (-96.82, 33.15), ("TX", "mckinney"): (-96.62, 33.20),
    ("TX", "corpus christi"): (-97.40, 27.80), ("TX", "el paso"): (-106.44, 31.76),
    ("TX", "college station"): (-96.33, 30.63), ("TX", "tyler"): (-95.30, 32.35),
    ("TX", "round rock"): (-97.68, 30.51), ("TX", "pflugerville"): (-97.62, 30.44),
    ("TX", "temple"): (-97.34, 31.10), ("TX", "borger"): (-101.40, 35.67),
    ("TX", "pampa"): (-100.96, 35.54), ("TX", "childress"): (-100.20, 34.43),
    ("TX", "vernon"): (-99.29, 34.15), ("TX", "hereford"): (-102.40, 34.82),
    ("TX", "plainview"): (-101.71, 34.18), ("TX", "san angelo"): (-100.44, 31.46),
    ("TX", "brownsville"): (-97.50, 25.93), ("TX", "mcallen"): (-98.23, 26.20),
    ("TX", "laredo"): (-99.51, 27.51), ("TX", "beaumont"): (-94.10, 30.09),
    ("TX", "duncanville"): (-96.91, 32.65), ("TX", "hackberry"): (-96.93, 33.15),
    ("TX", "granbury"): (-97.79, 32.44), ("TX", "jarrell"): (-97.60, 30.82),
    ("TX", "perryton"): (-100.80, 36.40), ("TX", "canadian"): (-100.38, 35.91),
    ("TX", "shamrock"): (-100.25, 35.22), ("TX", "wellington"): (-100.21, 34.86),
    ("TX", "clarendon"): (-100.89, 34.94), ("TX", "claude"): (-101.36, 35.11),
    ("TX", "tulia"): (-101.76, 34.54), ("TX", "canyon"): (-101.92, 34.98),
    ("TX", "dumas"): (-101.97, 35.86), ("TX", "dalhart"): (-102.52, 36.06),
    ("TX", "stratford"): (-102.07, 36.34), ("TX", "spearman"): (-101.19, 36.20),
    ("TX", "stinnett"): (-101.44, 35.83), ("TX", "panhandle"): (-101.38, 35.35),
    ("TX", "white deer"): (-101.18, 35.43), ("TX", "skellytown"): (-101.17, 35.57),
    ("TX", "lefors"): (-100.81, 35.44), ("TX", "mclean"): (-100.60, 35.23),
    ("TX", "snyder"): (-100.92, 32.72),
    ("TX", "sweetwater"): (-100.41, 32.47), ("TX", "colorado city"): (-100.86, 32.39),
    ("TX", "big spring"): (-101.48, 32.25), ("TX", "lamesa"): (-101.95, 32.74),
    ("TX", "seminole"): (-102.65, 32.72), ("TX", "monahans"): (-102.89, 31.59),
    ("TX", "pecos"): (-103.49, 31.42), ("TX", "alpine"): (-103.66, 30.36),
    ("TX", "marfa"): (-104.02, 30.31), ("TX", "van horn"): (-104.83, 31.04),
    ("TX", "decatur"): (-97.59, 33.23), ("TX", "bowie"): (-97.85, 33.56),
    ("TX", "jacksboro"): (-98.16, 33.22), ("TX", "graham"): (-98.59, 33.11),
    ("TX", "mineral wells"): (-98.11, 32.81), ("TX", "weatherford"): (-97.80, 32.76),
    ("TX", "stephenville"): (-98.22, 32.22), ("TX", "brownwood"): (-98.99, 31.71),
    ("TX", "seymour"): (-99.26, 33.59), ("TX", "olney"): (-98.75, 33.37),
    ("TX", "chico"): (-97.80, 33.30), ("TX", "bridgeport"): (-97.75, 33.21),
    ("TX", "nocona"): (-97.73, 33.79), ("TX", "henrietta"): (-98.19, 33.82),
    ("TX", "electra"): (-98.92, 34.03), ("TX", "quanah"): (-99.74, 34.30),
    # Census internal point: tigerweb_acs25_incplace_ca.html (Chowchilla).
    ("CA", "chowchilla"): (-120.2419783, 37.1161043),
    # Kansas
    ("KS", "wichita"): (-97.34, 37.69), ("KS", "topeka"): (-95.68, 39.05),
    ("KS", "overland park"): (-94.67, 38.98), ("KS", "kansas city"): (-94.63, 39.11),
    ("KS", "lawrence"): (-95.24, 38.97), ("KS", "manhattan"): (-96.57, 39.18),
    ("KS", "salina"): (-97.61, 38.84), ("KS", "hutchinson"): (-97.93, 38.06),
    ("KS", "dodge city"): (-100.02, 37.75), ("KS", "garden city"): (-100.87, 37.97),
    ("KS", "junction city"): (-96.83, 39.03), ("KS", "emporia"): (-96.18, 38.40),
    ("KS", "hays"): (-99.33, 38.88), ("KS", "liberal"): (-100.92, 37.04),
    ("KS", "great bend"): (-98.76, 38.36), ("KS", "mcpherson"): (-97.66, 38.37),
    ("KS", "newton"): (-97.35, 38.05), ("KS", "el dorado"): (-96.86, 37.82),
    ("KS", "pratt"): (-98.74, 37.64), ("KS", "andover"): (-97.14, 37.71),
    ("KS", "greensburg"): (-99.29, 37.60), ("KS", "republic"): (-97.83, 39.93),
    ("KS", "randolph"): (-96.76, 39.43), ("KS", "abilene"): (-97.21, 38.92),
    ("KS", "concordia"): (-97.66, 39.57), ("KS", "belleville"): (-97.63, 39.83),
    ("KS", "smith center"): (-98.79, 39.78), ("KS", "phillipsburg"): (-99.32, 39.76),
    ("KS", "norton"): (-99.89, 39.83), ("KS", "colby"): (-101.05, 39.39),
    ("KS", "goodland"): (-101.71, 39.35), ("KS", "oakley"): (-100.85, 39.13),
    ("KS", "wakeeney"): (-99.88, 39.03), ("KS", "larned"): (-99.10, 38.18),
    ("KS", "kinsley"): (-99.41, 37.92), ("KS", "meade"): (-100.34, 37.29),
    ("KS", "medicine lodge"): (-98.58, 37.28), ("KS", "anthony"): (-98.03, 37.15),
    ("KS", "wellington"): (-97.37, 37.27), ("KS", "winfield"): (-96.99, 37.24),
    ("KS", "arkansas city"): (-97.04, 37.07), ("KS", "independence"): (-95.71, 37.22),
    ("KS", "coffeyville"): (-95.62, 37.04), ("KS", "parsons"): (-95.26, 37.34),
    ("KS", "chanute"): (-95.46, 37.68), ("KS", "iola"): (-95.40, 37.92),
    ("KS", "burlington"): (-95.74, 38.19), ("KS", "ottawa"): (-95.27, 38.62),
    ("KS", "olathe"): (-94.82, 38.88), ("KS", "russell"): (-98.86, 38.89),
    ("KS", "minneapolis"): (-97.71, 39.12), ("KS", "clay center"): (-97.13, 39.38),
    ("KS", "marysville"): (-96.65, 39.84), ("KS", "seneca"): (-96.06, 39.83),
    ("KS", "hiawatha"): (-95.53, 39.85), ("KS", "atchison"): (-95.12, 39.56),
    ("KS", "lyons"): (-98.20, 38.35), ("KS", "sterling"): (-98.21, 38.21),
    ("KS", "stafford"): (-98.60, 37.96), ("KS", "st john"): (-98.76, 38.00),
    # Missouri
    ("MO", "kansas city"): (-94.58, 39.10), ("MO", "st louis"): (-90.20, 38.63),
    ("MO", "springfield"): (-93.29, 37.22), ("MO", "joplin"): (-94.51, 37.08),
    ("MO", "columbia"): (-92.33, 38.95), ("MO", "st joseph"): (-94.85, 39.77),
    ("MO", "sedalia"): (-93.23, 38.70), ("MO", "jefferson city"): (-92.17, 38.58),
    # Arkansas
    ("AR", "little rock"): (-92.29, 34.75), ("AR", "fort smith"): (-94.40, 35.39),
    ("AR", "fayetteville"): (-94.16, 36.06), ("AR", "jonesboro"): (-90.70, 35.84),
    ("AR", "pine bluff"): (-92.00, 34.23), ("AR", "rogers"): (-94.12, 36.33),
    # Nebraska
    ("NE", "omaha"): (-95.93, 41.26), ("NE", "lincoln"): (-96.68, 40.81),
    ("NE", "grand island"): (-98.34, 40.93), ("NE", "kearney"): (-99.08, 40.70),
    ("NE", "north platte"): (-100.77, 41.12), ("NE", "hastings"): (-98.39, 40.59),
    ("NE", "norfolk"): (-97.42, 42.03), ("NE", "scottsbluff"): (-103.66, 41.87),
    ("NE", "columbus"): (-97.37, 41.43), ("NE", "fremont"): (-96.50, 41.44),
    # Iowa
    ("IA", "des moines"): (-93.61, 41.59), ("IA", "cedar rapids"): (-91.64, 42.01),
    ("IA", "davenport"): (-90.58, 41.52), ("IA", "sioux city"): (-96.40, 42.50),
    ("IA", "iowa city"): (-91.53, 41.66), ("IA", "waterloo"): (-92.34, 42.49),
    ("IA", "ames"): (-93.62, 42.03), ("IA", "council bluffs"): (-95.86, 41.26),
    # Mississippi
    ("MS", "jackson"): (-90.18, 32.30), ("MS", "tupelo"): (-88.70, 34.26),
    ("MS", "hattiesburg"): (-89.29, 31.33), ("MS", "biloxi"): (-88.89, 30.40),
    ("MS", "meridian"): (-88.70, 32.36), ("MS", "starkville"): (-88.82, 33.47),
    # Alabama
    ("AL", "birmingham"): (-86.80, 33.52), ("AL", "huntsville"): (-86.59, 34.73),
    ("AL", "tuscaloosa"): (-87.57, 33.21), ("AL", "mobile"): (-88.04, 30.69),
    ("AL", "montgomery"): (-86.30, 32.38), ("AL", "florence"): (-87.68, 34.80),
    ("AL", "decatur"): (-86.98, 34.61), ("AL", "dothan"): (-85.39, 31.22),
    # Tennessee
    ("TN", "nashville"): (-86.78, 36.16), ("TN", "memphis"): (-90.05, 35.15),
    ("TN", "knoxville"): (-83.92, 35.96), ("TN", "chattanooga"): (-85.31, 35.05),
    ("TN", "clarksville"): (-87.36, 36.53), ("TN", "murfreesboro"): (-86.39, 35.85),
    ("TN", "cookeville"): (-85.50, 36.16),
    # Louisiana
    ("LA", "new orleans"): (-90.07, 29.95), ("LA", "baton rouge"): (-91.15, 30.45),
    ("LA", "shreveport"): (-93.75, 32.53), ("LA", "lafayette"): (-92.02, 30.22),
    ("LA", "lake charles"): (-93.22, 30.21), ("LA", "monroe"): (-92.12, 32.51),
    # Illinois
    ("IL", "chicago"): (-87.63, 41.88), ("IL", "springfield"): (-89.64, 39.78),
    ("IL", "peoria"): (-89.59, 40.69), ("IL", "champaign"): (-88.24, 40.12),
    ("IL", "rockford"): (-89.09, 42.27), ("IL", "decatur"): (-88.95, 39.84),
    # Indiana
    ("IN", "indianapolis"): (-86.16, 39.77), ("IN", "fort wayne"): (-85.13, 41.08),
    ("IN", "evansville"): (-87.56, 37.97), ("IN", "south bend"): (-86.25, 41.68),
    ("IN", "terre haute"): (-87.41, 39.47), ("IN", "kokomo"): (-86.13, 40.49),
    # Georgia
    ("GA", "atlanta"): (-84.39, 33.75), ("GA", "savannah"): (-81.10, 32.08),
    ("GA", "albany"): (-84.15, 31.58), ("GA", "macon"): (-83.63, 32.84),
    ("GA", "augusta"): (-81.97, 33.47), ("GA", "columbus"): (-84.99, 32.46),
    # Carolinas
    ("NC", "raleigh"): (-78.64, 35.78), ("NC", "charlotte"): (-80.84, 35.23),
    ("NC", "greensboro"): (-79.79, 36.07), ("NC", "wilmington"): (-77.94, 34.23),
    ("SC", "columbia"): (-81.03, 34.00), ("SC", "charleston"): (-79.93, 32.78),
    ("SC", "greenville"): (-82.39, 34.85),
    # Florida
    ("FL", "jacksonville"): (-81.66, 30.33), ("FL", "miami"): (-80.19, 25.76),
    ("FL", "tampa"): (-82.46, 27.95), ("FL", "orlando"): (-81.38, 28.54),
    ("FL", "tallahassee"): (-84.28, 30.44), ("FL", "pensacola"): (-87.22, 30.44),
    ("FL", "panama city"): (-85.66, 30.16),
    # Colorado
    ("CO", "denver"): (-104.99, 39.74), ("CO", "colorado springs"): (-104.82, 38.83),
    ("CO", "pueblo"): (-104.61, 38.25), ("CO", "fort collins"): (-105.08, 40.59),
    ("CO", "greeley"): (-104.71, 40.42), ("CO", "boulder"): (-105.27, 40.01),
    # South Dakota
    ("SD", "sioux falls"): (-96.73, 43.55), ("SD", "rapid city"): (-103.23, 44.08),
    ("SD", "aberdeen"): (-98.49, 45.46), ("SD", "pierre"): (-100.35, 44.37),
    # North Dakota
    ("ND", "fargo"): (-96.79, 46.88), ("ND", "bismarck"): (-100.78, 46.81),
    ("ND", "grand forks"): (-97.03, 47.93), ("ND", "minot"): (-101.30, 48.23),
    # Minnesota
    ("MN", "minneapolis"): (-93.27, 44.98), ("MN", "st paul"): (-93.09, 44.95),
    ("MN", "rochester"): (-92.48, 44.02), ("MN", "duluth"): (-92.10, 46.79),
    # Wisconsin
    ("WI", "milwaukee"): (-87.91, 43.04), ("WI", "madison"): (-89.40, 43.07),
    ("WI", "green bay"): (-88.02, 44.51),
    # Ohio
    ("OH", "columbus"): (-82.99, 39.96), ("OH", "cleveland"): (-81.69, 41.50),
    ("OH", "dayton"): (-84.19, 39.76), ("OH", "toledo"): (-83.54, 41.65),
    # Kentucky
    ("KY", "louisville"): (-85.76, 38.25), ("KY", "lexington"): (-84.50, 38.04),
    ("KY", "bowling green"): (-86.44, 36.99), ("KY", "paducah"): (-88.60, 37.08),
    # Virginia / West Virginia
    ("VA", "richmond"): (-77.44, 37.54), ("VA", "virginia beach"): (-75.98, 36.85),
    ("WV", "charleston"): (-81.63, 38.35),
    # Michigan
    ("MI", "detroit"): (-83.05, 42.33), ("MI", "grand rapids"): (-85.67, 42.96),
    ("MI", "flint"): (-83.69, 43.01), ("MI", "kalamazoo"): (-85.59, 42.29),
    # Pennsylvania
    ("PA", "philadelphia"): (-75.17, 39.95), ("PA", "pittsburgh"): (-79.99, 40.44),
    # New York
    ("NY", "new york"): (-74.01, 40.71), ("NY", "buffalo"): (-78.88, 42.89),
    ("NY", "albany"): (-73.76, 42.65), ("NY", "syracuse"): (-76.15, 43.05),
    # New Mexico
    ("NM", "albuquerque"): (-106.65, 35.08), ("NM", "las cruces"): (-106.75, 32.35),
    ("NM", "roswell"): (-104.52, 33.39), ("NM", "clovis"): (-103.21, 34.41),
    # Wyoming
    ("WY", "cheyenne"): (-104.82, 41.14), ("WY", "casper"): (-106.31, 42.87),
    # Montana
    ("MT", "billings"): (-108.50, 45.78), ("MT", "great falls"): (-111.30, 47.51),
    # Arizona
    ("AZ", "phoenix"): (-112.07, 33.45), ("AZ", "tucson"): (-110.97, 32.22),
}

# "City, STATE" or "City, ST" — captures multi-word cities like "Oklahoma City"
_STATE_PATTERN = '|'.join(re.escape(state) for state in sorted(_STATE_ABBREVS, key=len, reverse=True))
_STATE_TOKEN = re.compile(rf'\b({_STATE_PATTERN})\b', re.IGNORECASE)
_CITY_STATE = re.compile(
    rf'\b([a-z][a-z.]+(?:[ \t]+[a-z][a-z.]+){{0,4}})[ \t]*,[ \t]*({_STATE_PATTERN})\b',
    re.IGNORECASE,
)

# NWS-style: "X miles DIR of City" or "X E City [County, ST]"
_MILES_OF = re.compile(
    r'(\d{1,3})\s+'
    r'(?:miles?\s+)?'
    r'(N|S|E|W|NE|NW|SE|SW|north|south|east|west|'
    r'northeast|northwest|southeast|southwest)\s+'
    r'(?:of\s+)?'
    r'([A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+)*)',
    re.IGNORECASE,
)

_DIR_BEARING = {
    "N": (0, 1), "NORTH": (0, 1),
    "S": (0, -1), "SOUTH": (0, -1),
    "E": (1, 0), "EAST": (1, 0),
    "W": (-1, 0), "WEST": (-1, 0),
    "NE": (0.707, 0.707), "NORTHEAST": (0.707, 0.707),
    "NW": (-0.707, 0.707), "NORTHWEST": (-0.707, 0.707),
    "SE": (0.707, -0.707), "SOUTHEAST": (0.707, -0.707),
    "SW": (-0.707, -0.707), "SOUTHWEST": (-0.707, -0.707),
}

# Approximate degrees per mile at mid-US latitude (~37°N)
_DEG_PER_MILE_LON = 1.0 / 54.6
_DEG_PER_MILE_LAT = 1.0 / 69.0


def _lookup_city(city: str, state_raw: str) -> Optional[Tuple[float, float]]:
    """Look up (lon, lat) for a city+state combo."""
    state_code = _STATE_ABBREVS.get(state_raw.upper())
    if not state_code:
        return None
    return _US_CITIES.get((state_code, city.lower().replace('.', '')))


def _city_suffix(city_text: str, state: str):
    # Sentence words before a city ("Damage Near Norman, OK") are not part
    # of its name. Prefer the longest suffix present in the curated gazetteer.
    words = city_text.split()
    for offset in range(len(words)):
        name = ' '.join(words[offset:])
        coords = _lookup_city(name, state)
        if coords:
            return name, coords
    return None


def _extract_city_state(text: str) -> Optional[Tuple[float, float, str]]:
    """
    Return (lon, lat, place_name) from "City, State" pattern in text, or None.
    Also tries NWS-style "X miles DIR of City" with offset.
    """
    # Try "X miles DIR of City" with state context from full text
    for m_miles in _MILES_OF.finditer(text):
        miles = int(m_miles.group(1))
        direction = m_miles.group(2).upper()
        city_name = m_miles.group(3)

        # Try to find state from nearby "City, ST" or "[County, ST]" patterns
        remainder = text[m_miles.end():]
        for state_match in _STATE_TOKEN.finditer(remainder[:60]):
            matched_city = _city_suffix(city_name, state_match.group(1))
            if matched_city and direction in _DIR_BEARING:
                city_name, coords = matched_city
                dx, dy = _DIR_BEARING[direction]
                lon = coords[0] + dx * miles * _DEG_PER_MILE_LON
                lat = coords[1] + dy * miles * _DEG_PER_MILE_LAT
                place_name = f"{miles} mi {direction} of {city_name}, {state_match.group(1)}"
                return (lon, lat, place_name)

    # Try "City, State" patterns
    for m in _CITY_STATE.finditer(text):
        city_name = m.group(1)
        state_raw = m.group(2)
        matched_city = _city_suffix(city_name, state_raw)
        if matched_city:
            city_name, coords = matched_city
            return (coords[0], coords[1], f"{city_name}, {state_raw}")

    return None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def extract_location_from_text(text: str) -> Optional[Dict]:
    """
    Attempt to extract geographic location from tweet text.

    Returns dict with keys:
        coordinates: {"type": "Point", "coordinates": [lon, lat]}
        coordinate_source: "text_coords" | "text_city"
        place: {"name": str}  (for city matches only)
    Or None if no location found.
    """
    if not isinstance(text, str) or not text:
        return None

    # Priority 1: explicit coordinates in text (highest confidence)
    coords = _extract_decimal_coords(text)
    if coords:
        return {
            "coordinates": {"type": "Point", "coordinates": [coords[0], coords[1]]},
            "coordinate_source": "text_coords",
        }

    coords = _extract_dms_coords(text)
    if coords:
        return {
            "coordinates": {"type": "Point", "coordinates": [coords[0], coords[1]]},
            "coordinate_source": "text_coords",
        }

    # Priority 2: city/state from text (lower confidence but still useful)
    result = _extract_city_state(text)
    if result:
        lon, lat, place_name = result
        return {
            "coordinates": {"type": "Point", "coordinates": [lon, lat]},
            "coordinate_source": "text_city",
            "place": {"name": place_name},
        }

    return None
