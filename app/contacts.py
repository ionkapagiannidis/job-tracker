"""Networking contacts: people you met or reached out to, with notes and the next follow-up date.
Typed in by hand, or saved from a hiring-manager / "find people" result. No agent.

data/contacts.json: [{id, name, firm, role, email, linkedin, met_at, met_on, item_id, notes,
                      last_contact, next_follow_up, created}]
item_id links a contact to a job or event in tracker.csv (shown by title in the UI).
"""
import re
from datetime import date

from .config import DATA_DIR
from .store import Store

STORE = Store(DATA_DIR / "contacts.json", default=list)
FIELDS = {"name": 120, "firm": 120, "role": 120, "email": 160, "linkedin": 300, "met_at": 200, "met_on": 10,
          "item_id": 40, "notes": 2000, "last_contact": 10, "next_follow_up": 10}
DATES = ("met_on", "last_contact", "next_follow_up")


def _clean(patch: dict) -> dict:
    out = {}
    for k, n in FIELDS.items():
        if k in patch:
            v = str(patch[k] or "").strip()[:n]
            if k in DATES and v and not re.match(r"^\d{4}-\d{2}-\d{2}$", v):
                raise ValueError(f"{k} must be a date like 2026-12-31")
            if k == "linkedin" and v and not re.match(r"^https?://", v, re.I):
                v = "https://" + v
            out[k] = v
    return out


def listing() -> list:
    return STORE.load()


def add(data: dict) -> dict:
    row = {k: "" for k in FIELDS} | _clean(data)
    if not row["name"]:
        raise ValueError("a name is required")
    def go(rows):
        dup = next((r for r in rows if r["name"].lower() == row["name"].lower()
                    and (r.get("firm") or "").lower() == (row["firm"] or "").lower()), None)
        if dup:
            return None
        row["id"] = max([r["id"] for r in rows] or [0]) + 1
        row["created"] = date.today().isoformat()
        rows.append(row)
        return row
    out = STORE.change(go)
    if out is None:
        raise ValueError(f"{row['name']} ({row['firm'] or 'no firm'}) is already in your contacts")
    return out


def update(cid: int, patch: dict):
    p = _clean(patch)
    if "name" in p and not p["name"]:
        raise ValueError("a name is required")
    def go(rows):
        r = next((x for x in rows if x["id"] == cid), None)
        if r is not None:
            r.update(p)
        return r
    return STORE.change(go)


def delete(cid: int) -> bool:
    def go(rows):
        n = len(rows)
        rows[:] = [r for r in rows if r["id"] != cid]
        return len(rows) < n
    return STORE.change(go)
