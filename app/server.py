"""Local tracker UI + JSON API on http://127.0.0.1:TRACKER_PORT (reads/writes data/tracker.csv and
data/startups.csv).

Usage: python -m app.server [--port N] [--no-browser]

Routes:
  GET    /api/items               {items, running, running_mode, last_runs, last_run}
  PATCH  /api/items/<id>          {applied?, status?, notes?}
  DELETE /api/items/<id>
  POST   /api/items               add a job/event by hand
  GET    /api/startups            {items (watch as bool), running, running_mode, last_runs}
  PATCH  /api/startups/<id>       {watch?, status?, notes?}
  DELETE /api/startups/<id>
  POST   /api/startups            add a startup by hand
  POST   /api/refresh             {"mode": "jobs"|"events"|"startups", "filters": {...}} -> 202, or 409 if that mode runs
  GET    /api/filters             last-used search filters + the allowed option lists
  GET    /api/runs                every search with what it yielded (data/runs.json)
  GET    /api/cv                  master CVs / cover letters and tailored documents
  POST   /api/cv/masters          {kind, name, filename, data (base64), default?}  upload a master
  PATCH  /api/cv/masters/<id>     {name?, default?};  DELETE /api/cv/masters/<id>
  POST   /api/tailor              {job_id, cv_id, cover_id, make: [cv, cover], job_text?, notes?} -> 202
  GET    /api/extras              applications (stage history, next step), hiring managers, link-fixer results
  PATCH  /api/applications/<id>   {next_step?, next_date?, applied_date?}
  POST   /api/jobs/<id>/hiring    find the hiring manager;   POST /api/jobs/<id>/fix-link   find the posting itself
  GET    /api/sources             source buttons, LinkedIn-email status, watchlist;  POST /api/settings/linkedin
  GET    /api/companies           companies from jobs + watchlist;  POST /api/companies/people {key}
  POST   /api/watchlist           {name, website, kind, careers_url?};  DELETE /api/watchlist/<id>
  POST   /api/watchlist/fill      auto-fill the watchlist (app.watchfill; free, no agent)
  GET    /api/funds               funds that just raised (app.funds);  POST /api/funds/refresh
  GET    /api/fit                 job fit scores vs the default master CV;  POST /api/fit {ids | scope: "unscored"}
  DELETE /api/cv/tailored/<id>;   GET /api/cv/file/master|tailored/<id>[?f=<file>]  download
  POST   /api/jobs/<id>/gap {job_text?} | /salary {refresh?} | /prep {notes?, job_text?}   (agents, on demand)
  GET    /api/prep/<id>/file      interview prep pack (.docx)
  POST   /api/postings/check {scope: tracked|all, ids?};  PATCH /api/postings/<id> {open: true}
  GET/POST /api/contacts;  PATCH/DELETE /api/contacts/<id>
  GET    /api/ics?item=<id> | ?app=<id> | ?contact=<id> | ?all=1     calendar files
  POST   /api/jobs/<id>/practice {focus?} -> {sid};  POST /api/practice/<sid>/answer {i, answer} | /grade;  DELETE /api/practice/<sid>
  POST   /api/jobs/<id>/answers {questions, job_text?, words?}     application form answers
  POST   /api/items/<id>/event-prep                                  who to meet at an event
  POST   /api/leads {ids?, agent?}                                   startups -> job leads
  PATCH  /api/alerts {enabled?, min_fit?, watchlist?};  POST /api/alerts/test
  PATCH  /api/offers/<job id> {...};  DELETE /api/offers/<job id>;  PATCH /api/offers {weights}
  GET    /api/export.xlsx;  POST /api/backup
  POST   /api/recruiters {...};  PATCH|DELETE /api/recruiters/<id>;  POST /api/recruiters/find {countries, focus?}
  PATCH  /api/firms {key, name, notes}                               your notes on a firm page
  GET    /api/weekly?week=YYYY-MM-DD;  POST /api/weekly (rebuild this week's digest)
"""
import argparse
import json
import re
import socket
import subprocess
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import applications, companies, config, cvlib, cvprofile, funds, sourcelist, watchfill, watchlist, fitscore, hiring, joblinks, runs, sectors, startups, tracker
from . import contacts, ics, jobwork, postings
from . import alerts, coach, export, leads, offers
from . import firms, recruiters, weekly
from .config import DATA_DIR, LOGS_DIR, ROOT

