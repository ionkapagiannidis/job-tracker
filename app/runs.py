"""Run register: data/runs.json. Every search (jobs / events / startups) gets an id when daily.ps1 starts;
rows first found by that search carry it in the `run` column, and the run keeps what each inbox file yielded.

CLI (used by daily.ps1):
  python -m app.runs start --mode jobs --trigger ui|scheduled [--filters data/logs/jobs-filters.json]  -> prints the id
  python -m app.runs finish --id 14 --code 0
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime

from .config import DATA_DIR

RUNS_FILE = DATA_DIR / "runs.json"
_LOCK = DATA_DIR / "runs.lock"
STALE_MIN = 90  # a run still 'running' after this long was interrupted


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class _FileLock:
    """Cross-process lock (a jobs and an events run can overlap)."""

    def __enter__(self):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        for _ in range(100):
            try:
                self.fd = os.open(str(_LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                return self
            except FileExistsError:
                try:
                    if time.time() - _LOCK.stat().st_mtime > 30:
                        _LOCK.unlink()
                        continue
                except OSError:
                    pass
                time.sleep(0.1)
        raise TimeoutError("runs.json is locked")

    def __exit__(self, *a):
        os.close(self.fd)
        try:
            _LOCK.unlink()
        except OSError:
            pass


def _load() -> list:
    try:
        data = json.loads(RUNS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save(runs) -> None:
    tmp = RUNS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(runs, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, RUNS_FILE)


def start(mode: str, trigger: str = "scheduled", filters: dict | None = None) -> int:
    with _FileLock():
        runs = _load()
        rid = max((r.get("id", 0) for r in runs), default=0) + 1
        runs.append({"id": rid, "mode": mode, "trigger": trigger, "filters": filters or {}, "started": _now(),
                     "finished": "", "status": "running", "exit_code": None,
                     "added": 0, "known": 0, "dropped": 0, "duplicates": 0, "files": {}})
        _save(runs)
    return rid


def record(run_id, files: dict) -> None:
    """files: {file name: {agent, mode, items, added, known, dropped, duplicates, notes}} (merged in)."""
    if not run_id:
        return
    with _FileLock():
        runs = _load()
        r = next((x for x in runs if x.get("id") == int(run_id)), None)
        if r is None:
            return
        r.setdefault("files", {}).update(files)
        for k in ("added", "known", "dropped", "duplicates"):
            r[k] = sum(int(f.get(k) or 0) for f in r["files"].values())
        _save(runs)


def finish(run_id, code: int) -> None:
    with _FileLock():
        runs = _load()
        r = next((x for x in runs if x.get("id") == int(run_id)), None)
        if r is None:
            return
        r.update(finished=_now(), exit_code=code, status="done" if code == 0 else "failed")
        _save(runs)


def get(run_id) -> dict | None:
    return next((r for r in _load() if str(r.get("id")) == str(run_id)), None)


def all_runs() -> list:
    runs = _load()
    now = datetime.now()
    for r in runs:
        if r.get("status") == "running":
            try:
                age = (now - datetime.strptime(r["started"], "%Y-%m-%d %H:%M:%S")).total_seconds() / 60
            except (KeyError, ValueError):
                age = 0
            if age > STALE_MIN:
                r["status"] = "interrupted"
    return sorted(runs, key=lambda r: r.get("id", 0), reverse=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.runs")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    s.add_argument("--mode", required=True)
    s.add_argument("--trigger", default="scheduled")
    s.add_argument("--filters", default="")
    f = sub.add_parser("finish")
    f.add_argument("--id", required=True, type=int)
    f.add_argument("--code", default=0, type=int)
    a = ap.parse_args(argv)
    if a.cmd == "start":
        flt = {}
        if a.filters:
            try:
                flt = json.loads(open(a.filters, encoding="utf-8-sig").read())
            except (OSError, ValueError):
                flt = {}
        print(start(a.mode, a.trigger, flt))
    else:
        finish(a.id, a.code)
    return 0


if __name__ == "__main__":
    sys.exit(main())
