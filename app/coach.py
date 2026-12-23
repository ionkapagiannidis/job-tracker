"""On-demand coaching tools (each starts on a button):

- Mock interview (interview-coach, Sonnet, no web): questions for one job; you type answers; one call grades them
  with a score, what was good, what to improve and a model answer. Model answers pass the no-new-information
  guard (app.guard): a sentence with a number, name or skill that is not in your CV, the posting or your prep
  pack is removed.                                                    -> data/practice.json {sid: {...}}
- Application form answers (application-answers, Sonnet, no web): drafts answers to a form's questions from the
  CV, the posting (fetched here, free) and the prep pack, through the same guard.  -> data/cv/answers.json
- Event prep (event-prep, Sonnet + web): speakers, organisers and firms at an event you're going to, who to talk
  to and an opener each.                                              -> data/eventprep.json {item_id: {...}}
"""
import html as _html
import json
import os
import re
import threading
from datetime import datetime

from . import claude_agent, guard, jobwork, tracker
from .config import DATA_DIR
from .store import Store

PRACTICE = Store(DATA_DIR / "practice.json")
ANSWERS = Store(DATA_DIR / "cv" / "answers.json")
EVENTPREP = Store(DATA_DIR / "eventprep.json")
MODEL = os.environ.get("COACH_MODEL") or "sonnet"
EVENT_MODEL = os.environ.get("EVENT_PREP_MODEL") or "sonnet"
KINDS = ["motivation", "firm", "technical", "behavioural", "case"]

SN = {"type": ["string", "null"]}
Q_SCHEMA = {"type": "object", "properties": {"questions": {"type": "array", "items": {"type": "object", "properties": {
    "q": {"type": "string"}, "kind": {"type": "string", "enum": KINDS}, "why_asked": SN}, "required": ["q", "kind"]}}},
    "required": ["questions"]}
GRADE_SCHEMA = {"type": "object", "properties": {
    "results": {"type": "array", "items": {"type": "object", "properties": {
        "i": {"type": "integer"}, "score": {"type": "integer"}, "good": SN, "improve": SN, "model_answer": SN},
        "required": ["i", "score"]}},
    "overall": {"type": "string"}}, "required": ["results", "overall"]}
ANS_SCHEMA = {"type": "object", "properties": {"answers": {"type": "array", "items": {"type": "object", "properties": {
    "question": {"type": "string"}, "answer": {"type": "string"}}, "required": ["question", "answer"]}},
    "notes": SN}, "required": ["answers"]}
EVENT_SCHEMA = {"type": "object", "properties": {
    "summary": {"type": "string"},
    "people": {"type": "array", "items": {"type": "object", "properties": {
        "name": {"type": "string"}, "role": SN, "org": SN, "linkedin_url": SN, "why_talk": SN, "opener": SN,
        "source_url": SN}, "required": ["name"]}},
    "firms": {"type": "array", "items": {"type": "object", "properties": {"name": {"type": "string"}, "why": SN},
                                         "required": ["name"]}},
    "tips": {"type": "array", "items": {"type": "string"}},
    "sources": {"type": "array", "items": {"type": "string"}}}, "required": ["summary", "people"]}


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def state() -> dict:
    return {"practice": PRACTICE.load(), "answers": ANSWERS.load(), "eventprep": EVENTPREP.load()}


def mark_interrupted() -> None:
    for st in (PRACTICE, ANSWERS, EVENTPREP):
        def fix(d):
            for v in d.values():
                if isinstance(v, dict) and v.get("status") in ("running", "asking", "grading"):
                    v.update(status="failed" if v.get("status") != "grading" else "ready",
                             error="interrupted: the tracker was stopped while this ran")
        st.change(fix)


def _item(item_id, typ):
    return next((r for r in tracker.load() if r["id"] == item_id and r["type"] == typ), None)


def _context(job):
    """CV text, the job as JSON, and the prep pack (if any): what the agents may draw on."""
    _, cv_text, _ = jobwork._cv()
    prep = (jobwork.PREP.get(job["id"]) or {}).get("markdown") or ""
    return cv_text, json.dumps(jobwork._job_info(job), ensure_ascii=False), prep[:8000]


def posting_text(job, pasted=""):
    """The posting as plain text: pasted text, else a free fetch of the link (LinkedIn needs a login: skipped)."""
    if (pasted or "").strip():
        return pasted.strip()[:20000]
    url = job.get("url") or ""
    if not re.match(r"^https?://", url) or "linkedin.com" in url:
        return ""
    try:
        from .fetchers.http import get_text
        raw = get_text(url, retries=0)
    except Exception:  # noqa: BLE001
        return ""
    raw = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw)
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", raw))).strip()[:20000]


