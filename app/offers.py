"""Offer comparison: the terms of each offer (or expected offer) and your own ratings; the UI scores them with
your weights. data/offers.json {"weights": {criterion: 0-5}, "offers": {job_id: {...}}}. No agent."""
import re

from .config import DATA_DIR
from .store import Store

STORE = Store(DATA_DIR / "offers.json")
CRITERIA = {"pay": "Pay", "learning": "Learning", "people": "People & mentors", "brand": "Brand / exit options",
            "growth": "Career growth", "lifestyle": "Hours & lifestyle"}
DEFAULT_WEIGHTS = {"pay": 3, "learning": 3, "people": 2, "brand": 2, "growth": 2, "lifestyle": 1}
NUM = ("base", "bonus_pct")
TEXT = {"currency": 3, "title": 120, "carry_equity": 300, "location": 120, "start_date": 10, "reply_by": 10, "notes": 1000}


def state() -> dict:
    d = STORE.load()
    return {"weights": {**DEFAULT_WEIGHTS, **(d.get("weights") or {})}, "offers": d.get("offers") or {},
            "criteria": CRITERIA}


def _num(v):
    if v in (None, ""):
        return None
    try:
        return max(0.0, float(str(v).replace(",", "").replace("€", "").replace("£", "").strip()))
    except ValueError:
        raise ValueError("base and bonus % must be numbers")


def update_offer(job_id: str, patch: dict) -> dict:
    clean = {}
    for k in NUM:
        if k in patch:
            clean[k] = _num(patch[k])
    for k, n in TEXT.items():
        if k in patch:
            v = str(patch[k] or "").strip()[:n]
            if k in ("start_date", "reply_by") and v and not re.match(r"^\d{4}-\d{2}-\d{2}$", v):
                raise ValueError(f"{k} must be a date")
            clean[k] = v
    if isinstance(patch.get("ratings"), dict):
        clean["ratings"] = {k: max(0, min(5, int(v))) for k, v in patch["ratings"].items() if k in CRITERIA and k != "pay"
                            and str(v).strip().lstrip("-").isdigit()}
    def go(d):
        o = d.setdefault("offers", {}).setdefault(job_id, {})
        if "ratings" in clean:
            o.setdefault("ratings", {}).update(clean.pop("ratings"))
        o.update(clean)
        return o
    return STORE.change(go)


def remove_offer(job_id: str) -> bool:
    return STORE.change(lambda d: d.setdefault("offers", {}).pop(job_id, None) is not None)


def update_weights(w: dict) -> dict:
    clean = {k: max(0, min(5, int(v))) for k, v in (w or {}).items() if k in CRITERIA and str(v).strip().isdigit()}
    STORE.change(lambda d: d.setdefault("weights", {}).update(clean))
    return state()