INDEX_FILE = ROOT / "static" / "index.html"
RUN_LOG = DATA_DIR / "run.log"
LAST_RUNS_FILE = DATA_DIR / "last_runs.json"
DAILY_SCRIPT = ROOT / "daily.ps1"
MODES = ("jobs", "events", "startups")
LOCK_MAX_AGE = 70 * 60
ITEM_RE = re.compile(r"^/api/items/([0-9A-Za-z_-]+)$")
STARTUP_RE = re.compile(r"^/api/startups/([0-9A-Za-z_-]+)$")
MASTER_RE = re.compile(r"^/api/cv/masters/(\d+)$")
TAILORED_RE = re.compile(r"^/api/cv/tailored/(\d+)$")
FILE_RE = re.compile(r"^/api/cv/file/(master|tailored)/(\d+)$")
APP_RE = re.compile(r"^/api/applications/([0-9A-Za-z_-]+)$")
WATCH_RE = re.compile(r"^/api/watchlist/(\d+)$")
JOBACT_RE = re.compile(r"^/api/jobs/([0-9A-Za-z_-]+)/(hiring|fix-link|gap|salary|prep|practice|answers)$")
EVPREP_RE = re.compile(r"^/api/items/([0-9A-Za-z_-]+)/event-prep$")
PRACTICE_RE = re.compile(r"^/api/practice/(\d+)(?:/(answer|grade))?$")
OFFER_RE = re.compile(r"^/api/offers/([0-9A-Za-z_-]+)$")
PREPFILE_RE = re.compile(r"^/api/prep/([0-9A-Za-z_-]+)/file$")
POSTING_RE = re.compile(r"^/api/postings/([0-9A-Za-z_-]+)$")
CONTACT_RE = re.compile(r"^/api/contacts/(\d+)$")
RECRUITER_RE = re.compile(r"^/api/recruiters/(\d+)$")

_run_lock = threading.Lock()
_procs = {}  # mode -> daily.ps1 process started from here


def lock_file(mode: str):
    return LOGS_DIR / f"{mode}.lock"


def _lock_fresh(path) -> bool:
    try:
        return time.time() - path.stat().st_mtime < LOCK_MAX_AGE
    except OSError:
        return False


def mode_running(mode: str) -> bool:
    """True if a search for this mode started here is running, or another run holds its lock."""
    p = _procs.get(mode)
    if p is not None and p.poll() is None:
        return True
    if _lock_fresh(lock_file(mode)):
        return True
    return mode == "jobs" and _lock_fresh(LOGS_DIR / "daily.lock")  # v1 lock name


def running_mode():
    return next((m for m in MODES if mode_running(m)), None)


