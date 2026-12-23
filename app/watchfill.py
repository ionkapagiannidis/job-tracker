"""Fill the company watchlist automatically (free: no agent, only HTTP).

Candidates:
* firms of jobs you track (a status set, or ticked "applied"),
* startups with a round announced in the last 6 months (data/startups.csv, with a website),
* firms you wrote notes for on their firm page (data/firms.json).
A candidate is added only when its careers system (Greenhouse, Lever, Ashby, Personio, ...) is found, so it is read
for free on every jobs search; firms without one are NOT added (they would cost an agent call on every run).
Firms already read by the built-in lists (app.fetchers.jobs FIRMS / COMPANIES) or already watched are skipped.

Each candidate's result is remembered in data/watchfill.json ({norm_org: {"checked", "result"}}); a firm with no
careers system found is tried again after RECHECK_DAYS.

    python -m app.watchfill            # fill now (also run by daily.ps1 after each jobs search)
"""
import argparse
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from urllib.parse import urlparse

from . import firms, startups, tracker, watchlist
from .config import DATA_DIR
from .dedupe import norm_org
from .store import Store

STORE = Store(DATA_DIR / "watchfill.json")
RECHECK_DAYS = 30
MAX_PER_RUN = 40
_running = threading.Lock()

# Hosts that are job boards / aggregators, not the hiring firm's own site
_BOARD = re.compile(r"(linkedin|indeed|glassdoor|stepstone|getro|efinancialcareers|venturecapitalcareers|arbeitnow|"
                    r"thehub\.io|welcometothejungle|jobteaser|englishjobs|iamexpat|berlinstartupjobs|michaelpage|"
                    r"arbeitsagentur|startup\.jobs|otta|workinstartups|consider\.com|portfoliojobs|careers\.atomico|"
                    r"jobs\.(earlybird|generalcatalyst|insightpartners|peak|summitpartners)|talent\.seedcamp)", re.I)
_SECTOR_KIND = {"VC": "VC", "PE": "PE", "Family Office": "Family Office", "FP&A Startup": "Startup",
                "Startup Finance": "Startup", "FP&A Scale-up": "Scale-up"}


def _key(cfg):
    if not cfg:
        return None
    if cfg.get("ats") == "rss":
        return ("rss", (cfg.get("url") or "").lower())
    if cfg.get("ats") == "workday":
        return ("workday", (cfg.get("host") or "").lower(), (cfg.get("site") or "").lower())
    return (cfg.get("ats"), str(cfg.get("id") or "").lower())


def _builtin():
    from .fetchers import jobs as J
    lst = J.FIRMS + J.COMPANIES
    return {_key(c) for c in lst}, {norm_org(c["name"]) for c in lst}


def candidates() -> list:
    """[{name, kind, website, ats_hint, why}] (not yet filtered against the watchlist)."""
    out, seen = [], set()

    def put(name, kind, website, why, ats_hint=None):
        k = norm_org(name)
        if not k or k in seen:
            return
        seen.add(k)
        out.append({"key": k, "name": name.strip(), "kind": kind, "website": website, "ats_hint": ats_hint, "why": why})

    jobs = [r for r in tracker.load() if r["type"] == "job" and r.get("organization")]
    by_org = {}
    for r in jobs:
        by_org.setdefault(norm_org(r["organization"]), []).append(r)

    def site_of(rows):
        """(ats from a job URL or None, firm website guessed from job URLs or '')"""
        ats, web = None, ""
        for r in rows:
            u = r.get("url") or ""
            ats = ats or watchlist.detect_in(u)
            host = urlparse(u).netloc.lower()
            if host and not web and not _BOARD.search(host) and not watchlist.detect_in(u):
                web = "https://" + re.sub(r"^(www|careers|jobs|career|karriere)\.", "", host)
        return ats, web

    # 1. firms of jobs you track
    for k, rows in by_org.items():
        if any(r.get("status") or tracker.is_ticked(r.get("applied")) for r in rows):
            ats, web = site_of(rows)
            kind = next((_SECTOR_KIND[r["category"]] for r in rows if r.get("category") in _SECTOR_KIND), "Scale-up")
            put(rows[0]["organization"], kind, web, "a job you track", ats)
    # 2. startups with a recent round
    cutoff = (date.today() - timedelta(days=183)).isoformat()
    for s in startups.load():
        if s.get("website") and (s.get("announced") or "") >= cutoff:
            kind = "Scale-up" if (s.get("round") or "").lower().startswith("series b") else "Startup"
            put(s["company"], kind, s["website"], f"{s.get('round') or 'recent'} round {s.get('announced')}")
    # 3. firms with notes on their firm page
    for k, f in firms.state().items():
        rows = by_org.get(norm_org(f.get("name") or k)) or []
        ats, web = site_of(rows)
        kind = next((_SECTOR_KIND[r["category"]] for r in rows if r.get("category") in _SECTOR_KIND), "Scale-up")
        if web or ats:
            put(f.get("name") or k, kind, web, "your firm page", ats)
    return out


def run(log=print, limit=MAX_PER_RUN) -> dict:
    if not _running.acquire(blocking=False):
        return {"error": "already running"}
    try:
        built_keys, built_names = _builtin()
        watched = {norm_org(w["name"]) for w in watchlist.all_rows()}
        memo = STORE.load()
        retry_before = (date.today() - timedelta(days=RECHECK_DAYS)).isoformat()
        todo = []
        for c in candidates():
            if c["key"] in watched or c["key"] in built_names:
                continue
            m = memo.get(c["key"])
            if m and (m.get("result") != "no careers system" or m.get("checked", "") > retry_before):
                continue
            if not (c["website"] or c["ats_hint"]):
                continue
            todo.append(c)
        todo = todo[:limit]

        def probe(c):
            if c["ats_hint"]:
                return c, c["ats_hint"], ""
            try:
                ats, page = watchlist.detect(c["website"])
            except Exception:  # noqa: BLE001
                ats, page = None, ""
            return c, ats, page

        with ThreadPoolExecutor(max_workers=6) as ex:
            results = list(ex.map(probe, todo))
        added, skipped = [], 0
        today = date.today().isoformat()
        for c, ats, page in results:
            if not ats:
                result = "no careers system"
            elif _key(ats) in built_keys:
                result = "already in the built-in lists"
            else:
                try:
                    watchlist.add(c["name"], c["website"], c["kind"], page, ats=ats, auto=c["why"])
                    added.append(c["name"])
                    result = "added"
                except ValueError as e:
                    result = str(e)[:80]
            if result != "added":
                skipped += 1
            memo[c["key"]] = {"name": c["name"], "checked": today, "result": result, "why": c["why"]}
        STORE.change(lambda d: d.update({k: v for k, v in memo.items() if k in {c["key"] for c, _, _ in results}}))
        summary = {"checked": len(results), "added": len(added), "names": added, "skipped": skipped,
                   "finished": datetime.now().strftime("%Y-%m-%d %H:%M")}
        STORE.change(lambda d: d.__setitem__("__last__", summary))
        log(f"watchlist auto-fill: checked {len(results)}, added {len(added)}" + (f" ({', '.join(added)})" if added else ""))
        return summary
    finally:
        _running.release()


def state() -> dict:
    return {"running": _running.locked(), "last": STORE.load().get("__last__")}


def run_async() -> bool:
    if _running.locked():
        return False
    threading.Thread(target=run, daemon=True).start()
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.watchfill")
    ap.add_argument("--limit", type=int, default=MAX_PER_RUN)
    run(limit=ap.parse_args(argv).limit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
