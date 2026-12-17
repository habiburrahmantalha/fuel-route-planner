"""Place-name normalisation shared by the dataset builder and the input geocoder.

The Census gazetteer writes names like "Oklahoma City city" or
"Nashville-Davidson metropolitan government (balance)", while the fuel price
file says "Oklahoma City" / "Nashville". Both sides are reduced to a compact
key so they can be matched with a plain dict lookup.
"""

import re

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon",
    "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia",
    "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}
STATE_BY_NAME = {name.lower(): code for code, name in US_STATES.items()}

# Legal/statistical area descriptors the Census appends to names (longest first).
_GAZETTEER_SUFFIXES = sorted(
    [
        "city and borough", "consolidated government (balance)",
        "metropolitan government (balance)", "unified government (balance)",
        "metro government (balance)", "consolidated government", "urban county",
        "charter township", "unorganized territory", "census subarea", "municipality",
        "plantation", "township", "borough", "village", "town", "city", "cdp", "ccd",
        "comunidad", "zona urbana", "location", "purchase", "precinct", "district",
        "gore", "grant",
    ],
    key=len,
    reverse=True,
)


def strip_gazetteer_suffix(name: str) -> str:
    """'Oklahoma City city' -> 'oklahoma city'; 'Abanda CDP' -> 'abanda'."""
    s = re.sub(r"\(.*?\)", "", name.lower()).strip()
    for suffix in _GAZETTEER_SUFFIXES:
        if s.endswith(" " + suffix):
            return s[: -len(suffix) - 1].strip()
    return s


def display_name(gazetteer_name: str) -> str:
    """'New York city' -> 'New York', keeping the original capitalisation."""
    stripped = strip_gazetteer_suffix(gazetteer_name)
    return gazetteer_name[: len(stripped)] if gazetteer_name.lower().startswith(stripped) else gazetteer_name


def name_key(name: str) -> str:
    """Compact, spelling-tolerant key: 'Mc Calla' == 'McCalla', 'St. Louis' == 'Saint Louis'."""
    s = name.lower().strip().replace("&", "and")
    s = re.sub(r"\bst\.?(?=\s)", "saint", s)
    s = re.sub(r"\bste\.?(?=\s)", "sainte", s)
    s = re.sub(r"\bft\.?(?=\s)", "fort", s)
    s = re.sub(r"\bmt\.?(?=\s)", "mount", s)
    return re.sub(r"[^a-z0-9]", "", s)


def gazetteer_keys(name: str) -> set[str]:
    """All keys a gazetteer entry should be findable under."""
    base = strip_gazetteer_suffix(name)
    # "Nashville-Davidson", "Lexington-Fayette", "Macon-Bibb County" -> first part too.
    variants = {base, base.split("-")[0], base.split("/")[0]}
    return {name_key(v) for v in variants if v}


def lookup_keys(city: str) -> list[str]:
    """Keys to try, in order, for a user/station supplied city name."""
    key = name_key(city)
    keys = [key]
    if key.endswith("city"):  # "New York City" -> "new york"
        keys.append(key[: -len("city")])
    else:  # "Boise" -> gazetteer "Boise City"
        keys.append(key + "city")
    return keys


def parse_state(token: str) -> str | None:
    token = token.strip().rstrip(".")
    if token.upper() in US_STATES:
        return token.upper()
    return STATE_BY_NAME.get(token.lower())
