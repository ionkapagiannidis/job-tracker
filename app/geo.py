"""Country detection from free-text locations (English country names).

API: guess_country(location) -> 'Germany' | 'United Kingdom' | 'United States' | ... | ''
     canonical_country(name) -> canonical English name for an alias/native name/ISO code, or ''
     is_allowed(country)     -> True if country is in config.allowed_countries()
"""
import re

from . import config
from .dedupe import norm

# ---- country names, native names, aliases (normalised with dedupe.norm) -> English name ----
_COUNTRY_ALIASES = {
    "Austria": ["austria", "osterreich", "oesterreich"],
    "Belgium": ["belgium", "belgique", "belgie", "belgien"],
    "Bulgaria": ["bulgaria"],
    "Croatia": ["croatia", "hrvatska"],
    "Cyprus": ["cyprus"],
    "Czechia": ["czechia", "czech republic", "cesko", "ceska republika", "tschechien"],
    "Denmark": ["denmark", "danmark", "daenemark", "danemark"],
    "Estonia": ["estonia", "eesti"],
    "Finland": ["finland", "suomi", "finnland"],
    "France": ["france", "frankreich"],
    "Germany": ["germany", "deutschland", "allemagne"],
    "Greece": ["greece", "hellas", "griechenland"],
    "Hungary": ["hungary", "magyarorszag", "ungarn"],
    "Ireland": ["ireland", "republic of ireland", "eire", "irland"],
    "Italy": ["italy", "italia", "italien"],
    "Latvia": ["latvia", "latvija"],
    "Lithuania": ["lithuania", "lietuva"],
    "Luxembourg": ["luxembourg", "luxemburg"],
    "Malta": ["malta"],
    "Netherlands": ["netherlands", "the netherlands", "nederland", "holland", "niederlande", "pays bas"],
    "Poland": ["poland", "polska", "polen"],
    "Portugal": ["portugal"],
    "Romania": ["romania", "rumanien"],
    "Slovakia": ["slovakia", "slovensko", "slowakei"],
    "Slovenia": ["slovenia", "slovenija"],
    "Spain": ["spain", "espana", "spanien", "espagne"],
    "Sweden": ["sweden", "sverige", "schweden"],
    "Norway": ["norway", "norge", "norwegen"],
    "Iceland": ["iceland", "island"],
    "Liechtenstein": ["liechtenstein"],
    "United Kingdom": ["united kingdom", "uk", "u k", "great britain", "britain", "england", "scotland",
                      "wales", "northern ireland", "grossbritannien", "royaume uni"],
    "Switzerland": ["switzerland", "schweiz", "suisse", "svizzera", "swiss"],
    # rest of Europe / neighbours (not allowed, but detected)
    "Serbia": ["serbia"], "Ukraine": ["ukraine"], "Turkey": ["turkey", "turkiye"], "Albania": ["albania"],
    "Bosnia and Herzegovina": ["bosnia", "bosnia and herzegovina"], "North Macedonia": ["north macedonia", "macedonia"],
    "Montenegro": ["montenegro"], "Moldova": ["moldova"], "Belarus": ["belarus"], "Russia": ["russia"],
    "Armenia": ["armenia"], "Monaco": ["monaco"], "Andorra": ["andorra"], "San Marino": ["san marino"],
    "Kosovo": ["kosovo"], "Gibraltar": ["gibraltar"],
    # frequent non-European locations
    "United States": ["united states", "united states of america", "usa", "u s a", "us", "u s"],
    "Canada": ["canada"], "United Arab Emirates": ["united arab emirates", "uae", "dubai", "abu dhabi"],
    "Israel": ["israel", "tel aviv"], "Singapore": ["singapore"], "Hong Kong": ["hong kong"],
    "India": ["india"], "China": ["china"], "Japan": ["japan"], "Australia": ["australia"],
    "Saudi Arabia": ["saudi arabia", "riyadh"], "Qatar": ["qatar", "doha"], "Brazil": ["brazil"],
}

