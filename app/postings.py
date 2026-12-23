"""Closed-posting checker: is a job's posting still open? Free page checks, no agent.

closed  = HTTP 404/410, a "no longer accepting applications"-type message on the page, or a posting link that
          now redirects to a careers / listing page.
open    = the page loads and shows none of that.
unknown = blocked (403/429), timeouts, or pages that only load with JavaScript.
A closed job only gets a tag: nothing is deleted. "Still open" (manual) stops later checks from re-tagging it,
unless the page returns 404/410.

State: data/postings.json {"jobs": {job_id: {status, reason, checked, manual?}}, "running": "<started>"|""}

Workday, Ashby, SmartRecruiters, Greenhouse and Lever links are checked through their public job APIs (pages of
those load with JavaScript or answer bots wrongly); everything else by loading the page.

CLI (daily.ps1 runs --active after each jobs search, before fit scoring):
  python -m app.postings --active      every job not already closed
  python -m app.postings --tracked     jobs you gave a status or ticked (not Rejected / Withdrawn)
  python -m app.postings --all         every job, closed ones included
"""
import argparse
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from . import joblinks, tracker
from .config import DATA_DIR
from .fetchers.http import UA, _decode_body
from .store import Store

STORE = Store(DATA_DIR / "postings.json")
PARALLEL = 8
MAX_BYTES = 800_000
CLOSED_STAGES = {"Rejected", "Withdrawn"}
CLOSED_TEXT = re.compile("|".join([
    r"no longer accepting applications", r"(job|position|posting|role|vacancy|opening)( you are looking for)? (is|has) (no longer|not) (available|active|open)",
    r"(job|position|posting|vacancy|role) (has been|was|is) (closed|filled|removed|expired|deleted)", r"this (job|position|posting|vacancy) (has )?expired",
    r"applications (are|have) (now )?closed", r"no longer (available|open|active)", r"job not found", r"position (has been )?filled",
    r"stelle ist (leider )?(nicht mehr|bereits) (verfügbar|besetzt|aktiv|online)", r"(stellenanzeige|stellenangebot|anzeige) (ist )?(nicht mehr|abgelaufen)",
    r"nicht mehr verfügbar", r"bereits besetzt", r"offre (n'est plus|n’est plus) (disponible|active|en ligne)", r"cette offre (a été pourvue|est expirée)",
    r"vacature is (niet meer beschikbaar|gesloten|vervuld)", r"oferta (ya )?no (está )?disponible", r"annuncio (non è più|scaduto)",
]), re.I)
JS_ONLY = ("myworkdayjobs.com", "ashbyhq.com", "linkedin.com/jobs/view", "smartrecruiters.com", "successfactors", "taleo.net", "icims.com")


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def state() -> dict:
    d = STORE.load()
    running = d.get("running") or ""
    try:
        if running and time.time() - datetime.strptime(running, "%Y-%m-%d %H:%M").timestamp() > 45 * 60:
            running = ""  # a crashed check does not block forever
    except ValueError:
        running = ""
    return {"jobs": d.get("jobs") or {}, "running": bool(running)}


def classify(url, status, final_url, text):
    """(status, reason) from what the page returned. Pure function, easy to test."""
    if status in (404, 410):
        return "closed", f"the page returns HTTP {status}"
    if status in (401, 403, 429) or status >= 500:
        return "unknown", f"the site blocked the check (HTTP {status})"
    if status != 200:
        return "unknown", f"HTTP {status}"
    m = CLOSED_TEXT.search(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text or "")))
    if m:
        return "closed", f"the page says “{m.group(0)}”"
    moved = final_url and final_url.rstrip("/") != (url or "").rstrip("/")
    if moved and re.search(r"login|signin|sign-in|authwall|consent|captcha", final_url, re.I):
        return "unknown", "the site asks for a login; open the link to check"
    if moved and joblinks.kind(url) == "posting" and (joblinks.kind(final_url) != "posting" or "error=true" in final_url):
        return "closed", "the posting link now redirects to a careers page"
    if any(h in (url or "").lower() for h in JS_ONLY):
        return "unknown", "this site loads jobs with JavaScript; open the link to check"
    return "open", ""


