"""Funds that just raised (app.fetchers.funds): kept in data/funds.json and added to the company watchlist, since a
firm with a fresh fund usually hires analysts / associates next. Free (RSS + careers-system detection only).

data/funds.json {"funds": {id: {manager, fund, amount_eur, announced, kind, city, country, website, title,
                 description, url, source, first_seen, watch}}, "last": {summary}}
id = first 12 hex of sha1(norm_org(manager) + "|" + announced[:7])

    python -m app.funds [--full]     # also run by daily.ps1 after each jobs search
"""
import argparse
import hashlib
import threading
from datetime import date, datetime, timedelta

from . import watchlist
from .config import DATA_DIR
from .dedupe import norm_org
from .store import Store

STORE = Store(DATA_DIR / "funds.json")
_running = threading.Lock()
WATCH_DAYS = 183  # funds announced within this window are added to the watchlist


def _id(f) -> str:
    return hashlib.sha1(f"{norm_org(f['manager'])}|{str(f.get('announced') or '')[:7]}".encode()).hexdigest()[:12]


def listing() -> list:
    d = STORE.load()
    rows = list((d.get("funds") or {}).values())
    return sorted(rows, key=lambda r: r.get("announced") or "", reverse=True)


def state() -> dict:
    d = STORE.load()
    return {"running": _running.locked(), "last": d.get("last"), "funds": listing()}


def refresh(full=None, log=print) -> dict:
    from .fetchers import funds as FF, jobs as J
    if not _running.acquire(blocking=False):
        return {"error": "already running"}
    try:
        d = STORE.load()
        known = d.get("funds") or {}
        full = (not known) if full is None else full
        res = FF.fetch(full=full)
        today = date.today().isoformat()
        new = []
        for f in res["items"]:
            fid = _id(f)
            if fid in known:
                known[fid].update({k: v for k, v in f.items() if v not in ("", None)})
                continue
            f.update(id=fid, first_seen=today, watch="")
            known[fid] = f
            new.append(f)
        # watchlist: recent funds with a website, not already watched / built in
        built = {norm_org(c["name"]) for c in J.FIRMS + J.COMPANIES}
        watched = {norm_org(w["name"]) for w in watchlist.all_rows()}
        cutoff = (date.today() - timedelta(days=WATCH_DAYS)).isoformat()
        watched_now = []
        for f in known.values():
            k = norm_org(f["manager"])
            if f.get("watch") or not f.get("website") or (f.get("announced") or "") < cutoff:
                continue
            if k in built or k in watched:
                f["watch"] = "built-in" if k in built else "watching"
                continue
            try:
                row = watchlist.add(f["manager"], f["website"], f.get("kind") or "VC",
                                    auto=f"new fund: {f.get('fund') or 'fund'} {f.get('announced')}")
                f["watch"] = "added (" + ("free careers system" if row.get("ats") else "agent-checked") + ")"
                watched_now.append(f["manager"])
                watched.add(k)
            except ValueError as e:
                f["watch"] = str(e)[:60]
            except Exception as e:  # noqa: BLE001 - detection network errors
                f["watch"] = ""
                log(f"funds: could not add {f['manager']}: {e}")
        summary = {"finished": datetime.now().strftime("%Y-%m-%d %H:%M"), "read": res["raw"], "found": len(res["items"]),
                   "new": len(new), "new_names": [f["manager"] for f in new], "watchlisted": watched_now,
                   "warnings": res["warnings"][:5], "full": bool(full)}
        def save(x):
            x["funds"] = known
            x["last"] = summary
        STORE.change(save)
        log(f"funds: read {res['raw']} articles, {len(res['items'])} fund stories, {len(new)} new"
            + (f" ({', '.join(summary['new_names'])})" if new else "") + f"; added to watchlist: {len(watched_now)}")
        return summary
    finally:
        _running.release()


def refresh_async() -> bool:
    if _running.locked():
        return False
    threading.Thread(target=refresh, daemon=True).start()
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.funds")
    ap.add_argument("--full", action="store_true", help="read more pages of every feed (first run does this anyway)")
    a = ap.parse_args(argv)
    refresh(full=True if a.full else None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