# ISO alpha-2 (and a few alpha-3) codes. Codes that are also US state codes are handled separately.
_CODES = {
    "AT": "Austria", "BE": "Belgium", "BG": "Bulgaria", "HR": "Croatia", "CY": "Cyprus", "CZ": "Czechia",
    "DK": "Denmark", "EE": "Estonia", "FI": "Finland", "FR": "France", "GR": "Greece", "HU": "Hungary",
    "IE": "Ireland", "IT": "Italy", "LV": "Latvia", "LT": "Lithuania", "LU": "Luxembourg", "NL": "Netherlands",
    "PL": "Poland", "PT": "Portugal", "RO": "Romania", "SK": "Slovakia", "SI": "Slovenia", "ES": "Spain",
    "SE": "Sweden", "NO": "Norway", "IS": "Iceland", "LI": "Liechtenstein", "GB": "United Kingdom",
    "CH": "Switzerland", "DEU": "Germany", "FRA": "France", "GBR": "United Kingdom", "NLD": "Netherlands",
    "ESP": "Spain", "ITA": "Italy", "CHE": "Switzerland", "AUT": "Austria", "SWE": "Sweden", "US": "United States", "USA": "United States",
    "UK": "United Kingdom", "UAE": "United Arab Emirates",
}
# Codes shared between a European country and a US state: European meaning only when no US hint.
_AMBIGUOUS_CODES = {"DE": "Germany", "MT": "Malta", "AL": "Albania", "MD": "Moldova", "ME": "Montenegro"}

_US_STATE_CODES = {
    "AK", "AZ", "AR", "CA", "CO", "CT", "DC", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA",
    "MA", "MI", "MN", "MS", "MO", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA",
    "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
}
_US_STATES = [
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware",
    "florida", "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine",
    "maryland", "massachusetts", "michigan", "minnesota", "mississippi", "missouri", "montana", "nebraska",
    "nevada", "new hampshire", "new jersey", "new mexico", "new york", "north carolina", "north dakota",
    "ohio", "oklahoma", "oregon", "pennsylvania", "rhode island", "south carolina", "south dakota",
    "tennessee", "texas", "utah", "vermont", "virginia", "west virginia", "washington", "wisconsin",
    "wyoming", "district of columbia",
]
_US_CITIES = [
    "new york city", "nyc", "san francisco", "boston", "chicago", "los angeles", "menlo park", "palo alto",
    "seattle", "austin", "miami", "dallas", "houston", "atlanta", "denver", "greenwich", "stamford",
    "philadelphia", "silicon valley", "bay area", "washington dc", "toronto", "montreal",  # last two: Canada below
]