def _guarded(text, allowed):
    """(clean text, removed sentences) through the no-new-information guard."""
    clean, removed = guard.check_markdown(text or "", allowed)
    return clean.strip(), [r["text"] for r in removed]


# ---------------------------------------------------------------- mock interview
def practice_start(job_id, focus="", n=6):
    job = _item(job_id, "job")
    if job is None:
        return None
    jobwork._cv()
    def mk(d):
        sid = str(max([int(k) for k in d] or [0]) + 1)
        d[sid] = {"job_id": job_id, "status": "asking", "focus": focus, "questions": [], "created": _now()}
        return sid
    sid = PRACTICE.change(mk)
    threading.Thread(target=_ask, args=(sid, job, focus, n), daemon=True).start()
    return sid


def _ask(sid, job, focus, n):
    try:
        cv, info, prep = _context(job)
        prompt = (f"TASK: questions. Write {n} interview questions for this job.\n\nMASTER CV:\n{cv}\n\nJOB:\n{info}\n\n"
                  + (f"PREP PACK (firm research):\n{prep}\n\n" if prep else "")
                  + (f"FOCUS (from the user): {focus}\n\n" if focus else "") + "Return only the JSON.")
        data, cost = claude_agent.run("interview-coach", prompt, Q_SCHEMA, MODEL, timeout=8 * 60)
        qs = [{"q": q["q"], "kind": q.get("kind"), "why_asked": q.get("why_asked"), "answer": "", "feedback": None}
              for q in data.get("questions") or []][:10]
        def upd(d):
            if sid in d:
                d[sid].update(status="ready" if qs else "failed", questions=qs, cost_usd=cost,
                              error=None if qs else "no questions returned")
        PRACTICE.change(upd)
    except Exception as e:  # noqa: BLE001
        PRACTICE.change(lambda d: d.get(sid, {}).update(status="failed", error=str(e)[:300]))


def practice_answer(sid, i, answer):
    def upd(d):
        s = d.get(sid)
        if not s or not (0 <= i < len(s["questions"])):
            return False
        s["questions"][i]["answer"] = str(answer or "")[:6000]
        return True
    return PRACTICE.change(upd)


def practice_grade(sid):
    s = PRACTICE.get(sid)
    if not s or s.get("status") not in ("ready", "graded"):
        return False
    if not any((q.get("answer") or "").strip() for q in s["questions"]):
        raise ValueError("Type at least one answer first.")
    job = _item(s["job_id"], "job")
    if job is None:
        return False
    PRACTICE.change(lambda d: d[sid].update(status="grading"))
    threading.Thread(target=_grade, args=(sid, job), daemon=True).start()
    return True


def _grade(sid, job):
    try:
        s = PRACTICE.get(sid)
        cv, info, prep = _context(job)
        qa = [{"i": k, "question": q["q"], "kind": q.get("kind"), "answer": q.get("answer") or ""}
              for k, q in enumerate(s["questions"]) if (q.get("answer") or "").strip()]
        prompt = (f"TASK: grade. Give feedback on the user's answers.\n\nMASTER CV:\n{cv}\n\nJOB:\n{info}\n\n"
                  + (f"PREP PACK (firm research):\n{prep}\n\n" if prep else "")
                  + "ANSWERS:\n" + json.dumps(qa, ensure_ascii=False, indent=1) + "\n\nReturn only the JSON.")
        data, cost = claude_agent.run("interview-coach", prompt, GRADE_SCHEMA, MODEL, timeout=10 * 60)
        allowed_base = [cv, info, prep]
        def upd(d):
            x = d.get(sid)
            if not x:
                return
            for r in data.get("results") or []:
                k = r.get("i")
                if not isinstance(k, int) or not (0 <= k < len(x["questions"])):
                    continue
                q = x["questions"][k]
                allowed = guard.allowed_index(*allowed_base, q["q"], q.get("answer") or "")
                model, removed = _guarded(r.get("model_answer") or "", allowed)
                q["feedback"] = {"score": max(1, min(5, int(r.get("score") or 1))), "good": r.get("good"),
                                 "improve": r.get("improve"), "model_answer": model, "removed": removed}
            x.update(status="graded", overall=data.get("overall"), graded_at=_now(),
                     cost_usd=round((x.get("cost_usd") or 0) + cost, 3))
        PRACTICE.change(upd)
    except Exception as e:  # noqa: BLE001
        PRACTICE.change(lambda d: d.get(sid, {}).update(status="ready", error="grading failed: " + str(e)[:280]))


