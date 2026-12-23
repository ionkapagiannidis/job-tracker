"""'No new information' guard for tailored documents (step 1 of 2; step 2 is the cv-fact-checker agent).

A tailored text may only use claims that are in the user's master documents. This code check finds 'risky terms'
in new text that the allowed sources do not contain:
  - numbers (amounts, percentages, years, counts)
  - capitalised terms that are not the first word of a sentence or bullet (names, firms, schools, tools)
  - skills, tools, languages, levels and certifications from a lexicon (Excel, LBO, German, fluent, CFA ...)
Edits / sentences that bring in such a term are reverted (Word masters) or removed (markdown), and listed.
"""
import re

SKILL_TERMS = [
    "excel", "vba", "python", "sql", "power bi", "tableau", "alteryx", "bloomberg", "capital iq", "capiq", "pitchbook",
    "dealroom", "crunchbase", "factset", "refinitiv", "preqin", "salesforce", "hubspot", "notion", "sap", "anaplan",
    "netsuite", "datev", "lbo", "dcf", "three-statement", "3-statement", "comps", "precedent transactions",
    "due diligence", "term sheet", "cap table", "waterfall", "irr", "moic", "m&a", "fp&a", "budgeting", "forecasting",
    "cfa", "acca", "cpa", "cima", "caia", "frm", "gmat", "gre",
    "german", "french", "spanish", "italian", "dutch", "portuguese", "swedish", "danish", "norwegian", "finnish",
    "polish", "czech", "greek", "turkish", "arabic", "mandarin", "chinese", "japanese", "russian", "hindi",
    "fluent", "native", "bilingual", "proficient", "c1", "c2", "b1", "b2",
    "led", "managed a team", "head of", "founder", "co-founder",
]
_SKILL_RE = re.compile(r"(?<![\w&])(" + "|".join(re.escape(t) for t in sorted(SKILL_TERMS, key=len, reverse=True))
                       + r")(?![\w&])", re.I)
_NUM_RE = re.compile(r"(?<![\w])[€$£]?\d[\d.,]*\s*(?:%|k|m|bn|mn|x|\+)?", re.I)
_WORD_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ][\w&'’.-]*")
_SENT_SPLIT = re.compile(r"(?:(?<=[.!?])|(?<=[.!?][\"”’)]))\s+(?=[A-Z0-9\"“(])")
# capitalised words that are not claims
_COMMON_CAPS = {
    "i", "i'm", "i've", "i'd", "dear", "kind", "regards", "best", "sincerely", "yours", "hiring", "team",
    "january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
    "december", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    "cv", "ceo", "cfo", "coo", "cto", "vc", "pe", "b2b", "b2c", "saas", "ai", "ml", "eu", "eea", "uk", "us", "usa",
    "europe", "european", "the", "a", "an", "and", "or", "at", "in", "on", "for", "of", "to", "with", "as", "by",
    "mr", "ms", "mrs", "dr", "analyst", "associate", "intern", "internship", "summary", "profile", "experience",
    "education", "skills", "languages", "interests", "projects", "certifications", "awards", "references",
    "present", "today", "ps",
    # ordinary words that start a clause after a quote, colon or dash
    "that", "this", "these", "those", "it", "its", "we", "you", "my", "our", "your", "his", "her", "their", "which",
    "what", "when", "where", "why", "how", "if", "but", "so", "then", "also", "there", "here", "such", "both", "each",
    "while", "because", "with", "from", "into", "about", "after", "before", "during", "through", "thank", "thanks",
    "please", "looking", "forward",
}


def _norm(s: str) -> str:
    s = (s or "").lower().replace("’", "'").replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", s)


def _num(s: str) -> str:
    return re.sub(r"[^\d]", "", s)


def sentences(text: str) -> list:
    out = []
    for line in (text or "").splitlines():
        out += [s for s in _SENT_SPLIT.split(line.strip()) if s.strip()]
    return out


def risky_terms(text: str) -> set:
    terms = set()
    for m in _NUM_RE.finditer(text or ""):
        if _num(m.group(0)):
            terms.add(("num", _num(m.group(0))))
    for m in _SKILL_RE.finditer(text or ""):
        terms.add(("skill", _norm(m.group(1))))
    for sent in sentences(text):
        words = _WORD_RE.findall(re.sub(r"^[\s•\-*\t#]+", "", sent))
        for w in words[1:]:  # the first word of a sentence / bullet is capitalised anyway
            core = w.strip(".'’-")
            if core[:1].isupper() and _norm(core) not in _COMMON_CAPS and len(core) > 1:
                terms.add(("name", _norm(core)))
    return terms


def allowed_index(*texts) -> dict:
    joined = _norm(" \n ".join(t or "" for t in texts))
    return {"text": joined, "nums": {_num(m.group(0)) for m in _NUM_RE.finditer(joined) if _num(m.group(0))}}


def unsupported(text: str, allowed: dict) -> list:
    bad = []
    for kind, term in sorted(risky_terms(text)):
        if kind == "num":
            if term not in allowed["nums"]:
                bad.append(term)
        elif not re.search(r"(?<![\w&])" + re.escape(term) + r"(?![\w&])", allowed["text"]):
            bad.append(term)
    return bad


def check_edits(edits, paragraphs, allowed) -> tuple:
    """Word-master edits: an edit whose new text brings in an unsupported term is dropped (the original stays)."""
    kept, reverted = [], []
    for k, e in enumerate(edits or []):
        if (e.get("op") or "replace") == "delete":
            kept.append(e)
            continue
        bad = unsupported(str(e.get("text") or ""), allowed)
        if bad:
            orig = next((p["text"] for p in paragraphs if p["i"] == e.get("i")), "")
            reverted.append({"edit": k, "op": e.get("op"), "i": e.get("i"), "text": e.get("text"), "original": orig,
                             "why": "not in your master: " + ", ".join(bad)})
        else:
            kept.append(e)
    return kept, reverted


# ---------------------------------------------------------------- markdown documents (PDF master / no master)
def md_units(md: str) -> list:
    """[(unit id, line index, sentence)] for every sentence of every non-heading line."""
    units = []
    for li, line in enumerate((md or "").splitlines()):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        for s in _SENT_SPLIT.split(line.strip()):
            if s.strip():
                units.append((f"s{len(units)}", li, s))
    return units


def drop_units(md: str, ids) -> str:
    ids = set(ids)
    lines = (md or "").splitlines()
    by_line = {}
    for uid, li, s in md_units(md):
        by_line.setdefault(li, []).append((uid, s))
    out = []
    for li, line in enumerate(lines):
        if li not in by_line or not any(u in ids for u, _ in by_line[li]):
            out.append(line)
            continue
        keep = [s for u, s in by_line[li] if u not in ids]
        bullet = re.match(r"^(\s*[-*•]\s+)", line)
        body = " ".join(keep)
        if body and bullet and not body.startswith(bullet.group(1).strip()):
            body = bullet.group(1) + re.sub(r"^[-*•]\s+", "", body)
        if body.strip() and not re.fullmatch(r"\s*[-*•]\s*", body):
            out.append(body)
    return "\n".join(out)


def check_markdown(md: str, allowed) -> tuple:
    removed = []
    for uid, li, s in md_units(md):
        bad = unsupported(s, allowed)
        if bad:
            removed.append({"unit": uid, "text": s, "why": "not in your master: " + ", ".join(bad)})
    return drop_units(md, [r["unit"] for r in removed]), removed
