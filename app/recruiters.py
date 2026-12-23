"""Recruiters & headhunters who place VC / PE / family-office / startup-finance roles.

Added by hand, or found by the recruiter-finder agent on the user's click (Sonnet + web, ~$1-1.5): agencies
with a public page showing they work on such roles in the chosen countries, plus named consultants where a
public page shows them. An entry without a website or source link is dropped, and so is a consultant without a
source link (never invented). Nothing is sent to anyone from here.

data/recruiters.json {"running": "", "last": {...}, "items": [{id, name, website, specialism, countries,
    consultants: [{name, role, linkedin, email, source_url}], job_ids, status, last_contact, next_follow_up,
    notes, source_url, why, how: "agent"|"manual", added}]}
"""
import json
import os
import re
import threading
from datetime import date, datetime
from urllib.parse import urlparse

from . import claude_agent, tracker
from .config import DATA_DIR
from .dedupe import norm_org
from .store import Store

STORE = Store(DATA_DIR / "recruiters.json")
MODEL = os.environ.get("RECRUITER_MODEL") or "sonnet"
STATUSES = ["", "To contact", "Contacted", "In touch", "Not useful"]
FIELDS = {"name": 120, "website": 300, "specialism": 300, "countries": 200, "notes": 2000, "status": 30,
          "last_contact": 10, "next_follow_up": 10, "source_url": 300, "why": 400}
DATES = ("last_contact", "next_follow_up")
SN = {"type": ["string", "null"]}
SCHEMA = {"type": "object", "properties": {"recruiters": {"type": "array", "items": {"type": "object", "properties": {
    "name": {"type": "string"}, "website": SN, "specialism": SN, "countries": SN, "why": SN, "source_url": SN,
    "consultants": {"type": "array", "items": {"type": "object", "properties": {
        "name": {"type": "string"}, "role": SN, "linkedin_url": SN, "source_url": SN}, "required": ["name"]}}},
    "required": ["name"]}}}, "required": ["recruiters"]}


def _url(u):
    u = str(u or "").strip()
    return u if re.match(r"^https?://[^\s/]+\.[^\s]+", u, re.I) else ""


def _domain(u):
    try:
        return (urlparse(u).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def _key(r):
    return norm_org(r.get("name") or ""), _domain(r.get("website") or "")


def _consultants(lst, need_source):
    out = []
    for c in lst or []:
        if not isinstance(c, dict) or not str(c.get("name") or "").strip():
            continue
        src = _url(c.get("source_url"))
        if need_source and not src:
            continue
        li = _url(c.get("linkedin_url") or c.get("linkedin"))
        if li and "linkedin.com" not in _domain(li):
            li = ""
        out.append({"name": str(c["name"]).strip()[:120], "role": str(c.get("role") or "").strip()[:120],
                    "linkedin": li, "email": str(c.get("email") or "").strip()[:160], "source_url": src})
    return out[:8]


def _clean(patch: dict) -> dict:
    out = {}
    for k, n in FIELDS.items():
        if k in patch:
            v = str(patch[k] or "").strip()[:n]
            if k in DATES and v and not re.match(r"^\d{4}-\d{2}-\d{2}$", v):
                raise ValueError(f"{k} must be a date like 2026-12-31")
            if k in ("website", "source_url") and v:
                if not re.match(r"^https?://", v, re.I):
                    v = "https://" + v
                if not _url(v):
                    raise ValueError(f"{k} is not a web address")
            if k == "status" and v not in STATUSES:
                raise ValueError("unknown status")
            out[k] = v
    if "job_ids" in patch:
        ids = {r["id"] for r in tracker.load() if r["type"] == "job"}
        out["job_ids"] = [str(j) for j in patch["job_ids"] or [] if str(j) in ids][:50]
    if "consultants" in patch:
        out["consultants"] = _consultants(patch["consultants"], need_source=False)
    return out


def state() -> dict:
    d = STORE.load()
    return {"running": d.get("running") or "", "last": d.get("last"), "items": d.get("items") or []}


def _insert(d, row) -> bool:
    items = d.setdefault("items", [])
    n, dom = _key(row)
    if any((n and _key(x)[0] == n) or (dom and _key(x)[1] == dom) for x in items):
        return False
    row["id"] = max([x["id"] for x in items] or [0]) + 1
    items.append(row)
    return True


def add(data: dict) -> dict:
    row = {k: "" for k in FIELDS} | {"consultants": [], "job_ids": []} | _clean(data)
    if not row["name"]:
        raise ValueError("a name is required")
    row.update(how="manual", added=date.today().isoformat())
    if not STORE.change(lambda d: _insert(d, row)):
        raise ValueError(f"{row['name']} is already in your recruiter list")
    return row


def update(rid: int, patch: dict):
    p = _clean(patch)
    if "name" in p and not p["name"]:
        raise ValueError("a name is required")
    def go(d):
        r = next((x for x in d.get("items") or [] if x["id"] == rid), None)
        if r is not None:
            r.update(p)
        return r
    return STORE.change(go)


def delete(rid: int) -> bool:
    def go(d):
        items = d.get("items") or []
        n = len(items)
        d["items"] = [x for x in items if x["id"] != rid]
        return len(d["items"]) < n
    return STORE.change(go)


# ---------------------------------------------------------------- agent
def find_async(countries: str, focus: str = "") -> bool:
    """Start one recruiter-finder run; False if one is already running."""
    started = STORE.change(lambda d: False if d.get("running") else d.__setitem__("running", datetime.now().strftime("%Y-%m-%d %H:%M")) or True)
    if started:
        threading.Thread(target=_find, args=(countries.strip()[:200] or "Germany", focus.strip()[:300]), daemon=True).start()
    return started


def _find(countries, focus):
    last = {"countries": countries, "focus": focus, "finished": None, "added": 0, "found": 0, "dropped": 0}
    try:
        have = [x["name"] for x in state()["items"]]
        prompt = ("COUNTRIES: " + countries + "\n"
                  "ROLES THE USER WANTS: VC (analyst / associate), private equity, family office investment roles, "
                  "FP&A and finance roles at startups and scale-ups." + (f"\nFOCUS: {focus}" if focus else "") +
                  "\nALREADY IN THE LIST (skip these): " + json.dumps(have[:200], ensure_ascii=False) +
                  "\n\nReturn only the JSON.")
        data, cost = claude_agent.run("recruiter-finder", prompt, SCHEMA, MODEL, tools=("WebSearch", "WebFetch"),
                                      timeout=15 * 60)
        found = data.get("recruiters") or []
        today = date.today().isoformat()
        rows = []
        for r in found:
            web, src = _url(r.get("website")), _url(r.get("source_url"))
            if not str(r.get("name") or "").strip() or not (web or src):
                last["dropped"] += 1
                continue
            rows.append({"name": str(r["name"]).strip()[:120], "website": web, "source_url": src or web,
                         "specialism": str(r.get("specialism") or "")[:300], "countries": str(r.get("countries") or countries)[:200],
                         "why": str(r.get("why") or "")[:400], "consultants": _consultants(r.get("consultants"), need_source=True),
                         "job_ids": [], "status": "", "last_contact": "", "next_follow_up": "", "notes": "",
                         "how": "agent", "added": today})
        def save(d):
            last["added"] = sum(_insert(d, row) for row in rows)
        STORE.change(save)
        last.update(found=len(found), cost_usd=cost)
    except Exception as e:  # noqa: BLE001
        last["error"] = str(e)[:300]
    last["finished"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    STORE.change(lambda d: d.update(running="", last=last))
