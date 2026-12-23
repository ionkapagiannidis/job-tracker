"""Job sectors, event types, event cost, and the search filters (v3).

Job sectors (column `category` in tracker.csv):
  VC | PE | Family Office | FP&A Scale-up | FP&A Startup | Startup Finance | Other
  - Startup  = pre-seed to Series A.  Scale-up = Series B or later (or roughly 150+ employees).
  - "Startup Finance" = finance roles at startups other than FP&A (strategic finance, finance
    generalist, finance & BizOps, accounting/controlling, founder's associate finance ...).
  - "Other" = legacy rows (e.g. FP&A at corporates) that no sector fits; hidden by default in the UI.

Events: event_type is one of EVENT_TYPES; cost is "Free", a price such as "€25", or "" (unknown).

Search filters (written by the UI to data/logs/<mode>-filters.json, read by daily.ps1 and the fetchers):
  jobs:   {"sectors": [...], "levels": [...], "countries": [...], "city": "", "languages": ["English", ...]}
  events: {"cities": ["Berlin", ...], "types": [...], "cost": "any"|"free"|"max", "max_price": 20,
           "date_from": "YYYY-MM-DD", "date_to": "YYYY-MM-DD"}
"""
import json
import re

from .dedupe import norm, norm_org

SECTORS = ["VC", "PE", "Family Office", "FP&A Scale-up", "FP&A Startup", "Startup Finance"]
ALL_SECTORS = SECTORS + ["Other"]
FINANCE_SECTORS = ["FP&A Scale-up", "FP&A Startup", "Startup Finance"]
LEVELS = ["Working Student", "Internship", "Analyst", "Associate", "Senior Associate", "Manager / VP"]
DEFAULT_LEVELS = ["Internship", "Analyst", "Associate"]  # what scheduled searches look for
EVENT_TYPES = ["Pitch / demo day", "Drinks / networking", "Conference / summit", "Panel / workshop", "Other"]

_SECTOR_ALIASES = {
    "vc": "VC", "venturecapital": "VC", "pe": "PE", "privateequity": "PE",
    "familyoffice": "Family Office", "fo": "Family Office", "singlefamilyoffice": "Family Office",
    "multifamilyoffice": "Family Office",
    "fpandascaleup": "FP&A Scale-up", "fpascaleup": "FP&A Scale-up", "fpandaatscaleups": "FP&A Scale-up",
    "fpandastartup": "FP&A Startup", "fpastartup": "FP&A Startup", "fpandaatstartups": "FP&A Startup",
    "startupfinance": "Startup Finance", "otherfinancestartup": "Startup Finance",
    "otherfinancerolesinstartups": "Startup Finance", "financestartup": "Startup Finance",
    "other": "Other",
}

# Funding stage of employers we know (fetcher boards + rows already in the tracker).
# "startup" = pre-seed to Series A; "scale-up" = Series B+; "corporate" = listed / large / non-VC-backed.
_KNOWN_STAGE = {
    # startups
    "buena": "startup", "dust": "startup", "langdock": "startup", "h company": "startup", "bunch": "startup",
    "bees and bears": "startup", "lyceum": "startup", "quantumdiamonds": "startup", "spektr": "startup",
    "hypersonica": "startup",
    # corporates (no sector fits: "Other")
    "delivery hero": "corporate", "jde peet s": "corporate", "dun and bradstreet": "corporate",
    "nexperia germany": "corporate", "nexperia": "corporate", "thermo fisher scientific": "corporate",
    "penumbra": "corporate", "blackstone": "corporate", "spotify": "corporate", "stripe": "corporate",
    "elastic": "corporate", "ionos": "corporate", "flix": "corporate", "hellofresh": "corporate",
    "home24": "corporate", "deliveroo": "corporate", "auto1": "corporate", "wise": "corporate",
    "adyen": "corporate", "intercom": "scale-up", "polestar": "corporate", "uipath": "corporate",
}


def known_stage(org) -> str:
    return _KNOWN_STAGE.get(norm_org(org), "")