def practice_delete(sid) -> bool:
    return PRACTICE.change(lambda d: d.pop(sid, None) is not None)


# ---------------------------------------------------------------- application form answers
def answers_start(job_id, questions, pasted="", words=150) -> bool:
    job = _item(job_id, "job")
    if job is None:
        return False
    if len((questions or "").strip()) < 5:
        raise ValueError("Paste the form's questions first.")
    jobwork._cv()
    if (ANSWERS.get(job_id) or {}).get("status") == "running":
        return True
    ANSWERS.set(job_id, {"status": "running", "questions": questions, "started": _now()})
    threading.Thread(target=_answers, args=(job, questions, pasted, words), daemon=True).start()
    return True


def _answers(job, questions, pasted, words):
    try:
        cv, info, prep = _context(job)
        posting = posting_text(job, pasted)
        prompt = (f"MASTER CV (the only truth about the user):\n{cv}\n\nJOB:\n{info}\n\n"
                  + (f"POSTING TEXT:\n{posting}\n\n" if posting else "POSTING TEXT: (could not be read)\n\n")
                  + (f"PREP PACK (firm research with sources):\n{prep}\n\n" if prep else "")
                  + f"FORM QUESTIONS:\n{questions}\n\nAbout {words} words per answer unless a question states a limit. "
                  "Return only the JSON.")
        data, cost = claude_agent.run("application-answers", prompt, ANS_SCHEMA, MODEL, timeout=10 * 60)
        allowed = guard.allowed_index(cv, info, posting, prep, questions)
        out = []
        for a in data.get("answers") or []:
            text, removed = _guarded(a.get("answer") or "", allowed)
            out.append({"question": a.get("question") or "", "answer": text, "removed": removed,
                        "words": len(text.split())})
        ANSWERS.set(job["id"], {"status": "done", "questions": questions, "answers": out, "notes": data.get("notes"),
                                "posting_read": bool(posting), "cost_usd": cost, "done_at": _now()})
    except Exception as e:  # noqa: BLE001
        ANSWERS.set(job["id"], {"status": "failed", "questions": questions, "error": str(e)[:300], "done_at": _now()})


# ---------------------------------------------------------------- event prep
def event_prep_start(item_id) -> bool:
    ev = _item(item_id, "event")
    if ev is None:
        return False
    if (EVENTPREP.get(item_id) or {}).get("status") != "running":
        EVENTPREP.set(item_id, {"status": "running", "started": _now()})
        threading.Thread(target=_event_prep, args=(ev,), daemon=True).start()
    return True


def _event_prep(ev):
    try:
        info = {k: ev.get(k) for k in ("title", "organization", "date", "time", "city", "location", "event_type", "cost", "url")}
        cv = ""
        try:
            cv = jobwork._cv()[1][:6000]
        except ValueError:
            pass
        prompt = ("EVENT:\n" + json.dumps(info, ensure_ascii=False) +
                  ("\n\nTHE USER'S CV (to pick who is worth talking to and to write openers; never claim anything "
                   "that is not in it):\n" + cv if cv else "") + "\n\nReturn only the JSON.")
        data, cost = claude_agent.run("event-prep", prompt, EVENT_SCHEMA, EVENT_MODEL, tools=("WebSearch", "WebFetch"),
                                      timeout=15 * 60)
        ok = lambda u: bool(re.match(r"^https?://", u or ""))
        people = [p for p in data.get("people") or [] if ok(p.get("source_url"))][:10]
        for p in people:
            if not ok(p.get("linkedin_url")):
                p["linkedin_url"] = None
        EVENTPREP.set(ev["id"], {"status": "done", "summary": data.get("summary"), "people": people,
                                 "firms": (data.get("firms") or [])[:12], "tips": (data.get("tips") or [])[:6],
                                 "sources": [s for s in data.get("sources") or [] if ok(s)][:15],
                                 "dropped": len(data.get("people") or []) - len(people), "cost_usd": cost, "done_at": _now()})
    except Exception as e:  # noqa: BLE001
        EVENTPREP.set(ev["id"], {"status": "failed", "error": str(e)[:300], "done_at": _now()})
