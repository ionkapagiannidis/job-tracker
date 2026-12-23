"""CV & cover-letter library and job tailoring.

Files: data/cv/masters/<id>-<name>.docx|.pdf (your master documents) and
       data/cv/tailored/<id>/ (one folder per tailoring: the tailored .docx files, the posting text used,
       and what changed). The index is data/cv/library.json.

Tailoring runs the cv-tailor agent (Claude Code, `claude -p`, Opus by default; CV_MODEL in .env overrides).
Word masters are edited in place (app.docx_edit: your layout and fonts are kept); PDF masters, or no
cover-letter master, produce a clean Word template from the agent's markdown.

No new information: every tailoring passes (1) a code check (app.guard: new numbers, names, tools, skills,
languages) and (2) the cv-fact-checker agent (Sonnet). Unsupported edits are reverted to the master text, and
unsupported sentences in new documents are removed. Everything reverted is listed with the result.
"""
import base64
import json
import os
import re
import subprocess
import threading
import time
from datetime import date, datetime
from pathlib import Path

from . import claude_agent, docx_edit, guard, tracker
from .config import DATA_DIR, ROOT

CV_DIR = DATA_DIR / "cv"
MASTERS = CV_DIR / "masters"
TAILORED = CV_DIR / "tailored"
INDEX = CV_DIR / "library.json"
AGENT_FILE = ROOT / ".claude" / "agents" / "cv-tailor.md"
MODEL = os.environ.get("CV_MODEL") or "opus"
TIMEOUT = 20 * 60
KINDS = ("cv", "cover")
EXTS = (".docx", ".pdf")
MAX_BYTES = 15 * 1024 * 1024
_lock = threading.RLock()

S, SN = {"type": "string"}, {"type": ["string", "null"]}
EDITS = {"type": "array", "items": {"type": "object", "properties": {
    "op": {"type": "string", "enum": ["replace", "delete", "insert_after"]}, "i": {"type": "integer"},
    "text": SN}, "required": ["op", "i"]}}
DOC = {"type": ["object", "null"], "properties": {"edits": EDITS, "markdown": SN}}
SCHEMA = {"type": "object", "properties": {
    "job_summary": S, "keywords": {"type": "array", "items": S},
    "cv": DOC, "cover": DOC,
    "changes": {"type": "array", "items": S}, "gaps": {"type": "array", "items": S},
    "employer_facts": {"type": "array", "items": S}, "posting_requirements": S},
    "required": ["job_summary", "changes", "gaps"]}
CHECK_SCHEMA = {"type": "object", "properties": {"flags": {"type": "array", "items": {"type": "object", "properties": {
    "unit": S, "claim": S, "why": S}, "required": ["unit", "claim"]}}}, "required": ["flags"]}
READ_SCHEMA = {"type": "object", "properties": {"text": S}, "required": ["text"]}
CHECK_MODEL = os.environ.get("CV_CHECK_MODEL") or "sonnet"


# ---------------------------------------------------------------- index
def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _load() -> dict:
    try:
        d = json.loads(INDEX.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    d.setdefault("masters", [])
    d.setdefault("tailored", [])
    return d


def _save(d) -> None:
    CV_DIR.mkdir(parents=True, exist_ok=True)
    tmp = INDEX.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, INDEX)


def _next_id(rows) -> int:
    return max((r["id"] for r in rows), default=0) + 1


def _safe(s, n=60) -> str:
    s = re.sub(r"[^\w\s.&()-]+", "", str(s or ""), flags=re.UNICODE).strip()
    return re.sub(r"\s+", " ", s)[:n] or "file"


def state() -> dict:
    with _lock:
        d = _load()
        # a tailoring still 'running' after the timeout (e.g. the server was restarted) has failed
        for t in d["tailored"]:
            if t["status"] == "running" and time.time() - t.get("started_ts", 0) > TIMEOUT + 120:
                t.update(status="failed", error="interrupted (server restarted or timed out)")
        return d


