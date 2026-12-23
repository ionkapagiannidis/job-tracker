"""Deduplication keys (spec-v2 section 3). Standard library only.

API used across the app (fetchers, inbox loader, tracker merge, startups):
  norm(s), norm_org(s), city_of(location), canonical_round(s),
  job_key(item), event_key(item), startup_key(item), item_key(item)

Keys compare spaces-free, so "Private-Equity", "Private Equity" and "PrivateEquity" match.
"""
import re
import unicodedata

_GENDER_RE = re.compile(
    r"\(\s*(?:m\s*/\s*w\s*/\s*d|m\s*/\s*f\s*/\s*d|f\s*/\s*m\s*/\s*d|w\s*/\s*m\s*/\s*d|d\s*/\s*f\s*/\s*m|"
    r"m\s*/\s*f\s*/\s*x|f\s*/\s*m\s*/\s*x|m\s*/\s*w\s*/\s*x|all\s+genders?|h\s*/\s*f|f\s*/\s*h|m\s*/\s*f|f\s*/\s*m|"
    r"m\s*/\s*w|w\s*/\s*m|gn\*?)\s*\)",
    re.IGNORECASE)
_SPECIAL = str.maketrans({"ß": "ss", "ø": "o", "Ø": "o", "æ": "ae", "Æ": "ae", "œ": "oe", "Œ": "oe",
                          "ł": "l", "Ł": "l", "đ": "d", "Đ": "d", "þ": "th", "ð": "d", "ı": "i"})
_NON_ALNUM_RE = re.compile(r"[^0-9a-z]+")
_WS_RE = re.compile(r"\s+")

LEGAL_WORDS = {
    # spec list
    "gmbh", "ag", "se", "ltd", "llp", "sa", "sas", "bv", "nv", "ab", "as", "oy", "spa", "srl",
    "inc", "group", "holding",
    # common extras (same purpose)
    "kg", "co", "plc", "llc", "limited", "sarl", "ug", "aps", "asa", "oyj", "holdings", "lp",
    "gmbhandcokg", "sl", "sro", "spzoo", "corp", "corporation",
}

ROUNDS = ["Pre-Seed", "Seed", "Series A", "Series B"]
_ROUND_MAP = {"preseed": "Pre-Seed", "seed": "Seed", "seriesa": "Series A", "seriesb": "Series B",
              "a": "Series A", "b": "Series B"}


def norm(s) -> str:
    """lowercase, strip accents, & -> and, drop gender tags, non-alphanumerics -> space, collapse."""
    s = "" if s is None else str(s)
    s = _GENDER_RE.sub(" ", s)
    s = s.translate(_SPECIAL)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.lower().replace("&", " and ")
    s = _NON_ALNUM_RE.sub(" ", s)
    return _WS_RE.sub(" ", s).strip()


def norm_org(s) -> str:
    """norm, then drop trailing legal/filler words (repeatedly; always keeps the first word)."""
    words = norm(s).split()
    while len(words) > 1 and words[-1] in LEGAL_WORDS:
        words.pop()
    # "... gmbh and co kg" -> after popping kg/co we may be left with a dangling "and"
    while len(words) > 1 and words[-1] == "and":
        words.pop()
        while len(words) > 1 and words[-1] in LEGAL_WORDS:
            words.pop()
    return " ".join(words)


def city_of(location) -> str:
    """First part of a location string: 'Berlin, Germany' -> 'Berlin'."""
    loc = "" if location is None else str(location)
    part = re.split(r"[,;/|()]| - | – | — ", loc, maxsplit=1)[0]
    return part.strip()


def canonical_round(s) -> str:
    """'pre-seed', 'Pre Seed', 'SERIES A' -> canonical spec value; anything else -> ''."""
    return _ROUND_MAP.get(norm(s).replace(" ", ""), "")


def _c(s: str) -> str:
    return s.replace(" ", "")


def job_key(item: dict) -> str:
    return "job|" + "|".join([
        _c(norm_org(item.get("organization"))),
        _c(norm(item.get("title"))),
        _c(norm(city_of(item.get("location")))),
    ])


def event_key(item: dict) -> str:
    return "event|" + _c(norm(item.get("title"))) + "|" + str(item.get("date") or "").strip()[:10]


def startup_key(item: dict) -> str:
    rnd = canonical_round(item.get("round")) or str(item.get("round") or "").strip()
    return "startup|" + _c(norm_org(item.get("company"))) + "|" + rnd


def item_key(item: dict) -> str:
    t = str(item.get("type") or "").strip().lower()
    if t == "startup" or (not t and item.get("company") and not item.get("title")):
        return startup_key(item)
    if t == "event":
        return event_key(item)
    return job_key(item)
