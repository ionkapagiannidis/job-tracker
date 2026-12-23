"""Startups -> job leads: recently funded startups often hire finance people next.

For each chosen startup (default: the ones you watch, plus every round announced in the last 6 months):
1. Find its careers system from the website (free, watchlist.detect).
2. Careers system found: read the board with the free fetcher and keep finance / FP&A roles (same filters as
   the jobs search).
3. Only a careers page found: the startup-careers-checker agent (Sonnet + WebFetch, 10 startups per call)
   reads those pages and lists finance roles; they pass the same filters.
Roles found are added to the Jobs list (source "startup lead: <name>"), and the startup is added to the
company watchlist so its careers page is checked on every jobs search from then on.

State: data/leads.json {"running": "<started>"|"", "last": {...summary}, "startups": {startup_id: {...}}}
"""
import json
import os
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

from . import claude_agent, startups, tracker, watchlist
from .config import DATA_DIR
from .dedupe import norm_org
from .store import Store

STORE = Store(DATA_DIR / "leads.json")
MODEL = os.environ.get("LEADS_MODEL") or "sonnet"
MAX_STARTUPS = 40
BATCH = 10
SN = {"type": ["string", "null"]}
SCHEMA = {"type": "object", "properties": {"results": {"type": "array", "items": {"type": "object", "properties": {
    "id": {"type": "string"}, "careers_url": SN, "page_read": {"type": "boolean"},
    "roles": {"type": "array", "items": {"type": "object", "properties": {
        "title": {"type": "string"}, "url": {"type": "string"}, "location": SN}, "required": ["title", "url"]}}},
    "required": ["id", "roles"]}}}, "required": ["results"]}


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def state() -> dict:
    d = STORE.load()
    run = d.get("running") or ""
    try:
        if run and time.time() - datetime.strptime(run, "%Y-%m-%d %H:%M").timestamp() > 60 * 60:
            run = ""
    except ValueError:
        run = ""
    return {"running": bool(run), "last": d.get("last"), "startups": d.get("startups") or {}}


def default_ids() -> list:
    cutoff = (date.today() - timedelta(days=183)).isoformat()
    rows = [r for r in startups.load() if r.get("website")]
    pick = [r for r in rows if startups_watched(r) or (r.get("announced") or "") >= cutoff]
    pick.sort(key=lambda r: r.get("announced") or "", reverse=True)  # newest rounds first
    pick.sort(key=lambda r: not startups_watched(r))                  # watched ones first (stable)
    return [r["id"] for r in pick][:MAX_STARTUPS]


def startups_watched(r) -> bool:
    return str(r.get("watch") or "").lower() in ("x", "true", "1", "yes")


def _stage(r):
    return "scale-up" if (r.get("round") or "").lower().startswith("series b") else "startup"


def _board_roles(r, ats):
    """Finance roles from a detected careers system (free). Returns tracker items."""
    from .fetchers import jobs as J
    res = J._company_source(dict(ats, name=r["company"], stage=_stage(r)))()
    for it in res["items"]:
        it["source"] = f"startup lead: {r['company']}"
    return res["items"]


def _agent_roles(batch, log):
    """batch: [(startup row, careers_url)]. Returns {startup id: (items, careers_url)}."""
    from .fetchers import jobs as J, filters as F
    payload = [{"id": r["id"], "company": r["company"], "website": r.get("website"), "careers_url": url or None}
               for r, url in batch]
    data, cost = claude_agent.run("startup-careers-checker", "Check these startups' careers pages for finance roles:\n" +
                                  json.dumps(payload, ensure_ascii=False, indent=1) + "\n\nReturn only the JSON.",
                                  SCHEMA, MODEL, tools=("WebFetch",), timeout=15 * 60)
    log(f"startup-careers-checker: {len(batch)} startups (${cost:.2f})")
    by_id = {r["id"]: r for r, _ in batch}
    page_of = {r["id"]: url for r, url in batch}
    out, today, dropped = {}, F.berlin_today(), Counter()
    for x in data.get("results") or []:
        r = by_id.get(x.get("id"))
        if not r:
            continue
        items = []
        for role in x.get("roles") or []:
            raw = J._raw(role.get("title"), role.get("location") or "", role.get("url"))
            it = J.normalise_finance(raw, r["company"], f"startup lead: {r['company']}", today, dropped, _stage(r))
            if it:
                items.append(it)
        out[r["id"]] = (items, x.get("careers_url") or page_of.get(r["id"]) or "")
    return out, cost


