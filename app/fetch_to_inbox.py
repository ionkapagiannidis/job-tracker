"""Run the deterministic fetchers for one mode and drop the results into data/inbox/.

Usage:  python -m app.fetch_to_inbox [--mode jobs|events|startups] [--filters data/logs/<mode>-filters.json]

--filters: the search filters chosen in the UI (see app.sectors). Items that do not match are left out.
Event fetchers run for every chosen city (Meetup, Luma, Eventbrite, AllEvents; Berlin also has extra feeds).

Output: data/inbox/python-fetchers-<mode>-YYYY-MM-DD.json
        {"agent": "python-fetchers", "run_date", "mode", "notes", "items": [...]}

Every source runs in its own thread and is isolated: a failure is recorded in the notes and the
summary, never stops the others. Items are de-duplicated with app.dedupe.item_key (and by URL),
and items already in tracker.csv / startups.csv (same id or same dedupe key) are skipped.
"""
import argparse
import csv
import hashlib
import io
import json
import sys
import time
from datetime import date
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import config, sectors, sourcelist
from .dedupe import item_key, norm_org, canonical_round
from .fetchers import events, filters as F, jobs, startups

AGENT = "python-fetchers"
MODES = ("jobs", "events", "startups")
JOB_FIELDS = ["type", "category", "level", "title", "organization", "location", "city", "country", "languages",
              "date", "time", "deadline", "event_type", "cost", "url", "source"]
STARTUP_FIELDS = ["type", "company", "website", "city", "sector", "round", "amount_eur", "announced", "investors",
                  "description", "url", "source"]


def _read_csv(path):
    if not path.exists():
        return []
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as e:  # locked: don't skip anything, just say so
        print(f"  warning: could not read {path.name} ({e}); not skipping known items")
        return []
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return []
    header = [h.strip().lower() for h in rows[0]]
    return [{h: (r[i].strip() if i < len(r) else "") for i, h in enumerate(header)} for r in rows[1:] if any(c.strip() for c in r)]


def _url_id(url: str) -> str:
    """Same id the tracker derives from a URL (sha1 of the lower-cased URL, 12 hex chars)."""
    return hashlib.sha1((url or "").strip().lower().encode("utf-8")).hexdigest()[:12]


def _startup_id(item: dict) -> str:
    rnd = canonical_round(item.get("round")) or str(item.get("round") or "")
    return hashlib.sha1(f"{norm_org(item.get('company'))}|{rnd}".encode("utf-8")).hexdigest()[:12]


def known_ids_and_keys(mode: str):
    """ids, dedupe keys and URL keys already present in the configured DATA_DIR."""
    ids, keys, urls = set(), set(), set()
    if mode == "startups":
        for r in _read_csv(config.DATA_DIR / "startups.csv"):
            r = dict(r, type="startup")
            ids.add(r.get("id", ""))
            keys.add(item_key(r))
            if r.get("url"):
                urls.add(F.url_key(r["url"]))
    else:
        for r in _read_csv(config.DATA_DIR / "tracker.csv"):
            ids.add(r.get("id", ""))
            if r.get("title"):
                keys.add(item_key(r))
            if r.get("url"):
                urls.add(F.url_key(r["url"]))
    ids.discard("")
    return ids, keys, urls


def _run(name, fn):
    t0 = time.time()
    try:
        res = fn()
        res["ok"] = True
    except Exception as e:
        res = {"ok": False, "items": [], "raw": 0, "dropped": {}, "error": f"{type(e).__name__}: {e}"}
    res["secs"] = round(time.time() - t0, 1)
    return name, res


def _sources(mode: str, cities=None, picked=None):
    if mode == "events":
        return events.sources(cities, picked)
    if mode == "startups":
        return startups.sources(cities)
    return jobs.sources(picked)


def _clean_item(it: dict, mode: str) -> dict:
    if mode == "startups":
        out = {f: ("" if it.get(f) is None else it.get(f)) for f in STARTUP_FIELDS}
        return {k: (v if k == "amount_eur" else str(v)) for k, v in out.items()}  # amount_eur: number or ''
    return {f: str(it.get(f) or "") for f in JOB_FIELDS}


def collect(mode: str, cities=None, picked=None):
    srcs = _sources(mode, cities, picked)
    results = {}
    with ThreadPoolExecutor(max_workers=12) as pool:
        futs = [pool.submit(_run, n, fn) for n, fn in srcs]
        for fut in as_completed(futs):
            name, res = fut.result()
            results[name] = res
    return srcs, results