def fetch(url, accept="text/html,*/*;q=0.8", limit=MAX_BYTES):
    """(status, final_url, text). Never raises."""
    req = urllib.request.Request(urllib.parse.quote(url, safe=":/?#[]@!$&'()*+,;=%~"),
                                 headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9,de;q=0.8",
                                          "Accept": accept, "Accept-Encoding": "gzip, deflate"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = _decode_body(r.read(limit), r.headers.get("Content-Encoding", ""))
            return r.status, r.geturl(), raw.decode(r.headers.get_content_charset() or "utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, url, ""
    except Exception as e:  # noqa: BLE001
        return 0, url, str(e)


# ---------------------------------------------------------------- public job APIs (free, more reliable than pages)
_ashby_boards = {}   # org -> page text of its public job board (or None), cached for one check run
_ashby_lock = threading.Lock()


def _ashby_board(org):
    with _ashby_lock:
        if org not in _ashby_boards:
            st, _, text = fetch(f"https://api.ashbyhq.com/posting-api/job-board/{org}", "application/json", 12_000_000)
            _ashby_boards[org] = text if st == 200 else None
        return _ashby_boards[org]


def api_check(url):
    """(status, reason) from the applicant-tracking system's public API, or None when the URL is not one of them
    or the API gave no clear answer. Workday, Ashby, SmartRecruiters, Greenhouse and Lever."""
    u = url.strip()
    m = re.match(r"https://([^./]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([^/?#]+)/job/([^?#]+)", u)
    if m:
        st, _, text = fetch(f"https://{m[1]}.{m[2]}.myworkdayjobs.com/wday/cxs/{m[1]}/{m[3]}/job/{m[4]}", "application/json")
        if st == 200 and '"jobPostingInfo"' in text:
            return "open", ""
        if st in (404, 410):
            return "closed", "Workday says this posting no longer exists"
        return None
    m = re.match(r"https://jobs\.ashbyhq\.com/([^/?#]+)/([0-9a-f-]{36})", u, re.I)
    if m:
        board = _ashby_board(m[1])
        if board is None:
            return None
        return ("open", "") if m[2].lower() in board.lower() else ("closed", f"no longer on {m[1]}'s Ashby job board")
    m = re.match(r"https://(?:jobs|careers)\.smartrecruiters\.com/([^/?#]+)/(\d{6,})", u, re.I)
    if m:
        st, _, text = fetch(f"https://api.smartrecruiters.com/v1/companies/{m[1]}/postings/{m[2]}", "application/json")
        if st in (404, 410):
            return "closed", "SmartRecruiters says this posting no longer exists"
        if st == 200:
            return ("closed", "SmartRecruiters marks this posting inactive") if re.search(r'"active"\s*:\s*false', text) else ("open", "")
        return None
    m = re.match(r"https://(?:job-boards|boards)(\.eu)?\.greenhouse\.io/([^/?#]+)/jobs/(\d+)", u, re.I)
    if m:
        st, _, _ = fetch(f"https://boards-api{m[1] or ''}.greenhouse.io/v1/boards/{m[2]}/jobs/{m[3]}", "application/json")
        return ("open", "") if st == 200 else ("closed", "Greenhouse says this posting no longer exists") if st == 404 else None
    m = re.match(r"https://jobs(\.eu)?\.lever\.co/([^/?#]+)/([0-9a-f-]{36})", u, re.I)
    if m:
        st, _, _ = fetch(f"https://api{m[1] or ''}.lever.co/v0/postings/{m[2]}/{m[3]}", "application/json")
        return ("open", "") if st == 200 else ("closed", "Lever says this posting no longer exists") if st == 404 else None
    return None


def check_one(job):
    url = (job.get("url") or "").strip()
    if not re.match(r"^https?://", url, re.I):
        return {"status": "unknown", "reason": "no link", "checked": _now()}
    api = api_check(url)
    if api:
        res = {"status": api[0], "reason": api[1], "checked": _now(), "via": "api"}
        if api[0] == "open" and "ashbyhq.com" in url:
            st, _, _ = fetch(url)  # Ashby can list a job whose hosted page is switched off
            if st in (404, 410):
                res.update(link_broken=True, reason="open (still on the firm's job board), but this link is broken")
        return res
    st, final, text = fetch(url)
    if st == 0:
        return {"status": "unknown", "reason": "could not load the page: " + text[:120], "checked": _now()}
    status, reason = classify(url, st, final, text)
    return {"status": status, "reason": reason, "checked": _now(), "via": "page"}


def targets(scope="tracked", ids=None):
    jobs = [r for r in tracker.load() if r["type"] == "job"]
    if ids:
        want = set(ids)
        return [r for r in jobs if r["id"] in want]
    if scope == "all":
        return jobs
    if scope == "active":  # every job not already closed (daily, after each jobs search)
        prev = state()["jobs"]
        return [r for r in jobs if r.get("status") not in CLOSED_STAGES and (prev.get(r["id"]) or {}).get("status") != "closed"]
    return [r for r in jobs if (r.get("status") or tracker.is_ticked(r.get("applied"))) and r.get("status") not in CLOSED_STAGES]


def check(jobs, log=print) -> dict:
    prev = state()["jobs"]
    STORE.change(lambda d: d.__setitem__("running", _now()))
    _ashby_boards.clear()
    counts = {"open": 0, "closed": 0, "unknown": 0, "kept": 0}
    try:
        with ThreadPoolExecutor(max_workers=PARALLEL) as ex:
            results = dict(zip([j["id"] for j in jobs], ex.map(check_one, jobs)))
        def save(d):
            js = d.setdefault("jobs", {})
            for jid, res in results.items():
                old = prev.get(jid) or {}
                if old.get("manual") and not res["reason"].startswith("the page returns HTTP 4"):
                    js[jid] = {**old, "checked": res["checked"]}  # the user said it is still open
                    counts["kept"] += 1
                    continue
                if old.get("status") == "closed" and (res["status"] == "unknown" or (old.get("via") == "fixer" and res.get("via") != "api")):
                    res = {**old, "checked": res["checked"]}  # do not lose a closed finding to a blocked re-check
                if res["status"] == "closed" and old.get("status") != "closed":
                    res["closed_on"] = res["checked"][:10]
                elif res["status"] == "closed":
                    res["closed_on"] = old.get("closed_on") or res["checked"][:10]
                js[jid] = res
                counts[res["status"]] += 1
        STORE.change(save)
    finally:
        STORE.change(lambda d: d.__setitem__("running", ""))
    log(f"posting check: {len(jobs)} job(s): {counts['open']} open, {counts['closed']} closed, "
        f"{counts['unknown']} unknown" + (f", {counts['kept']} marked open by you" if counts["kept"] else ""))
    return counts


def check_async(scope="tracked", ids=None) -> int:
    if state()["running"]:
        return -1
    jobs = targets(scope, ids)
    if jobs:
        STORE.change(lambda d: d.__setitem__("running", _now()))
        threading.Thread(target=check, args=(jobs,), daemon=True).start()
    return len(jobs)


def mark_closed(job_id, reason) -> None:
    """Closed on other evidence (the link-fixer found the firm's own posting closed or gone)."""
    def go(d):
        old = d.setdefault("jobs", {}).get(job_id) or {}
        if old.get("manual"):
            return
        d["jobs"][job_id] = {"status": "closed", "reason": reason[:240], "checked": _now(), "via": "fixer",
                             "closed_on": old.get("closed_on") if old.get("status") == "closed" else _now()[:10]}
    STORE.change(go)


def closed_ids() -> set:
    return {j for j, p in state()["jobs"].items() if p.get("status") == "closed"}


def mark_open(job_id) -> None:
    STORE.change(lambda d: d.setdefault("jobs", {}).__setitem__(
        job_id, {"status": "open", "reason": "you marked it as still open", "manual": True, "checked": _now()}))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.postings")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--tracked", action="store_true")
    g.add_argument("--all", action="store_true")
    g.add_argument("--active", action="store_true", help="every job not already closed")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    jobs = targets("all" if a.all else "active" if a.active else "tracked")
    if not jobs:
        print("posting check: no jobs to check")
        return 0
    check(jobs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