def run(ids=None, use_agent=True, log=print) -> dict:
    rows = {r["id"]: r for r in startups.load()}
    ids = [i for i in (ids or default_ids()) if i in rows and rows[i].get("website")][:MAX_STARTUPS]
    STORE.change(lambda d: d.__setitem__("running", _now()))
    wl = {norm_org(w["name"]): w for w in watchlist.all_rows()}
    results, found_items, cost = {}, [], 0.0
    try:
        def detect(sid):
            r = rows[sid]
            w = wl.get(norm_org(r["company"]))
            if w:
                return sid, w.get("ats"), w.get("careers_url") or ""
            try:
                ats, page = watchlist.detect(r["website"])
            except Exception:  # noqa: BLE001
                ats, page = None, ""
            return sid, ats, page
        with ThreadPoolExecutor(max_workers=6) as ex:
            detected = list(ex.map(detect, ids))
        need_agent = []
        for sid, ats, page in detected:
            r = rows[sid]
            res = {"company": r["company"], "checked": _now(), "ats": (ats or {}).get("ats"), "careers_url": page,
                   "roles": [], "how": "free careers-system read" if ats else ""}
            if ats:
                try:
                    items = _board_roles(r, ats)
                    res["roles"] = [{"title": i["title"], "url": i["url"]} for i in items]
                    found_items += items
                except Exception as e:  # noqa: BLE001
                    res["error"] = str(e)[:200]
            elif use_agent:
                need_agent.append((r, page))
                res["how"] = "agent"
            else:
                res["how"] = "skipped (no careers system found; agent off)"
            results[sid] = res
        for k in range(0, len(need_agent), BATCH):
            batch = need_agent[k:k + BATCH]
            try:
                got, c = _agent_roles(batch, log)
                cost += c
            except Exception as e:  # noqa: BLE001
                for r, _ in batch:
                    results[r["id"]]["error"] = "agent failed: " + str(e)[:160]
                continue
            for sid, (items, page) in got.items():
                results[sid]["roles"] = [{"title": i["title"], "url": i["url"]} for i in items]
                results[sid]["careers_url"] = results[sid]["careers_url"] or page
                found_items += items
        _, added = tracker.merge(found_items) if found_items else (None, [])
        added_ids = {a["url"] for a in added}
        watched = 0
        for sid, res in results.items():
            res["added"] = sum(1 for x in res["roles"] if x["url"] in added_ids)
            if res["roles"] and norm_org(res["company"]) not in wl:
                r = rows[sid]
                try:
                    watchlist.add(r["company"], r["website"], "Scale-up" if _stage(r) == "scale-up" else "Startup",
                                  res.get("careers_url") or "")
                    res["watchlisted"] = True
                    watched += 1
                except ValueError:
                    pass
        summary = {"finished": _now(), "startups": len(ids), "with_roles": sum(1 for r in results.values() if r["roles"]),
                   "roles": len(found_items), "added": len(added), "watchlisted": watched, "cost_usd": round(cost, 3),
                   "agent_checked": len(need_agent)}
        def save(d):
            d.setdefault("startups", {}).update(results)
            d["last"] = summary
        STORE.change(save)
        log(f"startup leads: {summary}")
        return summary
    finally:
        STORE.change(lambda d: d.__setitem__("running", ""))


def run_async(ids=None, use_agent=True) -> int:
    if state()["running"]:
        return -1
    rows = {r["id"]: r for r in startups.load()}
    n = len([i for i in (ids or default_ids()) if i in rows and rows[i].get("website")][:MAX_STARTUPS])
    if n:
        STORE.change(lambda d: d.__setitem__("running", _now()))
        threading.Thread(target=run, args=(ids, use_agent), daemon=True).start()
    return n
