"""Reads the JSON files the agents/fetchers drop into data/inbox/ and validates their items (spec-v2 §4).

File format:
  {"agent": str, "run_date": "YYYY-MM-DD", "mode": "jobs|events|startups", "notes": str, "items": [...]}
Job items:     {type:"job", category, level, title, organization, location, country, languages, date, deadline, url, source}
Event items:   {type:"event", category:"Event", level:"", title, organization, location, country, languages:"", date, deadline, url, source}
Startup items: {type:"startup", company, website, sector, round, amount_eur, announced, investors, description, url, source}

Validation: jobs outside the configured region are dropped (unknown country is kept);
events in the past, undated or more than EVENT_DAYS ahead are dropped; startups announced more than
STARTUP_DAYS ago (or undated / in the future) or in a round other than Pre-Seed/Seed/Series A/Series B are dropped.
Items are deduplicated across all inbox files by URL and by dedupe key (app.dedupe).
"""
import json
import re
import shutil
import time
from datetime import date, timedelta

from . import geo
from .config import INBOX_DIR
from .dedupe import ROUNDS, canonical_round, item_key, norm
from .startups import norm_amount
from . import sectors
from .tracker import LEVELS

PROCESSED_DIR = INBOX_DIR / "processed"
FIELDS = ["type", "category", "level", "title", "organization", "location", "city", "country", "languages",
          "date", "time", "deadline", "event_type", "cost", "url", "source"]
STARTUP_FIELDS = ["company", "website", "city", "sector", "round", "amount_eur", "announced", "investors",
                  "description", "url", "source"]
MODES = ("jobs", "events", "startups")
EVENT_DAYS = 30      # default search window (digest wording)
EVENT_MAX_DAYS = 365 # events further ahead than this are dropped
STARTUP_DAYS = 365
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_URL_RE = re.compile(r"^https?://", re.IGNORECASE)
_CATEGORY_ALIASES = {
    "vc": "VC", "venturecapital": "VC", "pe": "PE", "privateequity": "PE",
    "fpanda": "FP&A", "fpa": "FP&A", "financialplanningandanalysis": "FP&A",
    "strategicfinance": "Strategic Finance", "strategyfinance": "Strategic Finance",
}


def _norm_date(v) -> str:
    v = ("" if v is None else str(v)).strip()[:10]
    if not _DATE_RE.match(v):
        return ""
    try:
        date.fromisoformat(v)
    except ValueError:
        return ""
    return v


def _pick(value: str, allowed) -> str:
    """Case-insensitive match against allowed values; unknown -> ''."""
    for a in allowed:
        if a.lower() == value.lower():
            return a
    return ""


def _category(v: str) -> str:
    """v3 sector; a v2 label (FP&A / Strategic Finance) is kept so tracker.fill_v3 can map it by employer."""
    s = sectors.canonical_sector(v)
    if s:
        return s
    return _CATEGORY_ALIASES.get(norm(v).replace(" ", ""), "")


def _level(v: str) -> str:
    lv = _pick(v, LEVELS)
    if lv:
        return lv
    n = norm(v)
    if "working student" in n or "werkstudent" in n or "part time" in n:
        return "Working Student"
    if "intern" in n or "trainee" in n or "graduate" in n:
        return "Internship"
    if re.search(r"\b(senior|sr) associate", n):
        return "Senior Associate"
    if "associate" in n:
        return "Associate"
    if re.search(r"\b(manager|vp|vice president|principal)\b", n):
        return "Manager / VP"
    if "analyst" in n:
        return "Analyst"  # "Senior Analyst" counts as Analyst
    return ""


def norm_languages(v) -> str:
    """'German (fluent), English' -> 'English, German (fluent)'; blank -> 'English'."""
    if isinstance(v, list):
        parts = [str(x).strip() for x in v]
    else:
        parts = re.split(r"[,;/]", "" if v is None else str(v))
    parts = [p.strip() for p in parts if p and p.strip()]
    rest = [p for p in parts if not norm(p).startswith("english")]
    seen, uniq = set(), []
    for p in rest:
        if norm(p) not in seen:
            seen.add(norm(p))
            uniq.append(p)
    return ", ".join(["English"] + uniq)


def _normalise_listing(raw: dict, today: str, agent: str):
    it = {f: ("" if raw.get(f) is None else str(raw.get(f))).strip() for f in FIELDS}
    if isinstance(raw.get("languages"), list):
        it["languages"] = ", ".join(str(x) for x in raw["languages"])
    if not it["title"] or not it["url"]:
        return None, f"missing title/url: {it['title'] or it['url'] or '?'}"
    if not _URL_RE.match(it["url"]):
        return None, f"non-http url: {it['url']}"
    it["type"] = "event" if it["type"].lower() == "event" else "job"
    it["date"] = _norm_date(it["date"])
    it["deadline"] = _norm_date(it["deadline"])
    if not it["source"]:
        it["source"] = agent
    it["country"] = geo.canonical_country(it["country"]) or geo.guess_country(it["location"])
    if it["type"] == "event":
        it["category"], it["level"], it["languages"] = "Event", "", ""
        it["country"] = it["country"] or geo.guess_country(it["city"]) or ""
        it["event_type"] = sectors.canonical_event_type(it["event_type"], it["title"])
        it["cost"] = sectors.norm_cost(it["cost"])
        it["time"] = sectors.norm_time(it["time"])
        if not it["date"]:
            return None, f"undated event dropped: {it['title']}"
        if it["date"] < today:
            return None, f"past event dropped: {it['date']} {it['title']}"
        horizon = (date.fromisoformat(today) + timedelta(days=EVENT_MAX_DAYS)).isoformat()
        if it["date"] > horizon:
            return None, f"event more than {EVENT_MAX_DAYS} days ahead dropped: {it['date']} {it['title']}"
        return it, None
    it["event_type"] = it["cost"] = it["time"] = ""
    it["category"] = _category(it["category"])
    it["level"] = _level(it["level"])
    it["languages"] = norm_languages(it["languages"])
    if it["country"] and not geo.is_allowed(it["country"]):
        return None, f"job outside region dropped ({it['country']}): {it['title']} @ {it['organization']}"
    return it, None