def canonical_sector(v) -> str:
    """Exact or alias match against ALL_SECTORS; unknown -> ''."""
    s = str(v or "").strip()
    for a in ALL_SECTORS:
        if a.lower() == s.lower():
            return a
    return _SECTOR_ALIASES.get(norm(s).replace(" ", ""), "")


def finance_sector(base: str, stage: str) -> str:
    """base: 'FP&A' or 'Strategic Finance' (fetcher category); stage: startup | scale-up | corporate | ''."""
    if stage == "startup":
        return "FP&A Startup" if base == "FP&A" else "Startup Finance"
    if stage == "scale-up":
        return "FP&A Scale-up"
    return "Other"


def migrate_category(row: dict) -> str:
    """Map a v2 category (FP&A / Strategic Finance) to a v3 sector; others pass through."""
    cat = row.get("category") or ""
    if row.get("type") == "event":
        return "Event"
    if cat in ALL_SECTORS:
        return cat
    if cat in ("FP&A", "Strategic Finance"):
        if re.search(r"family office", row.get("organization") or "", re.I):
            return "Family Office"
        org = row.get("organization")
        stage = known_stage(org) or ("scale-up" if norm_org(org) in _SCALEUPS_V2 else "")
        return finance_sector(cat, stage)
    return canonical_sector(cat) or ("Other" if cat else "")


# v2 rows from employers that are VC-backed scale-ups (Series B+).
_SCALEUPS_V2 = {norm_org(x) for x in [
    "GetYourGuide", "TravelPerk", "Coda", "Unobravo", "Papaya Global", "Parloa", "Stegra", "Jobandtalent",
    "Taxfix", "CoachHub"]}


# ---------------------------------------------------------------- events
_TYPE_RULES = [
    ("Pitch / demo day", r"\b(pitch\w*|demo ?day|demo night|startup competition|finals?|showcase|investor day)\b"),
    ("Conference / summit", r"\b(conference|summit|congress|festival|forum|expo|week|gala|awards?)\b"),
    ("Panel / workshop", r"\b(panel|workshop|fireside|talk|masterclass|office hours|session|lecture|bootcamp|"
                         r"seminar|q ?& ?a|ama|chat with|how to)\b"),
    ("Drinks / networking", r"\b(drinks?|networking|meetup|meet-up|mixer|breakfast|brunch|dinner|lunch|apero|"
                            r"aperitivo|happy hour|social|get[- ]together|stammtisch|lounge|circle|club|community|"
                            r"meet ?(&|and) ?greet|meet the|connect\w*|stroll|walk|coffee|founders meet|xmas|christmas|"
                            r"night|party|reception|matching|matchmaking)\b"),
]


def guess_event_type(title: str, description: str = "") -> str:
    text = f"{title or ''} {description or ''}"
    for label, rx in _TYPE_RULES:
        if re.search(rx, title or "", re.I):
            return label
    for label, rx in _TYPE_RULES:
        if description and re.search(rx, text, re.I):
            return label
    return "Other"


def canonical_event_type(v, title: str = "") -> str:
    s = norm(v)
    if not s:
        return guess_event_type(title)
    for label in EVENT_TYPES:
        if norm(label) == s:
            return label
    if re.search(r"pitch|demo", s):
        return "Pitch / demo day"
    if re.search(r"drink|network|meetup|social|mixer|breakfast|dinner", s):
        return "Drinks / networking"
    if re.search(r"conference|summit|festival|forum|expo", s):
        return "Conference / summit"
    if re.search(r"panel|workshop|fireside|talk|seminar|masterclass", s):
        return "Panel / workshop"
    return guess_event_type(title) if title else "Other"


_PRICE_RE = re.compile(r"(\d+(?:[.,]\d{1,2})?)")


