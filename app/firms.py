"""Your own notes per firm, shown on the firm page. Everything else on a firm page is gathered in the browser
from data the tracker already has (jobs, applications, people, recruiters, events, startups, salary, prep).

data/firms.json {firm_key: {"name", "notes", "updated"}}; firm_key is the normalised name the page computes.
"""
from datetime import date

from .config import DATA_DIR
from .store import Store

STORE = Store(DATA_DIR / "firms.json")


def state() -> dict:
    return STORE.load()


def set_notes(key: str, name: str, notes: str) -> dict:
    key = str(key or "").strip().lower()[:120]
    if not key:
        raise ValueError("a firm is required")
    row = {"name": str(name or key).strip()[:120], "notes": str(notes or "").strip()[:5000], "updated": date.today().isoformat()}
    def go(d):
        if row["notes"]:
            d[key] = row
        else:
            d.pop(key, None)
    STORE.change(go)
    return row
