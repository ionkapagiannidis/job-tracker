"""Application tracker: the stage history (with dates) and next step of each job application.

The current stage is the job's `status` in tracker.csv. Each change is recorded here with its date in
data/applications.json: {job_id: {history: [{stage, date}], next_step, next_date, applied_date}}.
"""
import json
import os
import threading
from datetime import date

from .config import DATA_DIR

FILE = DATA_DIR / "applications.json"
STAGES = ["Interested", "Applied", "Screening", "Interview 1", "Interview 2", "Case study", "Final round", "Offer",
          "Rejected", "Withdrawn"]
PROGRESS = {"Interested": 5, "Applied": 15, "Screening": 30, "Interview 1": 45, "Interview 2": 60, "Case study": 70,
            "Final round": 85, "Offer": 100}
LEGACY = {"Interview": "Interview 1"}  # v2 status names
_lock = threading.RLock()


def _load() -> dict:
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(d) -> None:
    tmp = FILE.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, FILE)


def state() -> dict:
    with _lock:
        return _load()


def record_stage(job_id: str, stage: str) -> None:
    stage = LEGACY.get(stage, stage)
    if not stage:
        return
    with _lock:
        d = _load()
        a = d.setdefault(job_id, {"history": [], "next_step": "", "next_date": "", "applied_date": ""})
        today = date.today().isoformat()
        if not a["history"] or a["history"][-1]["stage"] != stage:
            a["history"].append({"stage": stage, "date": today})
        if stage == "Applied" and not a.get("applied_date"):
            a["applied_date"] = today
        _save(d)


def update(job_id: str, patch: dict) -> dict:
    with _lock:
        d = _load()
        a = d.setdefault(job_id, {"history": [], "next_step": "", "next_date": "", "applied_date": ""})
        for k in ("next_step", "next_date", "applied_date"):
            if k in patch:
                a[k] = str(patch[k] or "")[:300]
        _save(d)
        return a
