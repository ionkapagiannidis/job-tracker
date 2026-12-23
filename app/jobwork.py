"""On-demand job tools, each started by a button (never automatically):

- CV gap analysis (cv-gap-analyst, Sonnet): the posting's requirements vs the default master CV. Every piece of
  evidence must be a quote from the master CV: a code check drops quotes it cannot find there and marks the
  requirement "unverified".                                               -> data/cv/gaps.json  {job_id: {...}}
- Salary benchmark (salary-benchmarker, Sonnet + web): pay range for sector + level + city, cached by that key,
  so every job with the same key shows it for free.                       -> data/salary.json   {key: {...}}
- Interview prep pack (interview-prep, Sonnet + web): firm research, people, likely questions, your stories
  (CV facts only), a case / deal-pitch outline, questions to ask. Saved as Word. -> data/prep.json + data/prep/<job_id>/
"""
import hashlib
import json
import os
import re
import threading
from datetime import datetime

from . import claude_agent, cvlib, docx_edit, hiring, tracker, applications
from .config import DATA_DIR
from .store import Store

GAPS = Store(DATA_DIR / "cv" / "gaps.json")
SALARY = Store(DATA_DIR / "salary.json")
PREP = Store(DATA_DIR / "prep.json")
PREP_DIR = DATA_DIR / "prep"
GAP_MODEL = os.environ.get("GAP_MODEL") or "sonnet"
SALARY_MODEL = os.environ.get("SALARY_MODEL") or "sonnet"
PREP_MODEL = os.environ.get("PREP_MODEL") or "sonnet"

SN = {"type": ["string", "null"]}
NN = {"type": ["number", "null"]}
GAP_SCHEMA = {"type": "object", "properties": {
    "summary": {"type": "string"},
    "match": {"type": "string", "enum": ["strong", "good", "partial", "weak"]},
    "requirements": {"type": "array", "items": {"type": "object", "properties": {
        "requirement": {"type": "string"}, "importance": {"type": "string", "enum": ["must", "nice"]},
        "status": {"type": "string", "enum": ["covered", "partial", "missing"]},
        "evidence": SN, "framing": SN}, "required": ["requirement", "status"]}},
    "strengths": {"type": "array", "items": {"type": "string"}},
    "prepare": {"type": "array", "items": {"type": "string"}},
    "posting_read": {"type": "boolean"}}, "required": ["summary", "match", "requirements"]}
SALARY_SCHEMA = {"type": "object", "properties": {
    "currency": {"type": "string"}, "base_low": NN, "base_median": NN, "base_high": NN,
    "bonus_note": SN, "summary": {"type": "string"},
    "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
    "sources": {"type": "array", "items": {"type": "object", "properties": {"url": {"type": "string"}, "what": SN},
                                           "required": ["url"]}}},
    "required": ["currency", "summary", "confidence", "sources"]}
PREP_SCHEMA = {"type": "object", "properties": {
    "markdown": {"type": "string"}, "sources": {"type": "array", "items": {"type": "string"}}},
    "required": ["markdown"]}


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _job(job_id):
    return next((r for r in tracker.load() if r["id"] == job_id and r["type"] == "job"), None)


def _job_info(job):
    return {k: job.get(k) for k in ("title", "organization", "category", "level", "location", "city", "country",
                                    "languages", "deadline", "url")}


def _cv():
    m = cvlib.default_master("cv")
    if not m:
        raise ValueError("Upload a master CV first (CV & letters tab).")
    text = cvlib.master_text(m)
    return m, text, hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def state() -> dict:
    return {"gaps": GAPS.load(), "salary": SALARY.load(), "prep": PREP.load()}


def mark_interrupted() -> None:
    """At server start: anything left 'running' by a stopped server is failed."""
    for st in (GAPS, SALARY, PREP):
        def fix(d):
            for v in d.values():
                if isinstance(v, dict) and v.get("status") == "running":
                    v.update(status="failed", error="interrupted: the tracker was stopped while this ran")
        st.change(fix)


def _start(store, key, target, *args):
    if (store.get(key) or {}).get("status") == "running":
        return
    store.set(key, {"status": "running", "started": _now()})
    threading.Thread(target=target, args=args, daemon=True).start()


# ---------------------------------------------------------------- CV gap analysis
_W = re.compile(r"[^\w€$%]+", re.U)


def _norm(s):
    return _W.sub(" ", (s or "").lower()).strip()


def quote_in_cv(quote, cv_text) -> bool:
    """A quote counts if it (or its first 12 words, for long quotes) appears in the CV, ignoring case and punctuation."""
    q, cv = _norm(quote), _norm(cv_text)
    if len(q) < 4:
        return False
    if q in cv:
        return True
    words = q.split()
    return len(words) > 12 and " ".join(words[:12]) in cv


def check_gaps(data, cv_text):
    """Drop evidence that is not in the master CV; such requirements become 'unverified'. Returns how many."""
    n = 0
    for r in data.get("requirements") or []:
        ev = (r.get("evidence") or "").strip()
        if r.get("status") in ("covered", "partial") and not (ev and quote_in_cv(ev, cv_text)):
            r["dropped_evidence"], r["evidence"], r["status"] = ev or None, None, "unverified"
            n += 1
    return n