# ---- European cities (normalised) -> country ----
_CITIES = {
    "Germany": ["berlin", "munich", "munchen", "muenchen", "hamburg", "frankfurt", "frankfurt am main",
                "cologne", "koln", "koeln", "dusseldorf", "duesseldorf", "stuttgart", "leipzig", "dresden",
                "hanover", "hannover", "nuremberg", "nurnberg", "nuernberg", "bonn", "essen", "dortmund",
                "mannheim", "karlsruhe", "heidelberg", "bremen", "potsdam", "wiesbaden", "mainz", "aachen",
                "freiburg", "augsburg", "munster", "muenster", "kiel", "rostock", "jena", "regensburg",
                "ingolstadt", "wolfsburg", "bielefeld", "darmstadt", "walldorf", "eschborn", "grunwald",
                "pullach", "garching", "unterfohring", "bad homburg", "konigstein", "oberursel"],
    "Austria": ["vienna", "wien", "graz", "linz", "salzburg", "innsbruck", "klagenfurt"],
    "Belgium": ["brussels", "bruxelles", "brussel", "antwerp", "antwerpen", "anvers", "ghent", "gent",
                "leuven", "louvain", "liege", "bruges", "brugge", "namur", "mechelen", "wavre"],
    "Bulgaria": ["sofia", "plovdiv", "varna"],
    "Croatia": ["zagreb", "split", "rijeka"],
    "Cyprus": ["nicosia", "limassol", "larnaca"],
    "Czechia": ["prague", "praha", "brno", "ostrava"],
    "Denmark": ["copenhagen", "kobenhavn", "aarhus", "odense", "aalborg"],
    "Estonia": ["tallinn", "tartu"],
    "Finland": ["helsinki", "espoo", "tampere", "turku", "oulu"],
    "France": ["paris", "lyon", "marseille", "toulouse", "nice", "nantes", "bordeaux", "lille", "strasbourg",
               "montpellier", "rennes", "grenoble", "sophia antipolis", "la defense", "neuilly sur seine",
               "boulogne billancourt", "levallois perret", "issy les moulineaux"],
    "Greece": ["athens", "athina", "thessaloniki"],
    "Hungary": ["budapest", "debrecen"],
    "Ireland": ["dublin", "cork", "galway", "limerick"],
    "Italy": ["milan", "milano", "rome", "roma", "turin", "torino", "florence", "firenze", "bologna",
              "naples", "napoli", "venice", "venezia", "genoa", "genova", "padua", "padova", "verona", "trieste"],
    "Latvia": ["riga"],
    "Lithuania": ["vilnius", "kaunas"],
    "Luxembourg": ["luxembourg city", "ville de luxembourg", "kirchberg"],
    "Malta": ["valletta", "sliema", "st julians", "saint julians", "gzira", "msida"],
    "Netherlands": ["amsterdam", "rotterdam", "the hague", "den haag", "s gravenhage", "utrecht", "eindhoven",
                    "groningen", "leiden", "delft", "haarlem", "amstelveen", "schiphol", "hilversum", "maastricht",
                    "arnhem", "nijmegen", "breda", "tilburg", "zwolle"],
    "Poland": ["warsaw", "warszawa", "krakow", "cracow", "wroclaw", "gdansk", "poznan", "lodz", "katowice"],
    "Portugal": ["lisbon", "lisboa", "porto", "oporto", "braga", "coimbra", "funchal"],
    "Romania": ["bucharest", "bucuresti", "cluj", "cluj napoca", "timisoara", "iasi"],
    "Slovakia": ["bratislava", "kosice"],
    "Slovenia": ["ljubljana", "maribor"],
    "Spain": ["madrid", "barcelona", "valencia", "seville", "sevilla", "malaga", "bilbao", "zaragoza",
              "palma", "alicante", "san sebastian"],
    "Sweden": ["stockholm", "gothenburg", "goteborg", "malmo", "uppsala", "lund", "linkoping"],
    "Norway": ["oslo", "bergen", "trondheim", "stavanger"],
    "Iceland": ["reykjavik"],
    "Liechtenstein": ["vaduz", "schaan"],
    "United Kingdom": ["london", "city of london", "manchester", "edinburgh", "glasgow", "birmingham", "bristol",
                       "leeds", "liverpool", "cambridge", "oxford", "belfast", "cardiff", "newcastle",
                       "nottingham", "sheffield", "reading", "brighton", "aberdeen", "canary wharf", "mayfair"],
    "Switzerland": ["zurich", "zuerich", "geneva", "geneve", "genf", "basel", "bale", "bern", "berne",
                    "lausanne", "lucerne", "luzern", "zug", "lugano", "st gallen", "winterthur", "baar", "pfaffikon"],
    "Serbia": ["belgrade", "beograd", "novi sad"],
    "Ukraine": ["kyiv", "kiev", "lviv"],
    "Turkey": ["istanbul", "ankara"],
    "Monaco": ["monte carlo"],
    "Canada": ["toronto", "montreal", "vancouver"],
}

