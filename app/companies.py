"""Companies tab: every organisation from your jobs plus your watchlist, and 'Find people' per company
(company-people-finder agent, Sonnet, on demand). People are stored in data/companies.json, keyed by norm_org(name)."""
import json
import os
import threading
from datetime import datetime
from urllib.parse import urlparse

from . import claude_agent, fitscore, tracker, watchlist
from .config import DATA_DIR
from .dedupe import norm_org

FILE = DATA_DIR / "companies.json"
MODEL = os.environ.get("PEOPLE_MODEL") or "sonnet"
_lock = threading.RLock()
SN = {"type": ["string", "null"]}
SCHEMA = {"type": "object", "properties": {
    "people": {"type": "array", "items": {"type": "object", "properties": {
        "name": {"type": "string"}, "role": SN, "team": SN, "why": SN, "linkedin_url": SN, "email_guess": SN,
        "email_confidence": {"type": ["string", "null"], "enum": ["pattern_seen", "published", None]},
        "source_url": SN}, "required": ["name"]}},
    "email_pattern": SN, "careers_email": SN, "approach": SN}, "required": ["people"]}
_KIND = {"VC": "VC", "PE": "PE", "Family Office": "Family Office", "FP&A Startup": "Startup",
         "Startup Finance": "Startup", "FP&A Scale-up": "Scale-up"}


def _load() -> dict:
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _set(key, value) -> None:
    with _lock:
        d = _load()
        d[key] = value
        tmp = FILE.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, FILE)


def listing() -> list:
    people = _load()
    fit = fitscore._load()["scores"]
    wl = {norm_org(w["name"]): w for w in watchlist.all_rows()}
    comps = {}
    for r in tracker.load():
        if r["type"] != "job" or not r["organization"]:
            continue
        k = norm_org(r["organization"])
        c = comps.setdefault(k, {"key": k, "name": r["organization"], "jobs": [], "sectors": set(), "cities": set()})
        c["jobs"].append({"id": r["id"], "title": r["title"], "level": r["level"], "url": r["url"], "status": r["status"],
                          "fit": (fit.get(r["id"]) or {}).get("score")})
        c["sectors"].add(r["category"])
        if r.get("city"):
            c["cities"].add(r["city"])
    for k, w in wl.items():
        comps.setdefault(k, {"key": k, "name": w["name"], "jobs": [], "sectors": set(), "cities": set()})
    out = []
    for k, c in comps.items():
        w = wl.get(k)
        fits = [j["fit"] for j in c["jobs"] if j["fit"] is not None]
        kind = w["kind"] if w else next((_KIND[s] for s in c["sectors"] if s in _KIND), "")
        out.append({"key": k, "name": c["name"], "kind": kind, "jobs": c["jobs"], "open_jobs": len(c["jobs"]),
                    "best_fit": max(fits) if fits else None, "sectors": sorted(c["sectors"]), "cities": sorted(c["cities"]),
                    "watch": ({"id": w["id"], "careers_url": w.get("careers_url"), "check": w.get("check"),
                               "website": w.get("website"), "auto": w.get("auto") or ""} if w else None),
                    "people": people.get(k)})
    return sorted(out, key=lambda c: (-(c["best_fit"] or -1), -c["open_jobs"], c["name"].lower()))


def _run(c):
    try:
        website = (c.get("watch") or {}).get("website") or ""
        if not website:
            hosts = {urlparse(j["url"]).netloc for j in c["jobs"] if j.get("url")}
            website = next((h for h in hosts if not any(x in h for x in ("greenhouse", "lever", "ashby", "workday",
                            "personio", "recruitee", "linkedin", "workable", "teamtailor", "smartrecruiters"))), "")
        info = {"company": c["name"], "website": website, "kind": c["kind"], "cities": c["cities"],
                "open_roles": [f"{j['title']} ({j['level'] or '?'})" for j in c["jobs"]][:10]}
        data, cost = claude_agent.run("company-people-finder", "Find the people worth speaking to:\n" +
                                      json.dumps(info, ensure_ascii=False) + "\n\nReturn only the JSON.",
                                      SCHEMA, MODEL, tools=("WebSearch", "WebFetch"), timeout=15 * 60)
        _set(c["key"], {"status": "done", "people": data.get("people") or [], "email_pattern": data.get("email_pattern"),
                        "careers_email": data.get("careers_email"), "approach": data.get("approach"), "cost_usd": cost,
                        "searched": datetime.now().strftime("%Y-%m-%d %H:%M")})
    except Exception as e:  # noqa: BLE001
        _set(c["key"], {"status": "failed", "error": str(e)[:300], "people": [],
                        "searched": datetime.now().strftime("%Y-%m-%d %H:%M")})


def find_people_async(key: str) -> bool:
    c = next((x for x in listing() if x["key"] == key), None)
    if c is None:
        return False
    if (c.get("people") or {}).get("status") == "running":
        return True
    _set(key, {"status": "running", "people": [], "searched": datetime.now().strftime("%Y-%m-%d %H:%M")})
    threading.Thread(target=_run, args=(c,), daemon=True).start()
    return True
