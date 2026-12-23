"""Company watchlist: firms whose careers pages are checked on every jobs search (data/watchlist.json).

When a firm is added, its website is scanned for its applicant-tracking system (Greenhouse, Lever, Ashby,
Personio, Recruitee, SmartRecruiters, Workable, Teamtailor, Workday, Pinpoint, BambooHR, Breezy). A detected
board is read by the free Python fetcher (app.fetchers.jobs). Firms without a detectable board are checked by
the watchlist-scout agent instead.
"""
import json
import os
import re
import threading
from datetime import datetime
from urllib.parse import urljoin, urlparse

from .config import DATA_DIR

FILE = DATA_DIR / "watchlist.json"
KINDS = ["VC", "PE", "Family Office", "Startup", "Scale-up"]
_lock = threading.RLock()

_ATS = [
    ("greenhouse", re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=)?([A-Za-z0-9_-]+)", re.I)),
    ("lever", re.compile(r"jobs\.(eu\.)?lever\.co/([A-Za-z0-9_.-]+)", re.I)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)", re.I)),
    ("personio", re.compile(r"([a-z0-9-]+)\.jobs\.personio\.(de|com)", re.I)),
    ("recruitee", re.compile(r"([a-z0-9-]+)\.recruitee\.com", re.I)),
    ("smartrecruiters", re.compile(r"(?:careers|jobs)\.smartrecruiters\.com/([A-Za-z0-9_-]+)", re.I)),
    ("workable", re.compile(r"apply\.workable\.com/([a-z0-9_-]+)", re.I)),
    ("rss", re.compile(r"([a-z0-9-]+)\.teamtailor\.com", re.I)),
    ("workday", re.compile(r"([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)", re.I)),
    ("pinpoint", re.compile(r"([a-z0-9-]+)\.pinpointhq\.com", re.I)),
    ("bamboohr", re.compile(r"([a-z0-9-]+)\.bamboohr\.com", re.I)),
    ("breezy", re.compile(r"([a-z0-9-]+)\.breezy\.hr", re.I)),
]
_BAD_IDS = {"embed", "js", "api", "www", "app", "jobs", "careers", "static", "assets", "cdn", "boards", "job-boards",
            "tt", "careers-analytics", "j", "widget", "scripts"}  # script / tracking hosts, not company boards
_CAREER_LINK = re.compile(r"""href=["']([^"'#]+)["'][^>]*>[^<]{0,60}?\b(careers?|jobs|join us|join the team|work with us|"""
                          r"""open positions|vacancies|karriere|stellen|we.?re hiring)\b""", re.I)


def _load() -> list:
    try:
        d = json.loads(FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, list) else []
    except (OSError, ValueError):
        return []


def _save(rows) -> None:
    tmp = FILE.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, FILE)


def all_rows() -> list:
    with _lock:
        return _load()


def detect_in(text: str):
    """ATS config dict for the jobs fetcher, or None."""
    for ats, rx in _ATS:
        for m in rx.finditer(text or ""):
            if ats == "lever":
                ident = m.group(2)
                if ident.lower() in _BAD_IDS:
                    continue
                return {"ats": "lever", "id": ident, **({"host": "api.eu.lever.co"} if m.group(1) else {})}
            if ats == "workday":
                return {"ats": "workday", "host": f"{m.group(1)}.{m.group(2)}.myworkdayjobs.com", "tenant": m.group(1),
                        "site": m.group(3)}
            if ats == "personio":
                return {"ats": "personio", "id": m.group(1), **({"domain": "com"} if m.group(2) == "com" else {})}
            if ats == "rss":
                if m.group(1).lower() in _BAD_IDS:
                    continue
                return {"ats": "rss", "url": f"https://{m.group(1)}.teamtailor.com/jobs.rss"}
            ident = m.group(1)
            if ident.lower() in _BAD_IDS:
                continue
            return {"ats": ats, "id": ident}
    return None