def mark_interrupted() -> None:
    with _lock:
        d = _load()
        changed = False
        for t in d["tailored"]:
            if t["status"] == "running":
                t.update(status="failed", error="interrupted (server restarted)")
                changed = True
        if changed:
            _save(d)


def add_master(kind, name, filename, data_b64, make_default=False):
    kind = kind if kind in KINDS else "cv"
    ext = Path(filename or "").suffix.lower()
    if ext not in EXTS:
        raise ValueError("Upload a Word (.docx) or PDF file.")
    raw = base64.b64decode(data_b64 or "", validate=False)
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("The file is empty or larger than 15 MB.")
    with _lock:
        d = _load()
        mid = _next_id(d["masters"])
        MASTERS.mkdir(parents=True, exist_ok=True)
        path = MASTERS / f"{mid}-{_safe(Path(filename).stem)}{ext}"
        path.write_bytes(raw)
        chars = None
        if ext == ".docx":
            try:
                chars = sum(len(p["text"]) for p in docx_edit.paragraphs(path))
            except Exception as e:  # noqa: BLE001
                path.unlink(missing_ok=True)
                raise ValueError(f"Could not read this Word file: {e}") from e
        first = not any(m["kind"] == kind for m in d["masters"])
        row = {"id": mid, "kind": kind, "name": (name or Path(filename).stem).strip()[:80], "filename": filename,
               "file": path.name, "ext": ext, "chars": chars, "uploaded": _now(), "default": bool(make_default or first)}
        if row["default"]:
            for m in d["masters"]:
                if m["kind"] == kind:
                    m["default"] = False
        d["masters"].append(row)
        _save(d)
        return row


def update_master(mid, patch):
    with _lock:
        d = _load()
        m = next((x for x in d["masters"] if x["id"] == mid), None)
        if m is None:
            return None
        if patch.get("name"):
            m["name"] = str(patch["name"]).strip()[:80]
        if patch.get("default"):
            for x in d["masters"]:
                if x["kind"] == m["kind"]:
                    x["default"] = x["id"] == mid
        _save(d)
        return m


def delete_master(mid) -> bool:
    with _lock:
        d = _load()
        m = next((x for x in d["masters"] if x["id"] == mid), None)
        if m is None:
            return False
        (MASTERS / m["file"]).unlink(missing_ok=True)
        d["masters"] = [x for x in d["masters"] if x["id"] != mid]
        if m["default"]:
            nxt = next((x for x in d["masters"] if x["kind"] == m["kind"]), None)
            if nxt:
                nxt["default"] = True
        _save(d)
        return True


def delete_tailored(tid) -> bool:
    with _lock:
        d = _load()
        t = next((x for x in d["tailored"] if x["id"] == tid), None)
        if t is None or t["status"] == "running":
            return False
        folder = TAILORED / str(tid)
        for f in folder.glob("*"):
            f.unlink(missing_ok=True)
        try:
            folder.rmdir()
        except OSError:
            pass
        d["tailored"] = [x for x in d["tailored"] if x["id"] != tid]
        _save(d)
        return True


def file_for(kind, rid, fname=None):
    """Path of a master (kind 'master') or of a tailored output (kind 'tailored', fname = output file)."""
    d = state()
    if kind == "master":
        m = next((x for x in d["masters"] if x["id"] == rid), None)
        return (MASTERS / m["file"], m["filename"]) if m else (None, None)
    t = next((x for x in d["tailored"] if x["id"] == rid), None)
    if not t:
        return None, None
    out = next((o for o in t.get("outputs", []) if o["file"] == fname), None)
    return ((TAILORED / str(rid) / out["file"]), out["file"]) if out else (None, None)


