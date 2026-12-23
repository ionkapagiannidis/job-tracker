"""Does a job's link open the hiring firm's own posting? And the link-fixer for the ones that don't.

kind(url) -> "posting" | "listing" | "unknown"   (URL shape, code only, free)
link_state(job) -> "posting"   the firm's own posting (its careers site or applicant-tracking system)
                   "board"     one posting, but on a job board / aggregator (eFinancialCareers, venturecapitalcareers...)
                   "recruiter" a recruiter's ad that does not name the firm: there is no firm page to find
                   "listing" | "unknown"
fix(job_ids) runs the job-link-fixer agent (Sonnet + web, ~10 jobs per call) for jobs that need it (board,
listing, unknown, or a broken link) and replaces the link only with the firm's own posting, after a free check
that it is open. The old link is kept in data/link_fix.json (shown as "board copy"). If the firm's own posting
is closed or gone, the job is tagged closed (app.postings). Runs after each jobs search on that search's new jobs,
on the "Fix link" button, and with --all for a one-time clean-up.
"""
import json
import os
import re
import threading
from urllib.parse import urlparse

from . import claude_agent, tracker
from .config import DATA_DIR

MODEL = os.environ.get("LINK_MODEL") or "sonnet"
BATCH = 10
STATE = DATA_DIR / "link_fix.json"   # {job_id: {status, note, old_url, checked}}
_lock = threading.RLock()

# ATS / board URL shapes that point at ONE posting
POSTING = [
    r"greenhouse\.io/.+/jobs/\d+", r"[?&]gh_jid=\d+", r"lever\.co/[^/]+/[0-9a-f-]{20,}", r"ashbyhq\.com/[^/]+/[0-9a-f-]{20,}",
    r"myworkdayjobs\.com/.+/job/", r"workable\.com/.*j/[0-9A-F]{6,}", r"apply\.workable\.com/[^/]+/j/",
    r"jobs\.personio\.\w+/job/\d+", r"recruitee\.com/o/[^/?#]+", r"smartrecruiters\.com/[^/]+/\d{6,}",
    r"teamtailor\.com/jobs/\d+", r"join\.com/companies/[^/]+/\d+", r"bamboohr\.com/careers/\d+",
    r"breezy\.hr/p/", r"pinpointhq\.com/.*/postings/", r"hibob\.com/.*/jobs/", r"/jobs/view/\d+",
    r"arbeitnow\.com/jobs/companies/[^/]+/[^/?#]+", r"thehub\.io/jobs/[0-9a-f]{20,}", r"getro\.com/companies/.+/jobs/",
    r"/companies/[^/]+/jobs/\d+", r"efinancialcareers\.[^/]+/jobs-[^/?#]+\.id\d+", r"arbeitsagentur\.de/jobsuche/jobdetail/",
    r"welcometothejungle\.com/.+/jobs/[^/?#]+", r"berlinstartupjobs\.com/[^/]+/[^/]+/?$",
    r"/(job|jobs|careers|career|vacancies|vacancy|positions|position|openings|stellenangebote|stellen)/[^/?#]*\d[^/?#]*",
    r"/(job|jobs|careers|vacancies|positions|openings|join-us|apply)/[a-z0-9]+(?:-[a-z0-9]+){2,}/?$",
]
POSTING_RE = [re.compile(p, re.I) for p in POSTING]
# pages that list many jobs or are a company's careers home
LISTING_RE = re.compile(
    r"^/?$|^/(en|de|fr|nl|es|it)/?$|/(careers?|jobs?|join-?us|work-with-us|vacancies|open-positions|positions|"
    r"openings|team|about|people|karriere|stellenangebote)/?$|[?&](q|query|keyword|search|department|location)=", re.I)
BOARD_HOSTS = ("linkedin.com/jobs/search", "indeed.", "glassdoor.", "stepstone.", "monster.", "jobteaser.com/en/job-offers?",
               "michaelpage.", "englishjobs.de/in/", "iamexpat.nl/career/jobs-")


# job boards / aggregators / recruiters that show a copy of one posting: not the firm's own hiring page
BOARD_COPY = ("efinancialcareers.", "venturecapitalcareers.com", "startupandvc.com", "arbeitnow.com", "jobteaser.com",
              "arbeitsagentur.de", "per-people.com", "berlinstartupjobs.com", "thehub.io", "welcometothejungle.com",
              "getro.com", "linkedin.com/jobs", "indeed.", "glassdoor.", "stepstone.", "englishjobs.de", "iamexpat.nl",
              "jobs.ch", "eurobrussels.com", "otta.com", "wellfound.com", "builtin.com", "jobleads.", "xing.com/jobs",
              "experteer.", "jooble.", "simplyhired.", "talent.com", "adzuna.", "efinancial")
# recruiter ads that hide the firm: "Confidential German family office", "UK mid-market PE fund (via PER)"
ANON_RE = re.compile(r"\bvia\b|confidential|undisclosed|anonymous|^(an? )?(active|established|emerging|entrepreneurial|european|"
                     r"global|international|independent|pan-european|leading|large|growing|renowned|well-known|top[- ]tier|"
                     r"(lower |upper )?mid-market|[a-z]+-(based|headquartered))\b", re.I)


def is_board(url: str) -> bool:
    u = (url or "").lower()
    return any(b in u for b in BOARD_COPY)


def anonymous(org: str) -> bool:
    return bool(ANON_RE.search((org or "").strip()))


def link_state(r) -> str:
    k = kind(r.get("url"))
    if k == "posting" and is_board(r.get("url")):
        return "recruiter" if anonymous(r.get("organization")) else "board"
    return k