_NAME_TO_COUNTRY = {}
for _c, _names in _COUNTRY_ALIASES.items():
    for _n in _names:
        _NAME_TO_COUNTRY[_n] = _c
_CITY_TO_COUNTRY = {}
for _c, _names in _CITIES.items():
    for _n in _names:
        _CITY_TO_COUNTRY.setdefault(_n, _c)

_CANONICAL = {c.lower(): c for c in list(_COUNTRY_ALIASES)}


def _phrase_re(phrases):
    phrases = sorted(set(phrases), key=len, reverse=True)
    return re.compile(r"(?<![0-9a-z])(" + "|".join(re.escape(p) for p in phrases) + r")(?![0-9a-z])")


_COUNTRY_RE = _phrase_re([n for n in _NAME_TO_COUNTRY if n not in ("us", "u s", "island", "swiss")])
_CITY_RE = _phrase_re(list(_CITY_TO_COUNTRY))
_US_RE = _phrase_re(_US_STATES + _US_CITIES)
_CODE_TOKEN_RE = re.compile(r"(?<![A-Za-z])([A-Z]{2,3})(?![A-Za-z])")
# US state code as its own part: 'Boston, MA', 'Austin, TX 78701' (not 'Berlin OR Munich')
_US_CODE_RE = re.compile(r",\s*([A-Z]{2})\s*(?=$|,|\d|\))")


def canonical_country(name) -> str:
    """Map 'UK', 'Deutschland', 'Czech Republic', 'DE', 'germany' -> canonical English name; unknown -> ''."""
    raw = "" if name is None else str(name).strip()
    if not raw:
        return ""
    if raw.lower() in _CANONICAL:
        return _CANONICAL[raw.lower()]
    up = raw.upper()
    if up in _CODES:
        return _CODES[up]
    if up in _AMBIGUOUS_CODES:
        return _AMBIGUOUS_CODES[up]
    n = norm(raw)
    if n in _NAME_TO_COUNTRY:
        return _NAME_TO_COUNTRY[n]
    return guess_country(raw)


def guess_country(location) -> str:
    """Best-effort English country name for a free-text location, or '' if unknown."""
    raw = "" if location is None else str(location).strip()
    if not raw:
        return ""
    n = norm(raw)
    # 1) explicit country names (Europe first; 'New Jersey' / 'Jersey' are not matched as countries)
    found = [_NAME_TO_COUNTRY[m.group(1)] for m in _COUNTRY_RE.finditer(n)]
    euro = [c for c in found if c in config.EEA_COUNTRIES or c in config.UK_CH]
    # 'Georgia' alone is ambiguous (US state / country); never treat it as European either way.
    us_hint = bool(_US_RE.search(n)) or any(t in _US_STATE_CODES for t in _US_CODE_RE.findall(raw))
    if euro:
        return euro[0]
    if found:
        return found[0]
    # 2) European city names (unless the string clearly points to the US, e.g. 'Cambridge, MA')
    city = _CITY_RE.search(n)
    if city and not us_hint:
        return _CITY_TO_COUNTRY[city.group(1)]
    if us_hint:
        if city and _CITY_TO_COUNTRY[city.group(1)] == "Canada":
            return "Canada"
        return "United States"
    # 3) ISO codes written in capitals, e.g. 'Remote, DE' or 'Berlin DE'
    for tok in reversed(_CODE_TOKEN_RE.findall(raw)):
        if tok in _CODES:
            return _CODES[tok]
        if tok in _AMBIGUOUS_CODES:
            return _AMBIGUOUS_CODES[tok]
    if city:
        return _CITY_TO_COUNTRY[city.group(1)]
    return ""


def is_allowed(country) -> bool:
    """True if the (canonical) country is inside the configured job region (JOB_REGION)."""
    c = canonical_country(country) if country else ""
    return bool(c) and c in config.allowed_countries()
