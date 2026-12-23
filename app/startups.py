"""Startups storage (any city; rows from before 2026-12-18 are Berlin): data/startups.csv (UTF-8 with BOM, CRLF; hand edits tolerated).

Same rules as tracker.csv: the merge refreshes listing fields and last_seen, never touches the user
fields (watch, status, notes) and never adds a second row for the same company + round.
id = first 12 hex chars of sha1(norm_org(company) + "|" + round).
"""
import hashlib
import logging
import re
import threading

from .config import DATA_DIR
from .dedupe import ROUNDS, canonical_round, norm_org, startup_key
from .tracker import (TrackerLockedError, check_pending_for, is_ticked, read_csv, today,  # noqa: F401
                      write_csv)

STARTUPS_FILE = DATA_DIR / "startups.csv"
COLUMNS = [
    "id", "company", "website", "city", "sector", "round", "amount_eur", "announced", "investors", "description",
    "url", "source", "first_seen", "last_seen", "run", "watch", "status", "notes",
]
USER_FIELDS = {"watch", "status", "notes"}
LISTING_FIELDS = [c for c in COLUMNS if c not in USER_FIELDS | {"id", "first_seen", "last_seen", "run"}]
STATUSES = ["", "Watching", "Contacted", "Applied", "Meeting", "Not interested"]

LOCK = threading.Lock()
log = logging.getLogger("startups")
_NUM_RE = re.compile(r"-?\d+(?:[.,]\d+)?")


def make_id(item: dict) -> str:
    company = norm_org(item.get("company"))
    rnd = canonical_round(item.get("round")) or str(item.get("round") or "").strip()
    return hashlib.sha1(f"{company}|{rnd}".encode("utf-8")).hexdigest()[:12]


def norm_amount(v) -> str:
    """'4.5', '4,5', 'EUR 4.5m', 4.5 -> '4.5'; anything unparseable -> ''."""
    if v is None or v == "":
        return ""
    if isinstance(v, (int, float)):
        num = float(v)
    else:
        m = _NUM_RE.search(str(v))
        if not m:
            return ""
        num = float(m.group(0).replace(",", "."))
    if num < 0:
        return ""
    return f"{num:.2f}".rstrip("0").rstrip(".")


def check_pending() -> list:
    return check_pending_for(STARTUPS_FILE)


def load() -> list:
    check_pending()
    rows, _ = read_csv(STARTUPS_FILE, COLUMNS)
    out = []
    for o in rows:
        if not o["company"]:
            continue
        o["round"] = canonical_round(o["round"]) or o["round"]
        o["city"] = o["city"] or "Berlin"  # the Startups tab was Berlin-only before cities were added
        if not o["id"]:
            o["id"] = make_id(o)
        out.append(o)
    return out


def save(items) -> None:
    write_csv(STARTUPS_FILE, COLUMNS, items, tick_fields=("watch",))


def to_json(item: dict) -> dict:
    out = dict(item)
    out["watch"] = is_ticked(item.get("watch"))
    return out


def _clean(f: dict) -> dict:
    row = {c: ("" if f.get(c) is None else str(f.get(c))).strip() for c in COLUMNS}
    row["round"] = canonical_round(row["round"]) or row["round"]
    row["amount_eur"] = norm_amount(f.get("amount_eur"))
    if isinstance(f.get("investors"), list):
        row["investors"] = ", ".join(str(x).strip() for x in f["investors"] if str(x).strip())
    return row


def merge(found, run_day: str | None = None, run_id=""):
    """Merge validated startup items. Returns (all_items, added_items)."""
    run_day = run_day or today()
    with LOCK:
        items = load()
        by_id = {i["id"]: i for i in items}
        by_key = {}
        for i in items:
            by_key.setdefault(startup_key(i), i)
        added = []
        for f in found:
            new = _clean(f)
            iid, key = make_id(new), startup_key(new)
            existing = by_id.get(iid) or by_key.get(key)
            if existing is not None:
                for c in LISTING_FIELDS:
                    if new.get(c):
                        existing[c] = new[c]
                existing["last_seen"] = run_day
            else:
                row = dict(new)
                row.update(id=iid, first_seen=run_day, last_seen=run_day, run=str(run_id or ""), watch="",
                           status="", notes="")
                items.append(row)
                by_id[iid] = row
                by_key[key] = row
                added.append(row)
        save(items)
    return items, added


def preview_merge(found):
    items = load()
    keys = {startup_key(i) for i in items} | {i["id"] for i in items}
    added = []
    for f in found:
        new = _clean(f)
        iid, key = make_id(new), startup_key(new)
        if iid in keys or key in keys:
            continue
        new.update(id=iid, first_seen=today(), last_seen=today())
        keys |= {iid, key}
        added.append(new)
    return items, added


def update_item(item_id: str, patch: dict):
    with LOCK:
        items = load()
        it = next((i for i in items if i["id"] == item_id), None)
        if it is None:
            return None
        if "watch" in patch:
            it["watch"] = "x" if is_ticked(patch["watch"]) else ""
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
    """Add a manual row. Returns (row, None), (None, 'exists') or (None, '<validation error>')."""
    with LOCK:
        items = load()
        row = _clean(data)
        if not row["company"]:
            return None, "company is required"
        if row["round"] and row["round"] not in ROUNDS:
            return None, f"round must be one of {', '.join(ROUNDS)}"
        row["source"] = row["source"] or "manual"
        row["watch"] = "x" if is_ticked(data.get("watch")) else ""
        row["notes"] = str(data.get("notes") or "")
        row["id"] = make_id(row)
        row["first_seen"] = row["last_seen"] = today()
        key = startup_key(row)
        if any(i["id"] == row["id"] or startup_key(i) == key for i in items):
            return None, "exists"
        items.append(row)
        save(items)
        return row, None