def detect(website: str, careers_url: str = ""):
    """Scan the careers URL, the website and its careers links. Returns (ats dict or None, careers page URL)."""
    from .fetchers.http import get_text
    site = website.strip()
    if site and not site.startswith("http"):
        site = "https://" + site
    tried, queue = set(), [u for u in (careers_url, site) if u]
    root = f"{urlparse(site).scheme}://{urlparse(site).netloc}" if site else ""
    queue += [root + p for p in ("/careers", "/jobs", "/career", "/join-us", "/karriere")] if root else []
    found_page = careers_url or ""
    while queue and len(tried) < 9:
        u = queue.pop(0)
        if u in tried:
            continue
        tried.add(u)
        hit = detect_in(u)
        if hit:
            return hit, u
        try:
            html = get_text(u)
        except Exception:  # noqa: BLE001
            continue
        hit = detect_in(html)
        if hit:
            return hit, u
        if not found_page and re.search(r"careers|jobs|karriere|join", u, re.I):
            found_page = u
        for m in _CAREER_LINK.finditer(html[:400000]):
            nxt = urljoin(u, m.group(1))
            if nxt.startswith("http") and nxt not in tried and len(queue) < 12:
                queue.insert(0, nxt)
                found_page = found_page or nxt
    return None, found_page


def add(name: str, website: str, kind: str, careers_url: str = "", ats=None, auto: str = "", detect_ats=True) -> dict:
    """ats: an already-detected careers system (skips detection). auto: why it was added automatically ('' = by hand).
    detect_ats=False: add without looking for a careers system (it is then checked by the watchlist-scout agent)."""
    name, website = (name or "").strip(), (website or "").strip()
    if not name or not (website or careers_url or ats):
        raise ValueError("Give the firm's name and its website (or careers page).")
    kind = kind if kind in KINDS else "Scale-up"
    page = careers_url
    if not ats and detect_ats:
        ats, page = detect(website, careers_url)
    with _lock:
        rows = _load()
        if any(r["name"].lower() == name.lower() for r in rows):
            raise ValueError(f"{name} is already on your watchlist.")
        row = {"id": max((r["id"] for r in rows), default=0) + 1, "name": name, "website": website, "kind": kind,
               "careers_url": page or careers_url, "ats": ats, "added": datetime.now().strftime("%Y-%m-%d"),
               "check": "free fetcher" if ats else "agent (no known careers system found)"}
        if auto:
            row["auto"] = auto
        rows.append(row)
        _save(rows)
        return row


def remove(wid: int) -> bool:
    with _lock:
        rows = _load()
        keep = [r for r in rows if r["id"] != wid]
        if len(keep) == len(rows):
            return False
        _save(keep)
        return True


def fetcher_entries() -> list:
    """Entries for app.fetchers.jobs: ATS dict + name + firm category or company stage."""
    out = []
    for r in _load():
        if not r.get("ats"):
            continue
        e = dict(r["ats"], name=r["name"])
        if r["kind"] in ("VC", "PE", "Family Office"):
            e.update(cat=r["kind"], kind="firm")
        else:
            e.update(stage="startup" if r["kind"] == "Startup" else "scale-up", kind="company")
        out.append(e)
    return out


def agent_entries() -> list:
    return [{"name": r["name"], "kind": r["kind"], "website": r["website"], "careers_url": r.get("careers_url") or ""}
            for r in _load() if not r.get("ats")]


AGENT_BATCH = 25  # firms the watchlist-scout checks per jobs search (in turns: least recently checked first)


def agent_batch(n: int = AGENT_BATCH, path=None) -> list:
    """Pick the n watchlist firms without a careers system that were checked longest ago (never-checked first, firms
    you added by hand before automatic ones), stamp them as checked today and write them to `path` for the scout."""
    with _lock:
        rows = _load()
        todo = [r for r in rows if not r.get("ats")]
        todo.sort(key=lambda r: (r.get("agent_checked") or "", bool(r.get("auto")), r["id"]))
        pick = todo[:max(0, n)]
        today = datetime.now().strftime("%Y-%m-%d")
        ids = {r["id"] for r in pick}
        for r in rows:
            if r["id"] in ids:
                r["agent_checked"] = today
        _save(rows)
    batch = [{"name": r["name"], "kind": r["kind"], "website": r["website"], "careers_url": r.get("careers_url") or ""}
             for r in pick]
    if path:
        from pathlib import Path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(batch, ensure_ascii=False, indent=1), encoding="utf-8")
    return batch


if __name__ == "__main__":  # python -m app.watchlist --agent-batch 25 --out data/logs/watchlist-agent-batch.json
    import argparse
    ap = argparse.ArgumentParser(prog="python -m app.watchlist")
    ap.add_argument("--agent-batch", type=int, default=AGENT_BATCH)
    ap.add_argument("--out", default=str(DATA_DIR / "logs" / "watchlist-agent-batch.json"))
    a = ap.parse_args()
    print(len(agent_batch(a.agent_batch, a.out)))