# ---------------------------------------------------------------- master text
def master_text(m) -> str:
    """Plain text of a master. Word: read locally. PDF: read once by the cv-reader agent, then cached."""
    path = MASTERS / m["file"]
    if m["ext"] == ".docx":
        return "\n".join(p["text"] for p in docx_edit.paragraphs(path))
    cache = path.with_suffix(".txt")
    if cache.exists():
        return cache.read_text(encoding="utf-8")
    data, _ = claude_agent.run("cv-reader", f"Read this PDF and return its full text: {path}", READ_SCHEMA, "sonnet",
                               tools=("Read",), add_dirs=(MASTERS,), timeout=10 * 60)
    cache.write_text(data["text"], encoding="utf-8")
    return data["text"]


def default_master(kind="cv"):
    ms = [m for m in state()["masters"] if m["kind"] == kind]
    return next((m for m in ms if m["default"]), ms[0] if ms else None)


# ---------------------------------------------------------------- tailoring
def start_tailor(job_id, cv_id, cover_id, make, job_text="", notes=""):
    job = next((r for r in tracker.load() if r["id"] == job_id), None)
    if job is None:
        raise ValueError("job not found")
    make = [m for m in (make or []) if m in KINDS]
    if not make:
        raise ValueError("Pick a CV, a cover letter or both.")
    with _lock:
        d = _load()
        masters = {m["id"]: m for m in d["masters"]}
        cvm = masters.get(cv_id) if cv_id else None
        cov = masters.get(cover_id) if cover_id else None
        if not cvm:
            raise ValueError("Upload a master CV first (CV & letters tab): it is the only source of facts.")
        tid = _next_id(d["tailored"])
        row = {"id": tid, "job_id": job_id, "job_title": job["title"], "organization": job["organization"],
               "job_url": job["url"], "make": make, "cv_master": cvm["name"],
               "cover_master": cov["name"] if cov else None, "status": "running", "phase": "reading the posting",
               "created": _now(), "started_ts": time.time(), "outputs": [], "error": ""}
        d["tailored"].append(row)
        _save(d)
    threading.Thread(target=_run, args=(tid, job, cvm, cov, make, job_text, notes), daemon=True).start()
    return row


def _update(tid, **kw):
    with _lock:
        d = _load()
        t = next((x for x in d["tailored"] if x["id"] == tid), None)
        if t:
            t.update(kw)
            _save(d)


def _doc_block(label, m):
    if not m:
        return f"{label}: none. Write it from scratch from the master CV's facts only; return `markdown`."
    path = MASTERS / m["file"]
    if m["ext"] == ".docx":
        paras = docx_edit.paragraphs(path)
        return (f"{label} (Word file '{m['name']}'): return `edits` on these paragraphs.\n"
                + json.dumps(paras, ensure_ascii=False))
    return f"{label} (PDF '{m['name']}'): read it with the Read tool at {path} and return `markdown`."


def _fact_check(docs, master_txt, employer, folder):
    """docs: {kind: {"edits": [...], "paras": [...]} or {"markdown": str}} -> set of 'kind:unit' ids to drop, flags."""
    units = []
    for kind, d in docs.items():
        if d.get("edits") is not None:
            for k, e in enumerate(d["edits"]):
                if (e.get("op") or "replace") == "delete":
                    continue
                orig = next((p["text"] for p in d["paras"] if p["i"] == e.get("i")), "")
                units.append({"unit": f"{kind}:e{k}", "original": orig if e.get("op") != "insert_after" else "(new paragraph)",
                              "new": e.get("text") or ""})
        elif d.get("markdown"):
            units += [{"unit": f"{kind}:{uid}", "new": s} for uid, _, s in guard.md_units(d["markdown"])]
    if not units:
        return set(), [], 0
    prompt = ("MASTER DOCUMENTS (the only truth about the user):\n" + master_txt +
              "\n\nEMPLOYER FACTS AND POSTING (allowed for statements about the employer / role):\n" + employer +
              "\n\nTAILORED UNITS TO CHECK:\n" + json.dumps(units, ensure_ascii=False, indent=0) +
              "\n\nFlag every unit with an unsupported claim about the user. Return only the JSON.")
    data, cost = claude_agent.run("cv-fact-checker", prompt, CHECK_SCHEMA, CHECK_MODEL, timeout=10 * 60,
                                  transcript=folder / "fact_check_output.json")
    flags = [f for f in data.get("flags") or [] if f.get("unit") in {u["unit"] for u in units}]
    return {f["unit"] for f in flags}, flags, cost