def _normalise_startup(raw: dict, today: str, agent: str):
    it = {f: ("" if raw.get(f) is None else raw.get(f)) for f in STARTUP_FIELDS}
    for f in STARTUP_FIELDS:
        if f == "investors" and isinstance(it[f], list):
            it[f] = ", ".join(str(x).strip() for x in it[f] if str(x).strip())
        elif f != "amount_eur":
            it[f] = str(it[f]).strip()
    it["type"] = "startup"
    if not it["company"]:
        return None, "startup without company"
    if not it["url"] or not _URL_RE.match(it["url"]):
        return None, f"startup without http url: {it['company']}"
    rnd = canonical_round(it["round"])
    if rnd not in ROUNDS:
        return None, f"startup round not allowed ({it['round'] or 'blank'}): {it['company']}"
    it["round"] = rnd
    it["announced"] = _norm_date(it["announced"])
    if not it["announced"]:
        return None, f"startup without announced date: {it['company']}"
    oldest = (date.fromisoformat(today) - timedelta(days=STARTUP_DAYS)).isoformat()
    if it["announced"] < oldest:
        return None, f"startup round older than {STARTUP_DAYS} days dropped: {it['announced']} {it['company']}"
    if it["announced"] > today:
        return None, f"startup with future announced date dropped: {it['announced']} {it['company']}"
    if it["website"] and not _URL_RE.match(it["website"]):
        it["website"] = "https://" + it["website"].lstrip("/")
    if not it["source"]:
        it["source"] = agent
    it["amount_eur"] = norm_amount(it["amount_eur"])
    if it["city"]:
        from .fetchers.events import city_info
        it["city"] = city_info(it["city"])[0]
    return it, None


def normalise_item(raw: dict, today: str, agent: str = ""):
    """Return (item, None) or (None, reason). Startup items get type 'startup'."""
    if not isinstance(raw, dict):
        return None, "item is not an object"
    t = str(raw.get("type") or "").strip().lower()
    if t == "startup" or (not t and raw.get("company") and not raw.get("title")):
        return _normalise_startup(raw, today, agent)
    return _normalise_listing(raw, today, agent)


def _file_mode(data: dict, items) -> str:
    m = str(data.get("mode") or "").strip().lower()
    if m in MODES:
        return m
    types = {i.get("type") for i in items}
    if "startup" in types:
        return "startups"
    if types == {"event"}:
        return "events"
    return "jobs"


def read_inbox(today: str):
    """Return dict(items=[job/event], startups=[startup], files=[Path], modes={file name: mode},
    notes=[(agent, str)], errors=[str], dropped=[str], duplicates=int)."""
    out = {"items": [], "startups": [], "files": [], "modes": {}, "notes": [], "notes_by_mode": {},
           "errors": [], "dropped": [], "duplicates": 0, "dup_by_file": {}, "notes_by_file": {}}
    if not INBOX_DIR.exists():
        return out
    by_url, by_key = {}, {}
    for path in sorted(INBOX_DIR.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as e:
            out["errors"].append(f"{path.name}: could not read JSON ({e}); left in inbox")
            continue
        if not isinstance(data, dict) or not isinstance(data.get("items", []), list):
            out["errors"].append(f"{path.name}: unexpected structure (need an object with an 'items' list); left in inbox")
            continue
        agent = str(data.get("agent") or path.stem).strip()
        out["files"].append(path)
        valid = []
        for raw in data.get("items") or []:
            it, why = normalise_item(raw, today, agent)
            if it is None:
                out["dropped"].append(f"{path.name}: {why}")
                continue
            it["_file"] = path.name
            valid.append(it)
        mode = out["modes"][path.name] = _file_mode(data, valid)
        if str(data.get("notes") or "").strip():
            note = (agent, str(data["notes"]).strip())
            out["notes"].append(note)
            out["notes_by_mode"].setdefault(mode, []).append(note)
            out["notes_by_file"][path.name] = str(data["notes"]).strip()
        for it in valid:
            # startups: key only (one news article often covers several rounds)
            url = "" if it["type"] == "startup" else it["url"].strip().lower()
            key = item_key(it)
            prev = (by_url.get((it["type"], url)) if url else None) or by_key.get(key)
            if prev is not None:
                out["duplicates"] += 1
                out["dup_by_file"][path.name] = out["dup_by_file"].get(path.name, 0) + 1
                for k, v in it.items():  # fill blanks of the first copy from the duplicate
                    if v and not prev.get(k):
                        prev[k] = v
                continue
            by_url[(it["type"], url)] = it
            by_key[key] = it
            (out["startups"] if it["type"] == "startup" else out["items"]).append(it)
    return out


def archive(files) -> None:
    """Move processed inbox files to data/inbox/processed/ (timestamp-prefixed, never overwrite)."""
    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for p in files:
        dest = PROCESSED_DIR / f"{stamp}_{p.name}"
        n = 1
        while dest.exists():
            dest = PROCESSED_DIR / f"{stamp}_{n}_{p.name}"
            n += 1
        shutil.move(str(p), str(dest))