def last_run_line() -> str:
    try:
        lines = [l for l in RUN_LOG.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
    except OSError:
        return ""
    return lines[-1] if lines else ""


def last_runs() -> dict:
    try:
        data = json.loads(LAST_RUNS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {m: str(data.get(m) or "") for m in MODES}


def _state() -> dict:
    rm = running_mode()
    return {"running": rm is not None, "running_mode": rm, "last_runs": last_runs()}


def filters_file(mode: str):
    return LOGS_DIR / f"{mode}-filters.json"


def saved_filters() -> dict:
    """The filters used for the last 'Search now' per mode (prefills the search form)."""
    out = {}
    for m in ("jobs", "events", "startups"):
        out[m] = sectors.load_filters(filters_file(m)) or None
    return out


def _clean_filters(mode: str, f) -> dict:
    out = _clean_filters_base(mode, f)
    if out and mode in ("jobs", "events") and isinstance(f, dict):
        out["sources"] = [s for s in (f.get("sources") or []) if s in sourcelist.ids(mode)]
        out["sources_note"] = sourcelist.scout_line(out, mode)
        rows = sourcelist.JOB_SOURCES if mode == "jobs" else sourcelist.EVENT_SOURCES
        out["scouts_off"] = bool(out["sources"]) and not any(r[3] == "scout" and r[0] in out["sources"] for r in rows)
    return out


def _clean_filters_base(mode: str, f) -> dict:
    if not isinstance(f, dict):
        return {}
    def lst(k, allowed=None):
        v = [str(x).strip() for x in (f.get(k) or []) if str(x).strip()][:40]
        return [x for x in v if x in allowed] if allowed else v
    if mode == "jobs":
        out = {"sectors": lst("sectors", sectors.SECTORS + ["Other"]), "levels": lst("levels", sectors.LEVELS),
               "countries": lst("countries", sorted(config.allowed_countries())),
               "city": str(f.get("city") or "").strip()[:60], "languages": lst("languages")}
        cp = f.get("cv_profile")
        if isinstance(cp, dict):
            clean = lambda v, n, m: [str(x).replace('"', "'").strip()[:m] for x in (v or []) if str(x).strip()][:n]
            out["cv_profile"] = {"summary": str(cp.get("summary") or "").replace('"', "'")[:600],
                                 "titles": clean(cp.get("titles"), 15, 80), "keywords": clean(cp.get("keywords"), 20, 40)}
        return out
    if mode == "events":
        cost = str(f.get("cost") or "any")
        try:
            max_price = max(0.0, float(f.get("max_price") or 0))
        except (TypeError, ValueError):
            max_price = 0.0
        dates = {k: str(f.get(k) or "")[:10] for k in ("date_from", "date_to")}
        for k, v in dates.items():
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", v):
                dates[k] = ""
        from .fetchers.events import city_info
        cities = list(dict.fromkeys(city_info(c)[0] for c in lst("cities")))[:8]
        return {"cities": cities, "types": lst("types", sectors.EVENT_TYPES),
                "cost": cost if cost in ("any", "free", "max") else "any", "max_price": max_price, **dates}
    if mode == "startups":
        from .fetchers.events import city_info
        return {"cities": list(dict.fromkeys(city_info(c)[0] for c in lst("cities")))[:6]}
    return {}


def save_env(values: dict) -> None:
    """Set KEY=VALUE lines in vc-tracker/.env (replacing existing keys) and in this process."""
    env = ROOT / ".env"
    lines = env.read_text(encoding="utf-8-sig").splitlines() if env.exists() else []
    for k, v in values.items():
        lines = [l for l in lines if not l.strip().startswith(k + "=")] + [f"{k}={v}"]
        import os
        os.environ[k] = v
    env.write_text("\n".join(lines) + "\n", encoding="utf-8")


def sources_info() -> dict:
    import os
    from .fetchers import linkedin_mail
    return {**sourcelist.as_json(), "default_off": sorted(sourcelist.DEFAULT_OFF),
            "linkedin_configured": linkedin_mail.configured(), "linkedin_user": os.environ.get("LINKEDIN_IMAP_USER") or "",
            "watchlist": watchlist.all_rows(), "watchfill": watchfill.state()}


def start_refresh(mode: str = "jobs", flt=None):
    """Returns (status_code, body)."""
    mode = (mode or "jobs").strip().lower()
    if mode not in MODES:
        return 400, {"error": f"mode must be one of {', '.join(MODES)}"}
    flt = _clean_filters(mode, flt)
    if mode == "jobs" and flt and not flt["sectors"]:
        return 400, {"error": "Pick at least one sector."}
    if mode in ("events", "startups") and flt and not flt["cities"]:
        return 400, {"error": "Pick at least one city."}
    with _run_lock:
        if mode_running(mode):
            return 409, {"error": f"A {mode} refresh is already running.", "mode": mode}
        if not DAILY_SCRIPT.exists():
            return 500, {"error": f"{DAILY_SCRIPT} not found - cannot start the search."}
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(DAILY_SCRIPT),
               "-Mode", mode, "-NoEmail", "-Trigger", "ui"]
        if flt:
            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            filters_file(mode).write_text(json.dumps(flt, ensure_ascii=False, indent=2), encoding="utf-8")
            cmd += ["-FiltersFile", str(filters_file(mode))]
        _procs[mode] = subprocess.Popen(
            cmd,
            cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=flags)
        return 202, {"started": True, "mode": mode}


class Handler(BaseHTTPRequestHandler):
    server_version = "VCTracker/2.0"

    def log_message(self, fmt, *args):  # quieter console: only errors
        if args and str(args[1] if len(args) > 1 else "").startswith(("4", "5")):
            super().log_message(fmt, *args)

    # ---- helpers ----
    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else (
            body.encode("utf-8") if isinstance(body, str) else json.dumps(body, ensure_ascii=False).encode("utf-8"))
        self.send_response(code)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self, limit=1_000_000):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise ValueError("request body too large")
        raw = self.rfile.read(n) if n else b""
        data = json.loads(raw.decode("utf-8")) if raw.strip() else {}
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data

    def _path(self):
        return self.path.split("?", 1)[0].rstrip("/") or "/"

    def _query(self) -> dict:
        q = urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
        return {k: v[0] for k, v in q.items()}

    def _download(self, data: bytes, name: str, ctype: str):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(name))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _guard(self, fn):
        try:
            fn()
        except tracker.TrackerLockedError as e:
            self._send(423, {"error": str(e)})
        except ValueError as e:
            self._send(400, {"error": f"Bad request: {e}"})
        except Exception as e:  # noqa: BLE001
            self._send(500, {"error": str(e)})

    # ---- routes ----
    def do_GET(self):
        def go():
            p = self._path()
            if p in ("/", "/index.html"):
                if not INDEX_FILE.exists():
                    return self._send(500, f"{INDEX_FILE} not found", "text/plain")
                return self._send(200, INDEX_FILE.read_bytes(), "text/html")
            if p == "/api/items":
                items = [tracker.to_json(i) for i in tracker.load()]
                return self._send(200, {"items": items, **_state(), "last_run": last_run_line()})
            if p == "/api/filters":
                return self._send(200, {"saved": saved_filters(), "sectors": sectors.SECTORS,
                                        "levels": sectors.LEVELS, "event_types": sectors.EVENT_TYPES,
                                        "countries": sorted(config.allowed_countries())})
            if p == "/api/sources":
                return self._send(200, sources_info())
            if p == "/api/funds":
                return self._send(200, funds.state())
            if p == "/api/companies":
                return self._send(200, {"companies": companies.listing()})
            if p == "/api/runs":
                return self._send(200, {"runs": runs.all_runs()})
            if p == "/api/cv":
                return self._send(200, cvlib.state())
            if p == "/api/fit":
                return self._send(200, fitscore.state())
            if p == "/api/extras":  # applications, hiring managers, link-fixer results
                return self._send(200, {"applications": applications.state(), "hiring": hiring.state(),
                                        "links": joblinks.state(), "stages": applications.STAGES,
                                        "progress": applications.PROGRESS, **jobwork.state(),
                                        "postings": postings.state(), **coach.state(), "leads": leads.state(),
                                        "offers": offers.state(), "alerts": alerts.settings(),
                                        "backups": export.backups(), "backup_copy": export.copy_info(),
                                        "recruiters": recruiters.state(), "firms": firms.state(), "weekly": weekly.state()})
            if p == "/api/weekly":
                d = weekly.get(self._query().get("week", ""))
                return self._send(200, d) if d else self._send(404, {"error": "no digest for that week"})
            if p == "/api/export.xlsx":
                return self._download(export.workbook(), f"vc-tracker-{time.strftime('%Y-%m-%d')}.xlsx",
                                      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            if p == "/api/contacts":
                return self._send(200, {"contacts": contacts.listing()})
            if p == "/api/ics":
                q = self._query()
                if q.get("all"):
                    evts, name = ics.upcoming(), "vc-tracker-upcoming.ics"
                else:
                    kind = next((k for k in ("item", "app", "contact") if q.get(k)), None)
                    if not kind:
                        return self._send(400, {"error": "give item, app, contact or all"})
                    evts, name = ics.entries(kind, q[kind]), f"vc-tracker-{kind}-{q[kind]}.ics"
                    if evts is None:
                        return self._send(404, {"error": "not found"})
                if not evts:
                    return self._send(404, {"error": "Nothing with a date to put in a calendar."})
                return self._download(ics.build(evts).encode("utf-8"), name, "text/calendar; charset=utf-8")
            m = PREPFILE_RE.match(p)
            if m:
                path, name = jobwork.prep_file(m.group(1))
                if not path:
                    return self._send(404, {"error": "no prep pack for this job yet"})
                return self._download(path.read_bytes(), name,
                                      "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
            m = FILE_RE.match(p)
            if m:
                q = urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
                path, name = cvlib.file_for(m.group(1), int(m.group(2)), (q.get("f") or [None])[0])
                if not path or not path.exists():
                    return self._send(404, {"error": "file not found"})
                data = path.read_bytes()
                ctype = ("application/pdf" if path.suffix.lower() == ".pdf" else
                         "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Disposition",
                                 "attachment; filename*=UTF-8''" + urllib.parse.quote(name or path.name))
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if p == "/api/startups":
                items = [startups.to_json(i) for i in startups.load()]
                return self._send(200, {"items": items, **_state()})
            self._send(404, {"error": "not found"})
        self._guard(go)

    def do_PATCH(self):
        def go():
            p = self._path()
            m = ITEM_RE.match(p)
            if m:
                patch = {k: v for k, v in self._body().items() if k in ("applied", "status", "notes")}
                row = tracker.update_item(m.group(1), patch)
                if row is None:
                    return self._send(404, {"error": "item not found"})
                if "status" in patch and row.get("type") == "job":
                    applications.record_stage(row["id"], row["status"])
                return self._send(200, tracker.to_json(row))
            m = APP_RE.match(p)
            if m:
                return self._send(200, applications.update(m.group(1), self._body()))
            m = POSTING_RE.match(p)
            if m:
                if not self._body().get("open"):
                    return self._send(400, {"error": "only {open: true} is supported"})
                postings.mark_open(m.group(1))
                return self._send(200, {"ok": True})
            m = CONTACT_RE.match(p)
            if m:
                row = contacts.update(int(m.group(1)), self._body())
                return self._send(200, row) if row else self._send(404, {"error": "contact not found"})
            if p == "/api/alerts":
                return self._send(200, alerts.update(self._body()))
            if p == "/api/firms":
                b = self._body()
                return self._send(200, firms.set_notes(b.get("key"), b.get("name"), b.get("notes")))
            m = RECRUITER_RE.match(p)
            if m:
                row = recruiters.update(int(m.group(1)), self._body())
                return self._send(200, row) if row else self._send(404, {"error": "recruiter not found"})
            if p == "/api/offers":
                return self._send(200, offers.update_weights(self._body().get("weights") or {}))
            m = OFFER_RE.match(p)
            if m:
                if not any(r["id"] == m.group(1) and r["type"] == "job" for r in tracker.load()):
                    return self._send(404, {"error": "job not found"})
                return self._send(200, offers.update_offer(m.group(1), self._body()))
            m = MASTER_RE.match(p)
            if m:
                row = cvlib.update_master(int(m.group(1)), self._body())
                return self._send(200, row) if row else self._send(404, {"error": "not found"})
            m = STARTUP_RE.match(p)
            if m:
                patch = {k: v for k, v in self._body().items() if k in ("watch", "status", "notes")}
                row = startups.update_item(m.group(1), patch)
                if row is None:
                    return self._send(404, {"error": "startup not found"})
                return self._send(200, startups.to_json(row))
            self._send(404, {"error": "not found"})
        self._guard(go)

    def do_DELETE(self):
        def go():
            p = self._path()
            m = ITEM_RE.match(p)
            if m:
                if not tracker.delete_item(m.group(1)):
                    return self._send(404, {"error": "item not found"})
                return self._send(200, {"ok": True})
            m = WATCH_RE.match(p)
            if m:
                return self._send(200, {"ok": True}) if watchlist.remove(int(m.group(1))) \
                    else self._send(404, {"error": "not found"})
            m = CONTACT_RE.match(p)
            if m:
                return self._send(200, {"ok": True}) if contacts.delete(int(m.group(1))) \
                    else self._send(404, {"error": "contact not found"})
            m = RECRUITER_RE.match(p)
            if m:
                return self._send(200, {"ok": True}) if recruiters.delete(int(m.group(1))) \
                    else self._send(404, {"error": "recruiter not found"})
            m = PRACTICE_RE.match(p)
            if m and not m.group(2):
                return self._send(200, {"ok": True}) if coach.practice_delete(m.group(1)) \
                    else self._send(404, {"error": "not found"})
            m = OFFER_RE.match(p)
            if m:
                return self._send(200, {"ok": True}) if offers.remove_offer(m.group(1)) \
                    else self._send(404, {"error": "not found"})
            m = MASTER_RE.match(p)
            if m:
                return self._send(200, {"ok": True}) if cvlib.delete_master(int(m.group(1))) \
                    else self._send(404, {"error": "not found"})
            m = TAILORED_RE.match(p)
            if m:
                return self._send(200, {"ok": True}) if cvlib.delete_tailored(int(m.group(1))) \
                    else self._send(409, {"error": "not found, or still running"})
            m = STARTUP_RE.match(p)
            if m:
                if not startups.delete_item(m.group(1)):
                    return self._send(404, {"error": "startup not found"})
                return self._send(200, {"ok": True})
            self._send(404, {"error": "not found"})
        self._guard(go)

    def do_POST(self):
        def go():
            p = self._path()
            if p == "/api/items":
                b = self._body()
                if not str(b.get("title") or "").strip():
                    return self._send(400, {"error": "title is required"})
                row, err = tracker.add_item(b)
                if err:
                    return self._send(409, {"error": "This item is already in the tracker."})
                return self._send(200, tracker.to_json(row))
            if p == "/api/startups":
                b = self._body()
                if not str(b.get("company") or "").strip():
                    return self._send(400, {"error": "company is required"})
                row, err = startups.add_item(b)
                if err == "exists":
                    return self._send(409, {"error": "This startup round is already in the list."})
                if err:
                    return self._send(400, {"error": err})
                return self._send(200, startups.to_json(row))
            if p == "/api/cv/masters":
                b = self._body(limit=22_000_000)
                row = cvlib.add_master(b.get("kind"), b.get("name"), b.get("filename"), b.get("data"),
                                       bool(b.get("default")))
                return self._send(200, row)
            m = JOBACT_RE.match(p)
            if m and m.group(2) == "practice":
                b = self._body()
                n = max(3, min(10, int(b.get("n") or 6)))
                sid = coach.practice_start(m.group(1), str(b.get("focus") or "")[:500], n)
                return self._send(202, {"sid": sid}) if sid else self._send(404, {"error": "job not found"})
            if m and m.group(2) == "answers":
                b = self._body()
                ok = coach.answers_start(m.group(1), str(b.get("questions") or "")[:8000], str(b.get("job_text") or "")[:30000],
                                         max(30, min(500, int(b.get("words") or 150))))
                return self._send(202, {"ok": True}) if ok else self._send(404, {"error": "job not found"})
            ev = EVPREP_RE.match(p)
            if ev:
                return self._send(202, {"ok": True}) if coach.event_prep_start(ev.group(1)) \
                    else self._send(404, {"error": "event not found"})
            pm = PRACTICE_RE.match(p)
            if pm and pm.group(2) == "answer":
                b = self._body()
                return self._send(200, {"ok": True}) if coach.practice_answer(pm.group(1), int(b.get("i", -1)), b.get("answer")) \
                    else self._send(404, {"error": "question not found"})
            if pm and pm.group(2) == "grade":
                return self._send(202, {"ok": True}) if coach.practice_grade(pm.group(1)) \
                    else self._send(409, {"error": "This session is not ready for grading."})
            if p == "/api/leads":
                b = self._body()
                n = leads.run_async([str(i) for i in b.get("ids") or []][:100] or None, b.get("agent", True) is not False)
                if n < 0:
                    return self._send(409, {"error": "A startup check is already running."})
                return self._send(202, {"queued": n})
            if p == "/api/alerts/test":
                err = alerts.toast("Test from your job tracker", ["Strong-match alerts look like this.", "Click to open the Today tab."])
                return self._send(400, {"error": "Notification failed: " + err}) if err else self._send(200, {"ok": True})
            if p == "/api/backup":
                return self._send(200, {**export.backup(), "backups": export.backups(), "backup_copy": export.copy_info()})
            if p == "/api/weekly":
                return self._send(200, weekly.save(weekly.build()))
            if p == "/api/recruiters":
                return self._send(200, recruiters.add(self._body()))
            if p == "/api/recruiters/find":
                b = self._body()
                if not recruiters.find_async(str(b.get("countries") or ""), str(b.get("focus") or "")):
                    return self._send(409, {"error": "A recruiter search is already running."})
                return self._send(202, {"ok": True})
            if m and m.group(2) in ("gap", "salary", "prep"):
                b, jid = self._body(), m.group(1)
                if m.group(2) == "salary":
                    key = jobwork.salary_async(jid, bool(b.get("refresh")))
                    return self._send(202, {"key": key}) if key is not None else self._send(404, {"error": "job not found"})
                text = str(b.get("job_text") or "")[:30000]
                ok = (jobwork.gap_async(jid, text) if m.group(2) == "gap"
                      else jobwork.prep_async(jid, str(b.get("notes") or "")[:4000], text))
                return self._send(202, {"ok": True}) if ok else self._send(404, {"error": "job not found"})
            if p == "/api/postings/check":
                b = self._body()
                ids = [str(i) for i in b.get("ids") or []][:500]
                n = postings.check_async("all" if b.get("scope") == "all" else "tracked", ids or None)
                if n < 0:
                    return self._send(409, {"error": "A posting check is already running."})
                return self._send(202, {"queued": n})
            if p == "/api/contacts":
                return self._send(200, contacts.add(self._body()))
            if m:
                if m.group(2) == "hiring":
                    ok = hiring.find_async(m.group(1))
                else:
                    ok = any(r["id"] == m.group(1) for r in tracker.load())
                    if ok:
                        joblinks.fix_async([m.group(1)])
                return self._send(202, {"ok": True}) if ok else self._send(404, {"error": "job not found"})
            if p == "/api/fit":
                b = self._body()
                if fitscore.running():
                    return self._send(409, {"error": "Fit scoring is already running."})
                if not cvlib.default_master("cv"):
                    return self._send(400, {"error": "Upload a master CV first (CV & letters tab)."})
                ids = fitscore.unscored_ids() if b.get("scope") == "unscored" else [str(i) for i in b.get("ids") or []]
                ids = ids[:500]
                if ids:
                    fitscore.score_async(ids)
                return self._send(202, {"queued": len(ids)})
            if p == "/api/funds/refresh":
                return self._send(202, {"ok": True}) if funds.refresh_async() \
                    else self._send(409, {"error": "Fund news are already being checked."})
            if p == "/api/watchlist/fill":
                return self._send(202, {"ok": True}) if watchfill.run_async() \
                    else self._send(409, {"error": "The watchlist is already being filled."})
            if p == "/api/watchlist":
                b = self._body()
                try:
                    return self._send(200, watchlist.add(b.get("name"), b.get("website"), b.get("kind"),
                                                         b.get("careers_url") or ""))
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
            if p == "/api/companies/people":
                b = self._body()
                return self._send(202, {"ok": True}) if companies.find_people_async(str(b.get("key") or "")) \
                    else self._send(404, {"error": "company not found"})
            if p == "/api/settings/linkedin":
                from .fetchers import linkedin_mail
                b = self._body()
                user, pw = str(b.get("user") or "").strip(), str(b.get("password") or "").strip()
                if b.get("disconnect"):
                    save_env({"LINKEDIN_IMAP_USER": "", "LINKEDIN_IMAP_PASS": ""})
                    return self._send(200, {"ok": True})
                if not user or not pw:
                    return self._send(400, {"error": "Give your Gmail address and a Gmail app password."})
                err = linkedin_mail.test_login(user, pw)
                if err:
                    return self._send(400, {"error": "Gmail login failed: " + err})
                save_env({"LINKEDIN_IMAP_USER": user, "LINKEDIN_IMAP_PASS": pw.replace(" ", "")})
                return self._send(200, {"ok": True})
            if p == "/api/cv/profile":
                b = self._body()
                try:
                    return self._send(200, cvprofile.get(bool(b.get("refresh"))))
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
            if p == "/api/tailor":
                b = self._body()
                def num(v):
                    try:
                        return int(v)
                    except (TypeError, ValueError):
                        return None
                row = cvlib.start_tailor(str(b.get("job_id") or ""), num(b.get("cv_id")), num(b.get("cover_id")),
                                         b.get("make") or [], str(b.get("job_text") or "")[:30000],
                                         str(b.get("notes") or "")[:4000])
                return self._send(202, row)
            if p == "/api/refresh":
                b = self._body()
                code, body = start_refresh(str(b.get("mode") or "jobs"), b.get("filters"))
                return self._send(code, body)
            self._send(404, {"error": "not found"})
        self._guard(go)


class Server(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second process silently share the port; refuse instead.
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m app.server")
    ap.add_argument("--port", type=int, default=config.TRACKER_PORT)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args(argv)
    tracker.check_pending()
    startups.check_pending()
    cvlib.mark_interrupted()
    jobwork.mark_interrupted()
    postings.STORE.change(lambda d: d.__setitem__("running", ""))
    leads.STORE.change(lambda d: d.__setitem__("running", ""))
    recruiters.STORE.change(lambda d: d.__setitem__("running", ""))
    coach.mark_interrupted()
    try:
        if tracker.ensure_migrated():
            print("tracker.csv migrated to the v3 columns (sectors, city, event type/cost/time).", flush=True)
    except tracker.TrackerLockedError as e:
        print(f"Could not migrate tracker.csv yet: {e}", flush=True)
    try:
        httpd = Server(("127.0.0.1", args.port), Handler)
    except OSError as e:
        print(f"Cannot listen on port {args.port} ({e}). Is the tracker already running? "
              f"Open http://localhost:{args.port} or set TRACKER_PORT in .env.", flush=True)
        raise SystemExit(1)
    url = f"http://localhost:{args.port}"
    print(f"Job Tracker running at {url}  (Ctrl+C to stop)", flush=True)
    if not args.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