def kind(url: str) -> str:
    u = (url or "").strip()
    if not re.match(r"^https?://", u, re.I):
        return "unknown"
    p = urlparse(u)
    if any(b in u.lower() for b in BOARD_HOSTS) and (p.query or LISTING_RE.search(p.path)):
        return "listing"
    if any(r.search(u) for r in POSTING_RE):
        return "posting"
    if LISTING_RE.search(p.path + (("?" + p.query) if p.query else "")):
        return "listing"
    last = [s for s in p.path.split("/") if s]
    seg = last[-1] if last else ""
    # a specific last path part: a long slug ("private-equity-analyst-intern-paris") or a long numeric / uuid id
    if len(re.findall(r"[a-z0-9]+", seg, re.I)) >= 3 and "-" in seg or re.search(r"\d{5,}|[0-9a-f]{8}-[0-9a-f]{4}", seg, re.I):
        return "posting"
    return "unknown"


# ---------------------------------------------------------------- fixer state
def _load() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(d) -> None:
    tmp = STATE.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, STATE)


def state() -> dict:
    with _lock:
        return _load()


def _set(updates: dict) -> None:
    with _lock:
        d = _load()
        d.update(updates)
        _save(d)


SCHEMA = {"type": "object", "properties": {"results": {"type": "array", "items": {"type": "object", "properties": {
    "id": {"type": "string"}, "posting_url": {"type": ["string", "null"]},
    "status": {"type": "string", "enum": ["found", "closed", "not_found"]}, "note": {"type": ["string", "null"]}},
    "required": ["id", "status"]}}}, "required": ["results"]}


def needs_fix(r, broken=frozenset()) -> bool:
    return r.get("type") == "job" and (link_state(r) in ("board", "listing", "unknown") or r["id"] in broken)


def broken_ids() -> set:
    from . import postings
    return {j for j, p in postings.state()["jobs"].items() if p.get("link_broken")}


def fix(job_ids, log=print) -> int:
    rows = {r["id"]: r for r in tracker.load() if r["type"] == "job"}
    ids = [i for i in dict.fromkeys(job_ids) if i in rows]
    if not ids:
        return 0
    _set({i: {"status": "checking", "old_url": rows[i]["url"]} for i in ids})
    fixed = 0
    for k in range(0, len(ids), BATCH):
        batch = ids[k:k + BATCH]
        jobs = [{"id": i, "title": rows[i]["title"], "organization": rows[i]["organization"],
                 "location": rows[i]["location"], "current_link": rows[i]["url"], "source": rows[i]["source"],
                 "why": ("a job-board copy: find the firm's own posting" if link_state(rows[i]) == "board"
                         else "the link is broken" if kind(rows[i]["url"]) == "posting" else "not a single posting")}
                for i in batch]
        try:
            data, cost = claude_agent.run("job-link-fixer", "Find the posting page for each job:\n" +
                                          json.dumps(jobs, ensure_ascii=False, indent=0) + "\n\nReturn only the JSON.",
                                          SCHEMA, MODEL, tools=("WebSearch", "WebFetch"), timeout=15 * 60)
        except Exception as e:  # noqa: BLE001
            log(f"link-fixer: batch failed: {e}")
            _set({i: {"status": "failed", "note": str(e)[:200], "old_url": rows[i]["url"]} for i in batch})
            continue
        from . import postings
        res = {r["id"]: r for r in data.get("results") or [] if r.get("id") in batch}
        updates, new_urls = {}, {}
        for i in batch:
            r = res.get(i) or {"status": "not_found", "note": "no answer"}
            url = (r.get("posting_url") or "").strip()
            note = (r.get("note") or "")[:300]
            if r["status"] == "found" and url and re.match(r"^https?://", url, re.I) and kind(url) != "listing" \
                    and not is_board(url) and url != rows[i]["url"]:
                chk = postings.check_one({"url": url})  # free: is the firm's page really there and open?
                if chk["status"] == "closed":
                    postings.mark_closed(i, "the firm's own posting is closed: " + chk["reason"])
                    updates[i] = {"status": "closed", "note": f"{url}: {chk['reason']}", "old_url": rows[i]["url"]}
                    continue
                new_urls[i] = url
                updates[i] = {"status": "fixed", "note": note, "old_url": rows[i]["url"]}
            elif r["status"] == "closed":
                postings.mark_closed(i, "the link-fixer found it closed: " + (note or "no longer on the firm's site"))
                updates[i] = {"status": "closed", "note": note, "old_url": rows[i]["url"]}
            else:
                updates[i] = {"status": "not_found", "note": note or ("only job-board copies found" if url else ""),
                              "old_url": rows[i]["url"]}
        if new_urls:
            tracker.set_urls(new_urls)
            fixed += len(new_urls)
            # record the new links' open status (and clear an old "link broken" flag)
            postings.check([x for x in tracker.load() if x["id"] in new_urls], log=lambda *_: None)
        _set(updates)
        log(f"link-fixer: {len(new_urls)}/{len(batch)} links replaced (${cost:.2f})")
    return fixed


def fix_async(job_ids):
    threading.Thread(target=fix, args=(list(job_ids),), daemon=True).start()


def main(argv=None) -> int:
    import argparse
    import sys
    ap = argparse.ArgumentParser(prog="python -m app.joblinks")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--run-id")
    g.add_argument("--all", action="store_true", help="every job that needs it (one-time clean-up)")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    from . import postings
    broken, closed = broken_ids(), postings.closed_ids()
    ids = [r["id"] for r in tracker.load() if (a.all or r.get("run") == str(a.run_id)) and needs_fix(r, broken)
           and r["id"] not in closed and r.get("status") not in ("Rejected", "Withdrawn")]
    print(f"{len(ids)} job(s) whose link is not the firm's own open posting")
    fix(ids)
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