def _gap(job, job_text):
    try:
        m, cv_text, cv_hash = _cv()
        posting = (f"POSTING TEXT (pasted by the user):\n{job_text}" if job_text.strip() else
                   f"Read the posting with WebFetch: {job.get('url') or '(no link)'}. If it cannot be read, work from "
                   "the title, level and firm, and set posting_read to false.")
        prompt = ("MASTER CV (the only truth about the user):\n" + cv_text + "\n\nJOB:\n" +
                  json.dumps(_job_info(job), ensure_ascii=False) + "\n\n" + posting + "\n\nReturn only the JSON.")
        data, cost = claude_agent.run("cv-gap-analyst", prompt, GAP_SCHEMA, GAP_MODEL, tools=("WebFetch",),
                                      timeout=10 * 60)
        dropped = check_gaps(data, cv_text)
        GAPS.set(job["id"], {**data, "status": "done", "cv_id": m["id"], "cv_name": m["name"], "cv_hash": cv_hash,
                             "unverified": dropped, "cost_usd": cost, "done_at": _now()})
    except Exception as e:  # noqa: BLE001
        GAPS.set(job["id"], {"status": "failed", "error": str(e)[:300], "done_at": _now()})


def gap_async(job_id, job_text="") -> bool:
    job = _job(job_id)
    if job is None:
        return False
    _cv()  # fail fast (ValueError -> 400) without a master CV
    _start(GAPS, job_id, _gap, job, job_text or "")
    return True


# ---------------------------------------------------------------- salary benchmark
def salary_key(job) -> str:
    where = (job.get("city") or job.get("country") or "").strip()
    return "|".join(x.strip().lower() for x in (job.get("category") or "", job.get("level") or "", where))


def _salary(key, job):
    try:
        info = {"sector": job.get("category"), "level": job.get("level") or "not stated",
                "example_title": job.get("title"), "city": job.get("city"), "country": job.get("country")}
        data, cost = claude_agent.run("salary-benchmarker", "Benchmark the pay for this kind of role:\n" +
                                      json.dumps(info, ensure_ascii=False) + "\n\nReturn only the JSON.",
                                      SALARY_SCHEMA, SALARY_MODEL, tools=("WebSearch", "WebFetch"), timeout=10 * 60)
        data["sources"] = [s for s in data.get("sources") or [] if re.match(r"^https?://", s.get("url") or "")]
        if not data["sources"]:
            data["confidence"] = "low"
        lo, hi = data.get("base_low"), data.get("base_high")
        if lo is not None and hi is not None and lo > hi:
            data["base_low"], data["base_high"] = hi, lo
        SALARY.set(key, {**data, "status": "done", "label": " · ".join(x for x in (info["sector"], job.get("level"),
                         job.get("city") or job.get("country")) if x), "cost_usd": cost, "done_at": _now()})
    except Exception as e:  # noqa: BLE001
        SALARY.set(key, {"status": "failed", "error": str(e)[:300], "done_at": _now()})


def salary_async(job_id, refresh=False):
    """Returns the key, or None if the job is unknown. A finished benchmark is reused unless refresh."""
    job = _job(job_id)
    if job is None:
        return None
    key = salary_key(job)
    if refresh or (SALARY.get(key) or {}).get("status") not in ("done", "running"):
        _start(SALARY, key, _salary, key, job)
    return key


# ---------------------------------------------------------------- interview prep pack
def _prep(job, notes, job_text):
    try:
        m, cv_text, _ = _cv()
        app = applications.state().get(job["id"]) or {}
        people = (hiring.state().get(job["id"]) or {}).get("people") or []
        ctx = {"job": _job_info(job), "stage": job.get("status") or "", "next_step": app.get("next_step") or "",
               "next_date": app.get("next_date") or "",
               "people_found": [{k: p.get(k) for k in ("name", "role", "linkedin_url", "why")} for p in people][:4]}
        prompt = ("MASTER CV (the only truth about the user; never claim anything that is not in it):\n" + cv_text +
                  "\n\nCONTEXT:\n" + json.dumps(ctx, ensure_ascii=False, indent=1) +
                  (f"\n\nPOSTING TEXT (pasted by the user):\n{job_text}" if job_text.strip() else "") +
                  (f"\n\nNOTES FROM THE USER (what the interview is about; steer emphasis only):\n{notes}" if notes.strip() else "") +
                  f"\n\nToday is {datetime.now():%Y-%m-%d}. Return only the JSON.")
        data, cost = claude_agent.run("interview-prep", prompt, PREP_SCHEMA, PREP_MODEL,
                                      tools=("WebSearch", "WebFetch"), timeout=25 * 60)
        md = data["markdown"].strip()
        srcs = [s for s in data.get("sources") or [] if re.match(r"^https?://", s)]
        if srcs:
            md += "\n\n## Sources\n" + "\n".join(f"- {s}" for s in dict.fromkeys(srcs))
        folder = PREP_DIR / job["id"]
        folder.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^\w .&()-]+", "", f"Interview prep - {job.get('organization') or ''} - {job.get('title') or ''}")[:90].strip()
        (folder / "prep.md").write_text(md, encoding="utf-8")
        docx_edit.build_docx(md, folder / "prep.docx")
        PREP.set(job["id"], {"status": "done", "markdown": md, "file_name": safe + ".docx", "notes": notes,
                             "cv_name": m["name"], "cost_usd": cost, "done_at": _now()})
    except Exception as e:  # noqa: BLE001
        PREP.set(job["id"], {"status": "failed", "error": str(e)[:300], "done_at": _now()})


def prep_async(job_id, notes="", job_text="") -> bool:
    job = _job(job_id)
    if job is None:
        return False
    _cv()
    _start(PREP, job_id, _prep, job, notes or "", job_text or "")
    return True


def prep_file(job_id):
    p = PREP.get(job_id) or {}
    path = PREP_DIR / job_id / "prep.docx"
    return (path, p.get("file_name") or "Interview prep.docx") if p.get("status") == "done" and path.exists() else (None, None)