def dedupe(all_items, mode: str, known):
    ids, keys, urls = known
    # events: earliest first so a recurring series keeps its next date
    if mode == "events":
        all_items = sorted(all_items, key=lambda x: (x.get("date") or "9999", x.get("title") or ""))
    seen_keys, seen_urls, series = set(), set(), set()
    out, dup, skipped = [], 0, 0
    for it in all_items:
        k = item_key(it)
        u = F.url_key(it.get("url") or "")
        sid = _startup_id(it) if mode == "startups" else _url_id(it.get("url") or "")
        if k in seen_keys or (u and u in seen_urls):
            dup += 1
            continue
        if mode == "events":  # same series on another date
            s = F.event_series_key(it.get("title"))
            if s and s in series:
                dup += 1
                continue
            series.add(s)
        seen_keys.add(k)
        if u:
            seen_urls.add(u)
        if sid in ids or k in keys or (u and u in urls):
            skipped += 1
            continue
        out.append(it)
    return out, dup, skipped


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--mode", choices=MODES, default="jobs")
    ap.add_argument("--filters", default="")
    args = ap.parse_args(argv)
    mode = args.mode
    flt = sectors.load_filters(args.filters)
    if mode == "jobs" and flt.get("levels"):
        F.ALLOWED_LEVELS = set(flt["levels"])
    if mode == "events" and flt.get("date_to"):
        try:
            days = (date.fromisoformat(flt["date_to"]) - date.fromisoformat(F.berlin_today())).days
            F.EVENT_HORIZON_DAYS = max(1, min(days, 365))
        except ValueError:
            pass
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    run_date = F.berlin_today()
    cities = [str(c).strip() for c in flt.get("cities") or [] if str(c).strip()]
    picked = sourcelist.picked(flt, mode) if mode in ("jobs", "events") else None
    srcs, results = collect(mode, cities or None, picked)
    all_items = [it for name, _ in srcs for it in results[name]["items"]]
    deduped, n_dup, n_known = dedupe(all_items, mode, known_ids_and_keys(mode))
    items = [_clean_item(it, mode) for it in deduped]
    n_filtered = 0
    if flt and mode in ("jobs", "events"):
        match = sectors.job_matches if mode == "jobs" else sectors.event_matches
        kept = [it for it in items if match(it, flt)]
        n_filtered, items = len(items) - len(kept), kept

    # ---- summary / notes
    lines, failed = [], []
    for name, _ in srcs:
        r = results[name]
        if r["ok"]:
            drop = ", ".join(f"{k} {v}" for k, v in sorted(r["dropped"].items(), key=lambda kv: -kv[1]))
            line = f"{name}: {len(r['items'])} kept / {r['raw']} raw ({r['secs']}s)" + (f" [dropped: {drop}]" if drop else "")
            if r.get("warning"):
                line += f" WARNING: {r['warning']}"
        else:
            line = f"{name}: FAILED ({r['secs']}s) {r['error']}"
            failed.append(name)
        lines.append(line)
    if mode == "jobs":
        from collections import Counter
        cats = Counter(i["category"] for i in items)
        what = "jobs (" + ", ".join(f"{k} {v}" for k, v in sorted(cats.items())) + ")" if items else "jobs"
    else:
        what = mode
    efc_note = "" if mode != "jobs" or jobs.efc_enabled() else " eFinancialCareers off (EFC_ENABLED!=1)."
    head = (f"{len(items)} new {what} from {len(srcs)} sources; {n_dup} duplicates removed, "
            f"{n_known} already in {'startups.csv' if mode == 'startups' else 'tracker.csv'}; "
            f"{len(failed)} source(s) failed" + (f": {', '.join(failed)}" if failed else "") + "." + efc_note
            + (f" {n_filtered} left out by your search filters." if n_filtered else "")
            + (f" Cities: {', '.join(cities) or 'Berlin'}." if mode in ("events", "startups") else ""))
    if mode == "startups" and not items:
        head += (" No new rounds found by the RSS parsers (precision-first: round type and HQ city must "
                 "be stated); the startups-scout agents cover this mode.")
    notes = head + "\n" + "\n".join(lines)

    out = {"agent": AGENT, "run_date": run_date, "mode": mode, "notes": notes, "items": items}
    config.INBOX_DIR.mkdir(parents=True, exist_ok=True)
    path = config.INBOX_DIR / f"{AGENT}-{mode}-{run_date}.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)

    print("\n".join(lines))
    print(head)
    print(f"Wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
