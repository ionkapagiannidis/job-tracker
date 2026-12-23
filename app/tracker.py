"""Tracker storage: data/tracker.csv (UTF-8 with BOM, CRLF) that you can open/edit in Excel.

The merge refreshes listing fields of known rows and appends new ones; it NEVER overwrites the
user columns (applied, status, notes) and never adds a second row for the same item: an
incoming item is the same row when its id (from its URL) OR its dedupe key (app.dedupe) matches.

Old files (v1, without country/languages) are migrated on load: country is guessed from location,
languages stays blank; the next save (or ensure_migrated()) writes the new header.
"""
import csv
import hashlib
import io
import logging
import os
import re
import threading
import time
from datetime import date
from pathlib import Path

from . import geo, sectors
from .config import DATA_DIR
from .dedupe import city_of, item_key

TRACKER_FILE = DATA_DIR / "tracker.csv"

COLUMNS = [
    "id", "type", "category", "level", "title", "organization", "location", "city", "country", "languages",
    "date", "time", "deadline", "event_type", "cost", "url", "source", "first_seen", "last_seen", "run",
    "applied", "status", "notes",
]
USER_FIELDS = {"applied", "status", "notes"}
LISTING_FIELDS = [c for c in COLUMNS if c not in USER_FIELDS | {"id", "first_seen", "last_seen", "run"}]
TYPES = {"job", "event"}
JOB_CATEGORIES = list(sectors.ALL_SECTORS)
CATEGORIES = set(JOB_CATEGORIES) | {"Event"}
LEVELS = set(sectors.LEVELS)
STATUSES = ["", "Interested", "Applied", "Screening", "Interview 1", "Interview 2", "Case study", "Final round", "Offer",
            "Rejected", "Withdrawn", "Attending"]

_TICK_RE = re.compile(r"^(x|yes|y|true|1|✓|✔)$", re.IGNORECASE)
LOCK = threading.Lock()  # serialises load-modify-save inside one process (the web server)
log = logging.getLogger("tracker")


class TrackerLockedError(RuntimeError):
    """A CSV file could not be read/replaced (usually because it is open in Excel)."""


def today() -> str:
    return date.today().isoformat()


def is_ticked(value) -> bool:
    if value is True:
        return True
    return bool(_TICK_RE.match(str(value if value is not None else "").strip()))


def make_id(item: dict) -> str:
    url = str(item.get("url") or "").strip()
    key = url or f"{item.get('title', '')}|{item.get('organization', '')}|{item.get('date', '')}".strip()
    return hashlib.sha1(key.lower().encode("utf-8")).hexdigest()[:12]


# ---------- generic CSV helpers (also used by app.startups) ----------

def pending_files(path: Path) -> list:
    return sorted(path.parent.glob(f"{path.stem}.pending-*.csv"))


def check_pending_for(path: Path) -> list:
    """Warn about pending saves (made while the CSV was locked) that are newer than it."""
    pend = pending_files(path)
    if not pend:
        return []
    base = path.stat().st_mtime if path.exists() else 0
    newer = [p for p in pend if p.stat().st_mtime > base]
    if newer:
        log.warning(
            "Found %d pending save(s) newer than %s: %s. They were written while %s was locked "
            "(open in Excel?). Close Excel and copy the newest one over %s, or delete them if not needed.",
            len(newer), path.name, ", ".join(p.name for p in newer), path.name, path.name)
    return newer


def read_csv(path: Path, columns: list):
    """Return (rows as dicts with exactly `columns` keys, header list). Missing file -> ([], [])."""
    if not path.exists():
        return [], []
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except PermissionError as e:
        raise TrackerLockedError(f"{path.name} cannot be read (locked by another program?): {e}") from e
    rows = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]
    if not rows:
        return [], []
    header = [h.strip().lower() for h in rows[0]]
    idx = {c: header.index(c) for c in columns if c in header}
    out = []
    for r in rows[1:]:
        out.append({c: (r[idx[c]].strip() if c in idx and idx[c] < len(r) else "") for c in columns})
    return out, header