def norm_cost(v) -> str:
    """'free', '0', 'Free (registration)' -> 'Free'; '25 EUR', '€25', 'EUR 25.00' -> '€25'; unknown -> ''."""
    s = str(v if v is not None else "").strip()
    if not s:
        return ""
    if re.search(r"\b(free|kostenlos|gratis|gratuit|no cost)\b", s, re.I) or re.fullmatch(r"[€$£]?\s*0+([.,]0+)?\s*(eur|€)?", s, re.I):
        return "Free"
    m = _PRICE_RE.search(s)
    if not m:
        return s[:30]
    num = float(m.group(1).replace(",", "."))
    if num == 0:
        return "Free"
    amount = f"{num:g}"
    if "£" in s or re.search(r"\bgbp\b", s, re.I):
        return f"£{amount}"
    if "$" in s or re.search(r"\busd\b", s, re.I):
        return f"${amount}"
    if re.search(r"\b(chf|sek|nok|dkk|pln|czk|huf)\b", s, re.I):
        cur = re.search(r"\b(chf|sek|nok|dkk|pln|czk|huf)\b", s, re.I).group(1).upper()
        return f"{cur} {amount}"
    return f"€{amount}"


def cost_value(cost: str):
    """'Free' -> 0, '€25' -> 25.0, unknown -> None."""
    if cost == "Free":
        return 0.0
    m = _PRICE_RE.search(cost or "")
    return float(m.group(1).replace(",", ".")) if m else None


_TIME_RE = re.compile(r"\b([01]?\d|2[0-3])[:.h]([0-5]\d)\b")


def norm_time(v) -> str:
    """'18:30', '6:30 PM', '18.30 Uhr' -> 'HH:MM'; unknown -> ''."""
    s = str(v or "").strip()
    if not s:
        return ""
    m = re.search(r"T(\d{2}):?(\d{2})", s)
    if m:
        return f"{m.group(1)}:{m.group(2)}"
    m = re.search(r"\b(1[0-2]|0?\d)(?::([0-5]\d))?\s*([ap])\.?m\.?\b", s, re.I)
    if m:
        h = int(m.group(1)) % 12 + (12 if m.group(3).lower() == "p" else 0)
        return f"{h:02d}:{m.group(2) or '00'}"
    m = _TIME_RE.search(s)
    if m:
        return f"{int(m.group(1)):02d}:{m.group(2)}"
    return ""


# ---------------------------------------------------------------- search filters
def load_filters(path) -> dict:
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _lang_names(langs: str) -> list:
    return [re.sub(r"\s*\(.*\)$", "", p).strip().lower() for p in str(langs or "").split(",") if p.strip()]


def job_matches(item: dict, f: dict) -> bool:
    """True if a job item passes the jobs search filters (empty filter = no restriction)."""
    if not f:
        return True
    if f.get("sectors") and item.get("category") not in f["sectors"]:
        return False
    if f.get("levels") and item.get("level") and item.get("level") not in f["levels"]:
        return False
    if f.get("countries") and item.get("country") and item.get("country") not in f["countries"]:
        return False
    city = str(f.get("city") or "").strip().lower()
    if city and city not in str(item.get("location") or "").lower():
        return False
    if f.get("languages"):
        ok = {str(x).lower() for x in f["languages"]} | {"english"}
        if any(l not in ok for l in _lang_names(item.get("languages"))):
            return False
    return True


def event_matches(item: dict, f: dict) -> bool:
    if not f:
        return True
    cities = [str(c).strip().lower() for c in f.get("cities") or [] if str(c).strip()]
    where = f"{item.get('city') or ''} {item.get('location') or ''}".lower()
    if cities and not any(c in where for c in cities):
        return False
    if f.get("types") and item.get("event_type") not in f["types"]:
        return False
    cost = f.get("cost") or "any"
    if cost != "any":
        v = cost_value(item.get("cost") or "")
        if v is not None:  # unknown cost is kept: the user checks it on the event page
            if cost == "free" and v > 0:
                return False
            if cost == "max" and v > float(f.get("max_price") or 0):
                return False
    d = item.get("date") or ""
    if f.get("date_from") and d and d < f["date_from"]:
        return False
    if f.get("date_to") and d and d > f["date_to"]:
        return False
    return True
