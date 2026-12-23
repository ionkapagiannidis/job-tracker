"""Job fit scores (0-100) against the default master CV, by the job-fit-scorer agent (Sonnet, ~15 jobs per call).

Scores live in data/cv/fit.json: {"scores": {job_id: {score, verdict, reasons, cv_id, cv_hash, scored_at}}}.
A score made with an older version of the CV is shown as stale until the job is scored again.

CLI (daily.ps1 runs it after each jobs search):
  python -m app.fitscore --run-id 14     score the jobs that run added
  python -m app.fitscore --unscored      score every job without a current score
"""
import argparse
import hashlib
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

from . import claude_agent, cvlib, tracker
from .config import DATA_DIR

FIT_FILE = DATA_DIR / "cv" / "fit.json"
RUNNING = DATA_DIR / "cv" / "fit.running"
MODEL = os.environ.get("FIT_MODEL") or "sonnet"
BATCH = 15
PARALLEL = 3
_lock = threading.RLock()

SCHEMA = {"type": "object", "properties": {"results": {"type": "array", "items": {"type": "object", "properties": {
    "id": {"type": "string"}, "score": {"type": "integer"},
    "verdict": {"type": "string", "enum": ["strong", "good", "stretch", "poor"]},
    "reasons": {"type": "array", "items": {"type": "string"}}}, "required": ["id", "score", "reasons"]}}},
    "required": ["results"]}


def _load() -> dict:
    try:
        d = json.loads(FIT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    d.setdefault("scores", {})
    return d


def _merge_save(new_scores: dict) -> None:
    with _lock:
        d = _load()  # re-read: another process may have written meanwhile
        d["scores"].update(new_scores)
        FIT_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FIT_FILE.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, FIT_FILE)


def current_cv():
    """(master, text, hash) of the default master CV, or (None, '', '')."""
    m = cvlib.default_master("cv")
    if not m:
        return None, "", ""
    text = cvlib.master_text(m)
    return m, text, hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def running() -> bool:
    try:
        return time.time() - RUNNING.stat().st_mtime < 30 * 60
    except OSError:
        return False


def state() -> dict:
    m = cvlib.default_master("cv")
    h = ""
    if m:
        try:
            h = current_cv()[2] if m["ext"] == ".docx" or (cvlib.MASTERS / m["file"]).with_suffix(".txt").exists() else ""
        except Exception:  # noqa: BLE001
            h = ""
    return {"scores": _load()["scores"], "cv_hash": h, "cv_name": m["name"] if m else None, "running": running()}


def _job_view(r):
    return {"id": r["id"], "title": r["title"], "organization": r["organization"], "sector": r["category"],
            "level": r["level"], "location": r["location"], "country": r["country"],
            "languages_required": r["languages"], "deadline": r["deadline"]}


def score(job_ids, log=print) -> int:
    m, cv_text, cv_hash = current_cv()
    if not m:
        log("fit scoring skipped: no master CV uploaded yet")
        return 0
    jobs = {r["id"]: r for r in tracker.load() if r["type"] == "job"}
    ids = [i for i in dict.fromkeys(job_ids) if i in jobs]
    if not ids:
        log("fit scoring: no jobs to score")
        return 0
    RUNNING.parent.mkdir(parents=True, exist_ok=True)
    RUNNING.write_text(str(os.getpid()), encoding="utf-8")
    done, cost = 0, 0.0
    try:
        batches = [ids[i:i + BATCH] for i in range(0, len(ids), BATCH)]

        def one(batch):
            prompt = ("MASTER CV (the only truth about the user):\n" + cv_text + "\n\nJOBS:\n" +
                      json.dumps([_job_view(jobs[i]) for i in batch], ensure_ascii=False, indent=0) +
                      "\n\nScore every job id. Return only the JSON.")
            return batch, claude_agent.run("job-fit-scorer", prompt, SCHEMA, MODEL, timeout=10 * 60)

        with ThreadPoolExecutor(max_workers=PARALLEL) as ex:
            for fut in as_completed([ex.submit(one, b) for b in batches]):
                try:
                    batch, (data, c) = fut.result()
                except Exception as e:  # noqa: BLE001
                    log(f"fit scoring: a batch failed: {e}")
                    continue
                cost += c
                now = datetime.now().strftime("%Y-%m-%d %H:%M")
                new = {}
                for r in data.get("results") or []:
                    if r.get("id") in batch:
                        new[r["id"]] = {"score": max(0, min(100, int(r.get("score") or 0))), "verdict": r.get("verdict"),
                                        "reasons": (r.get("reasons") or [])[:4], "cv_id": m["id"], "cv_hash": cv_hash,
                                        "scored_at": now}
                _merge_save(new)
                done += len(new)
                RUNNING.write_text(str(os.getpid()), encoding="utf-8")  # heartbeat
        log(f"fit scoring: {done}/{len(ids)} jobs scored against '{m['name']}' (${cost:.2f})")
    finally:
        RUNNING.unlink(missing_ok=True)
    return done


def unscored_ids() -> list:
    _, _, h = current_cv()
    sc = _load()["scores"]
    from . import postings
    closed = postings.closed_ids()
    return [r["id"] for r in tracker.load() if r["type"] == "job" and (sc.get(r["id"]) or {}).get("cv_hash") != h
            and r["id"] not in closed]


def score_async(job_ids):
    threading.Thread(target=score, args=(list(job_ids),), daemon=True).start()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.fitscore")
    ap.add_argument("--run-id", default="")
    ap.add_argument("--unscored", action="store_true")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    if a.run_id:
        from . import postings
        closed = postings.closed_ids()  # no money on postings that are already closed
        ids = [r["id"] for r in tracker.load() if r["type"] == "job" and r.get("run") == str(a.run_id) and r["id"] not in closed]
    elif a.unscored:
        ids = unscored_ids()
    else:
        ap.error("give --run-id N or --unscored")
    score(ids)
    return 0


if __name__ == "__main__":
    sys.exit(main())