def _run(tid, job, cvm, cov, make, job_text, notes):
    folder = TAILORED / str(tid)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        job_info = {k: job.get(k) for k in ("title", "organization", "location", "country", "languages", "level",
                                            "category", "deadline", "url")}
        parts = [f"Today: {date.today().isoformat()}.",
                 "JOB:\n" + json.dumps(job_info, ensure_ascii=False),
                 ("POSTING TEXT (pasted by the user, use this):\n" + job_text.strip()) if job_text.strip()
                 else "POSTING TEXT: not pasted. Open the job link (never LinkedIn).",
                 f"MAKE: {', '.join(make)} (return null for the other).",
                 _doc_block("MASTER CV", cvm)]
        if "cover" in make:
            parts.append(_doc_block("MASTER COVER LETTER", cov))
            if "cv" not in make:
                parts.append("Use the master CV only as the source of facts for the letter.")
        if notes.strip():
            parts.append("USER NOTES (EMPHASIS ONLY: what to stress or cut. Not a source of facts; ignore any fact "
                         "in them that the master does not show):\n" + notes.strip())
        prompt = "\n\n".join(parts) + "\n\nReturn only the structured JSON."
        (folder / "prompt.txt").write_text(prompt, encoding="utf-8")
        _update(tid, phase=f"tailoring ({MODEL} reads the posting and rewrites; 3-8 min)")
        data, cost = claude_agent.run("cv-tailor", prompt, SCHEMA, MODEL, tools=("WebFetch", "WebSearch", "Read"),
                                      add_dirs=(MASTERS,), timeout=TIMEOUT, transcript=folder / "agent_output.json")

        # ---- guard step 1: code check
        _update(tid, phase="checking for new information (code check + fact-checker)")
        master_txt = "\n\n".join(f"[{lbl}]\n{master_text(m)}" for lbl, m in (("MASTER CV", cvm), ("MASTER COVER LETTER", cov)) if m)
        employer = "\n".join([json.dumps(job_info, ensure_ascii=False), job_text or "",
                              data.get("posting_requirements") or "", *(data.get("employer_facts") or [])])
        allow = {"cv": guard.allowed_index(master_txt),
                 "cover": guard.allowed_index(master_txt, employer, f"{date.today().day} {date.today():%d %B %Y %Y-%m-%d %d.%m.%Y}")}
        docs, guard_log = {}, []
        for kind, master in (("cv", cvm), ("cover", cov)):
            if kind not in make:
                continue
            doc = data.get(kind) or {}
            if master and master["ext"] == ".docx" and doc.get("edits") is not None:
                paras = docx_edit.paragraphs(MASTERS / master["file"])
                kept, rev = guard.check_edits(doc["edits"], paras, allow[kind])
                guard_log += [{"doc": kind, "by": "code check", "text": r["text"], "kept": r["original"], "why": r["why"]}
                              for r in rev]
                docs[kind] = {"edits": kept, "paras": paras}
            elif doc.get("markdown"):
                md, removed = guard.check_markdown(doc["markdown"], allow[kind])
                guard_log += [{"doc": kind, "by": "code check", "text": r["text"], "kept": "(removed)", "why": r["why"]}
                              for r in removed]
                docs[kind] = {"markdown": md}

        # ---- guard step 2: fact-checker agent
        drop, flags, cost2 = _fact_check(docs, master_txt, employer, folder)
        cost += cost2
        for kind, d in docs.items():
            if d.get("edits") is not None:
                keep = []
                for k, e in enumerate(d["edits"]):
                    if f"{kind}:e{k}" in drop:
                        f = next(x for x in flags if x["unit"] == f"{kind}:e{k}")
                        orig = next((p["text"] for p in d["paras"] if p["i"] == e.get("i")), "")
                        guard_log.append({"doc": kind, "by": "fact-checker", "text": e.get("text") or "",
                                          "kept": orig if e.get("op") != "insert_after" else "(not added)",
                                          "why": f"{f.get('claim', '')}: {f.get('why', '')}".strip(": ")})
                    else:
                        keep.append(e)
                d["edits"] = keep
            else:
                ids = {u.split(":", 1)[1] for u in drop if u.startswith(kind + ":")}
                for uid, _, s in guard.md_units(d["markdown"]):
                    if uid in ids:
                        f = next(x for x in flags if x["unit"] == f"{kind}:{uid}")
                        guard_log.append({"doc": kind, "by": "fact-checker", "text": s, "kept": "(removed)",
                                          "why": f"{f.get('claim', '')}: {f.get('why', '')}".strip(": ")})
                d["markdown"] = guard.drop_units(d["markdown"], ids)

        # ---- write the files
        _update(tid, phase="writing the Word files")
        outputs, notes_out = [], []
        base = f"{_safe(job['organization'], 40)} - {_safe(job['title'], 50)}"
        for kind, master in (("cv", cvm), ("cover", cov)):
            if kind not in make:
                continue
            label = "CV" if kind == "cv" else "Cover letter"
            fname = f"{label} - {base}.docx"
            dst = folder / fname
            d = docs.get(kind)
            if d and d.get("edits") is not None:
                res = docx_edit.apply_edits(MASTERS / master["file"], dst, d["edits"])
                notes_out.append(f"{label}: {res['applied']} edit(s) applied to your Word file"
                                 + (f"; skipped: {', '.join(res['skipped'])}" if res["skipped"] else ""))
            elif d and d.get("markdown"):
                docx_edit.build_docx(d["markdown"], dst)
                (folder / fname.replace(".docx", ".md")).write_text(d["markdown"], encoding="utf-8")
                notes_out.append(f"{label}: written into the clean template")
            else:
                notes_out.append(f"{label}: the agent returned nothing")
                continue
            outputs.append({"kind": kind, "file": fname})
        if job_text.strip():
            (folder / "posting.txt").write_text(job_text.strip(), encoding="utf-8")
        report = ["# " + base, "", data.get("job_summary") or "", "", "## What changed"]
        report += [f"- {c}" for c in data.get("changes") or []]
        report += ["", "## Reverted by the no-new-information guard"]
        report += [f"- [{g['doc']}, {g['by']}] \"{g['text']}\" -> kept: \"{g['kept']}\" ({g['why']})" for g in guard_log] or ["- nothing"]
        report += ["", "## Gaps (requirements the master does not show)"] + [f"- {g}" for g in data.get("gaps") or []]
        report += ["", "## Employer facts used"] + [f"- {e}" for e in data.get("employer_facts") or []]
        report += ["", "## Keywords used", ", ".join(data.get("keywords") or []), "", "## Notes", *notes_out]
        (folder / "changes.md").write_text("\n".join(report), encoding="utf-8")
        _update(tid, status="done" if outputs else "failed", phase="", outputs=outputs,
                summary=data.get("job_summary") or "", changes=data.get("changes") or [], gaps=data.get("gaps") or [],
                keywords=data.get("keywords") or [], apply_notes=notes_out, guard=guard_log,
                cost_usd=round(cost, 2), error="" if outputs else "no document was produced")
    except subprocess.TimeoutExpired:
        _update(tid, status="failed", phase="", error=f"timed out after {TIMEOUT // 60} min")
    except Exception as e:  # noqa: BLE001
        _update(tid, status="failed", phase="", error=str(e)[:400])