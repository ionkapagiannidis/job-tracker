"""Find the hiring manager for a job (on demand only: the "Find hiring manager" button).
Results live in data/hiring.json: {job_id: {status, people: [...], careers_email, approach, cost_usd, searched}}."""
import json
import os
import threading
from datetime import datetime

from . import claude_agent, tracker
from .config import DATA_DIR

FILE = DATA_DIR / "hiring.json"
MODEL = os.environ.get("HIRING_MODEL") or "sonnet"
_lock = threading.RLock()

SN = {"type": ["string", "null"]}
SCHEMA = {"type": "object", "properties": {
    "people": {"type": "array", "items": {"type": "object", "properties": {
        "name": {"type": "string"}, "role": SN, "linkedin_url": SN, "email_guess": SN,
        "email_confidence": {"type": ["string", "null"], "enum": ["pattern_seen", "published", None]},
        "why": SN, "source_url": SN}, "required": ["name"]}},
    "careers_email": SN, "email_pattern": SN, "approach": SN}, "required": ["people"]}


def _load() -> dict:
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _set(job_id, value) -> None:
    with _lock:
        d = _load()
        d[job_id] = value
        tmp = FILE.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, FILE)


def state() -> dict:
    with _lock:
        return _load()


def _run(job):
    try:
        info = {k: job.get(k) for k in ("title", "organization", "category", "level", "location", "country", "url")}
        data, cost = claude_agent.run("hiring-manager-finder", "Find who owns this hire:\n" +
                                      json.dumps(info, ensure_ascii=False) + "\n\nReturn only the JSON.",
                                      SCHEMA, MODEL, tools=("WebSearch", "WebFetch"), timeout=15 * 60)
        _set(job["id"], {"status": "done", "people": data.get("people") or [], "careers_email": data.get("careers_email"),
                         "email_pattern": data.get("email_pattern"), "approach": data.get("approach"),
                         "cost_usd": cost, "searched": datetime.now().strftime("%Y-%m-%d %H:%M")})
    except Exception as e:  # noqa: BLE001
        _set(job["id"], {"status": "failed", "error": str(e)[:300], "people": [],
                         "searched": datetime.now().strftime("%Y-%m-%d %H:%M")})


def find_async(job_id) -> bool:
    job = next((r for r in tracker.load() if r["id"] == job_id and r["type"] == "job"), None)
    if job is None:
        return False
    if (state().get(job_id) or {}).get("status") == "running":
        return True
    _set(job_id, {"status": "running", "people": [], "searched": datetime.now().strftime("%Y-%m-%d %H:%M")})
    threading.Thread(target=_run, args=(job,), daemon=True).start()
    return True