def write_csv(path: Path, columns: list, items, tick_fields=()) -> None:
    """Atomic write (UTF-8 BOM, CRLF). If the file is locked, save to <stem>.pending-<ts>.csv and raise."""
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(columns)
    for it in items:
        row = dict(it)
        for f in tick_fields:
            row[f] = "x" if is_ticked(row.get(f)) else ""
        w.writerow(["" if row.get(c) is None else str(row.get(c)) for c in columns])
    body = buf.getvalue().encode("utf-8-sig")
    tmp = path.with_name(f"{path.stem}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_bytes(body)
    last = None
    for _ in range(3):  # brief retry: antivirus / indexers can hold the file for a moment
        try:
            os.replace(tmp, path)
            return
        except PermissionError as e:
            last = e
            time.sleep(0.3)
    alt = path.with_name(f"{path.stem}.pending-{time.strftime('%Y%m%d-%H%M%S')}.csv")
    try:
        os.replace(tmp, alt)
    except OSError:
        alt = tmp
    raise TrackerLockedError(
        f"{path.name} is locked (open in Excel?). Your update was saved to {alt.name} instead; "
        f"close Excel and copy it over {path.name}. ({last})")


# ---------- tracker.csv ----------

def check_pending() -> list:
    return check_pending_for(TRACKER_FILE)


def _load_meta():
    """Return (items, needs_migration)."""
    check_pending()
    rows, header = read_csv(TRACKER_FILE, COLUMNS)
    needs = bool(header) and any(c not in header for c in COLUMNS)
    items = []
    for o in rows:
        if not o["title"] and not o["url"]:
            continue
        if not o["id"]:
            o["id"] = make_id(o)
        if not o["country"] and o["location"]:
            o["country"] = geo.guess_country(o["location"])
        else:
            o["country"] = geo.canonical_country(o["country"]) or o["country"]
        if o["type"] == "job" and o["status"] == "Interview":  # v2 status name
            o["status"] = "Interview 1"
        before = (o["category"], o["city"], o["event_type"])
        fill_v3(o)
        if (o["category"], o["city"], o["event_type"]) != before:
            needs = True
        items.append(o)
    return items, needs


def guess_city(row: dict) -> str:
    """City from a location string: 'Factory, Kreuzberg, Berlin' -> 'Berlin'; 'Berlin, Germany' -> 'Berlin'."""
    loc = row.get("location") or ""
    if row.get("type") == "event":
        m = re.search(r"\b(Berlin|Munich|München|Hamburg|Frankfurt|Cologne|Köln|Düsseldorf|Stuttgart|Leipzig|"
                      r"London|Paris|Amsterdam|Stockholm|Copenhagen|Zurich|Zürich|Madrid|Barcelona|Lisbon|Milan|"
                      r"Vienna|Dublin|Helsinki|Oslo|Warsaw|Prague|Brussels|Tallinn)\b", loc, re.I)
        if m:
            return {"münchen": "Munich", "köln": "Cologne", "zürich": "Zurich"}.get(m.group(1).lower(), m.group(1).title())
    c = city_of(loc)
    if c.lower().startswith("remote"):
        return "Remote"
    return c[:60]


def fill_v3(row: dict) -> None:
    """Fill the v3 fields of a row in place: sector mapping, city, event type."""
    if row.get("type") == "event":
        row["category"], row["level"] = "Event", ""
        if not row.get("event_type"):
            row["event_type"] = sectors.guess_event_type(row.get("title"))
    else:
        row["category"] = sectors.migrate_category(row)
    if not row.get("city") and row.get("location"):
        row["city"] = guess_city(row)


def load() -> list:
    """Return all rows as dicts with exactly COLUMNS keys (string values); old rows migrated in memory."""
    return _load_meta()[0]


def duplicate_groups(items) -> list:
    """Groups (lists of rows, len >= 2) that share a dedupe key."""
    groups = {}
    for i in items:
        groups.setdefault(item_key(i), []).append(i)
    return [g for g in groups.values() if len(g) > 1]


def log_duplicates(items) -> int:
    groups = duplicate_groups(items)
    for g in groups:
        log.warning("duplicate rows in tracker.csv (left alone, delete by hand if you like): %s",
                    "; ".join(f"{r['id']} '{r['title']}' @ {r['organization']} ({r['url']})" for r in g))
    return len(groups)


def save(items) -> None:
    write_csv(TRACKER_FILE, COLUMNS, items, tick_fields=("applied",))


def ensure_migrated() -> bool:
    """Write the v2 header/columns if tracker.csv is still in the old format. Returns True if migrated."""
    with LOCK:
        items, needs = _load_meta()
        if not needs:
            return False
        save(items)
        log.info("tracker.csv migrated to v3 columns (sectors, city, event type/cost/time)")
        log_duplicates(items)
        return True


def to_json(item: dict) -> dict:
    from .joblinks import link_state
    out = dict(item)
    out["applied"] = is_ticked(item.get("applied"))
    if item.get("type") == "job":
        out["link_kind"] = link_state(item)
    return out


def set_urls(mapping: dict) -> int:
    """{row id: new url}: replace links (the link-fixer found the posting itself). The id stays the same."""
    with LOCK:
        items = load()
        n = 0
        for it in items:
            if it["id"] in mapping and mapping[it["id"]]:
                it["url"] = mapping[it["id"]]
                n += 1
        if n:
            save(items)
        return n


def _clean(f: dict) -> dict:
    row = {c: str(f.get(c) or "").strip() for c in COLUMNS}
    if not row["country"] and row["location"]:
        row["country"] = geo.guess_country(row["location"])
    if row["type"] == "event":
        row["event_type"] = sectors.canonical_event_type(row["event_type"], row["title"])
        row["cost"] = sectors.norm_cost(row["cost"])
        row["time"] = sectors.norm_time(row["time"])
    else:
        row["event_type"] = row["cost"] = row["time"] = ""
    fill_v3(row)
    return row


def merge(found, run_day: str | None = None, run_id=""):
    """Merge validated items into the tracker. Returns (all_items, added_items). New rows get `run` = run_id."""
    run_day = run_day or today()
    with LOCK:
        items, needs = _load_meta()
        if needs:
            log.info("tracker.csv is in the old format; migrating to v2 columns on this save")
            log_duplicates(items)
        by_id = {i["id"]: i for i in items}
        by_key = {}
        for i in items:  # existing duplicates are left alone; the first row wins
            by_key.setdefault(item_key(i), i)
        added = []
        for f in found:
            new = _clean(f)
            iid = make_id(new)
            key = item_key(new)
            existing = by_id.get(iid)
            same_url = existing is not None
            if existing is None:
                existing = by_key.get(key)
            if existing is not None:
                from .joblinks import is_board, kind as link_kind
                old_u, new_u = existing.get("url"), new.get("url")
                keep_link = link_kind(old_u) == "posting" and (link_kind(new_u) != "posting"
                                                               or (is_board(new_u) and not is_board(old_u)))
                for c in LISTING_FIELDS:
                    if (not same_url or keep_link) and c in ("url", "source") and existing.get(c):
                        continue  # matched by key only, or we already have the posting itself: keep the row's link
                    v = new.get(c, "")
                    if v:
                        existing[c] = v
                existing["last_seen"] = run_day
                by_id.setdefault(iid, existing)
                by_key.setdefault(key, existing)
            else:
                row = dict(new)
                row.update(id=iid, first_seen=run_day, last_seen=run_day, run=str(run_id or ""), applied="",
                           status="", notes="")
                items.append(row)
                by_id[iid] = row
                by_key[key] = row
                added.append(row)
        save(items)
    return items, added


def preview_merge(found):
    """Dry-run version of merge(): (items, would_be_added) without touching the file."""
    items = load()
    ids = {i["id"] for i in items}
    keys = {item_key(i) for i in items}
    added = []
    for f in found:
        new = _clean(f)
        iid, key = make_id(new), item_key(new)
        if iid in ids or key in keys:
            continue
        new.update(id=iid, first_seen=today(), last_seen=today())
        ids.add(iid)
        keys.add(key)
        added.append(new)
    return items, added


# ---------- helpers used by the web server ----------

def update_item(item_id: str, patch: dict):
    with LOCK:
        items = load()
        it = next((i for i in items if i["id"] == item_id), None)
        if it is None:
            return None
        if "applied" in patch:
            it["applied"] = "x" if is_ticked(patch["applied"]) else ""
        if "status" in patch:
            it["status"] = str(patch["status"] or "").strip()
        if "notes" in patch:
            it["notes"] = str(patch["notes"] or "")
        save(items)
        return it


def delete_item(item_id: str) -> bool:
    with LOCK:
        items = load()
        keep = [i for i in items if i["id"] != item_id]
        if len(keep) == len(items):
            return False
        save(keep)
        return True


def add_item(data: dict):
    """Add a manual row. Returns (row, None) or (None, 'exists')."""
    with LOCK:
        items = load()
        row = _clean(data)
        row["type"] = "event" if row["type"].lower() == "event" else "job"
        row["category"] = "Event" if row["type"] == "event" else sectors.canonical_sector(row["category"])
        if row["type"] == "event" or row["level"] not in LEVELS:
            row["level"] = "" if row["type"] == "event" else next(
                (lv for lv in LEVELS if lv.lower() == row["level"].lower()), "")
        if row["type"] == "job" and not row["languages"]:
            row["languages"] = "English"
        row["source"] = "manual"
        row["applied"] = "x" if is_ticked(data.get("applied")) else ""
        row["status"] = str(data.get("status") or "").strip()
        row["notes"] = str(data.get("notes") or "")
        row["id"] = make_id(row)
        row["first_seen"] = row["last_seen"] = today()
        key = item_key(row)
        if any(i["id"] == row["id"] or item_key(i) == key for i in items):
            return None, "exists"
        items.append(row)
        save(items)
        return row, None
