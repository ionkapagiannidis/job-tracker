"""Jobs from LinkedIn job-alert emails in the user's own Gmail (IMAP, read-only: messages are not marked read).

Needs LINKEDIN_IMAP_USER and LINKEDIN_IMAP_PASS (a Gmail *app password*) in .env; the Sources settings in the
UI write them. linkedin.com is never opened: the job links come from the emails themselves.
"""
import email
import html
import imaplib
import os
import re
from collections import Counter
from datetime import date, timedelta
from email.utils import parsedate_to_datetime

from ..geo import guess_country, is_allowed
from ..sectors import finance_sector, known_stage
from . import filters as F

SENDERS = ("jobalerts-noreply@linkedin.com", "jobs-listings@linkedin.com", "jobs-noreply@linkedin.com")
DAYS = 14
_VIEW = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(\d+)", re.I)


def configured() -> bool:
    from .. import config  # noqa: F401  (loads .env)
    return bool(os.environ.get("LINKEDIN_IMAP_USER") and os.environ.get("LINKEDIN_IMAP_PASS"))


def _connect():
    host = os.environ.get("LINKEDIN_IMAP_HOST") or "imap.gmail.com"
    m = imaplib.IMAP4_SSL(host, 993, timeout=30)
    m.login(os.environ["LINKEDIN_IMAP_USER"], os.environ["LINKEDIN_IMAP_PASS"].replace(" ", ""))
    return m


def test_login(user: str, password: str) -> str:
    """'' if the login works, else the error."""
    try:
        m = imaplib.IMAP4_SSL(os.environ.get("LINKEDIN_IMAP_HOST") or "imap.gmail.com", 993, timeout=20)
        m.login(user, password.replace(" ", ""))
        m.logout()
        return ""
    except Exception as e:  # noqa: BLE001
        return str(e)[:200]


def _parts(msg):
    text, htm = "", ""
    for p in msg.walk():
        ct = p.get_content_type()
        if ct not in ("text/plain", "text/html"):
            continue
        try:
            body = p.get_payload(decode=True).decode(p.get_content_charset() or "utf-8", "replace")
        except Exception:  # noqa: BLE001
            continue
        if ct == "text/plain":
            text += body
        else:
            htm += body
    return text, htm


def _from_text(text):
    """Alert plain text: 'Title\\nCompany\\nLocation\\n...View job: https://www.linkedin.com/comm/jobs/view/123'."""
    out = {}
    lines = [l.strip() for l in text.splitlines()]
    for i, l in enumerate(lines):
        m = _VIEW.search(l)
        if not m or m.group(1) in out:
            continue
        prev = [x for x in lines[max(0, i - 8):i] if x and not _VIEW.search(x) and not re.match(r"^-{3,}$", x)]
        prev = [x for x in prev if not re.search(r"(actively recruiting|easy apply|promoted|applicants?|alumni|"
                                                    r"school|connections?|ago|salary|€|\$|£)", x, re.I)]
        if len(prev) >= 3:
            out[m.group(1)] = {"title": prev[-3], "organization": prev[-2], "location": prev[-1]}
        elif len(prev) == 2:
            out[m.group(1)] = {"title": prev[-2], "organization": prev[-1], "location": ""}
    return out


def _from_html(htm):
    out = {}
    for m in re.finditer(r"<a\b[^>]*href=[\"'][^\"']*?jobs/view/(\d+)[^\"']*[\"'][^>]*>(.*?)</a>", htm, re.S | re.I):
        jid, inner = m.group(1), html.unescape(re.sub(r"<[^>]+>", " ", m.group(2)))
        inner = re.sub(r"\s+", " ", inner).strip()
        if jid in out or len(inner) < 4 or re.search(r"view job|see all|apply", inner, re.I):
            continue
        tail = re.sub(r"<[^>]+>", "\n", htm[m.end():m.end() + 1500])
        tail = [re.sub(r"\s+", " ", html.unescape(x)).strip() for x in tail.splitlines()]
        tail = [x for x in tail if x and len(x) < 120]
        org, loc = (tail + ["", ""])[:2]
        if "·" in org and not loc:
            org, loc = [x.strip() for x in org.split("·", 1)]
        out[jid] = {"title": inner, "organization": org, "location": loc}
    return out


def _category(title, org):
    t = f"{title} {org}"
    if re.search(r"family office", t, re.I):
        return "Family Office"
    if re.search(r"\b(venture|vc|seed|early[- ]stage)\b", t, re.I):
        return "VC"
    if re.search(r"private equity|buy-?out|\bpe\b|growth equity|secondaries", t, re.I):
        return "PE"
    cat = F.finance_category(title)
    if cat:
        return finance_sector(cat, known_stage(org) or "")
    if re.search(r"\b(investment|investor|deal|portfolio|m&a|corporate development)\b", title, re.I):
        return "Other"
    return ""


def alerts():
    """Source callable for app.fetch_to_inbox."""
    if not configured():
        return {"items": [], "raw": 0, "dropped": {}, "warning": "LinkedIn alert emails not set up (Sources settings)"}
    m = _connect()
    dropped, items, raw = Counter(), [], 0
    try:
        m.select("INBOX", readonly=True)
        since = (date.today() - timedelta(days=DAYS)).strftime("%d-%b-%Y")
        ids = set()
        for s in SENDERS:
            typ, data = m.search(None, f'(FROM "{s}" SINCE {since})')
            if typ == "OK" and data and data[0]:
                ids.update(data[0].split())
        seen = set()
        for mid in sorted(ids, key=int)[-120:]:
            typ, data = m.fetch(mid, "(BODY.PEEK[])")
            if typ != "OK" or not data or not isinstance(data[0], tuple):
                continue
            msg = email.message_from_bytes(data[0][1])
            try:
                sent = parsedate_to_datetime(msg.get("Date")).date().isoformat()
            except Exception:  # noqa: BLE001
                sent = ""
            text, htm = _parts(msg)
            jobs = _from_text(text) or _from_html(htm)
            for jid, j in jobs.items():
                if jid in seen:
                    continue
                seen.add(jid)
                raw += 1
                title = F.clean(j["title"])
                lvl = F.level_of(title)
                if not lvl or not F.level_allowed(lvl):
                    dropped["level"] += 1
                    continue
                cat = _category(title, j["organization"])
                if not cat:
                    dropped["not a VC / PE / finance role"] += 1
                    continue
                country = guess_country(j["location"])
                if country and not is_allowed(country):
                    dropped["outside region"] += 1
                    continue
                items.append({"type": "job", "category": cat, "level": lvl, "title": title,
                              "organization": F.clean(j["organization"]), "location": F.clean(j["location"]),
                              "country": country, "languages": "English", "date": sent, "deadline": "",
                              "url": f"https://www.linkedin.com/jobs/view/{jid}/", "source": "LinkedIn alert email"})
    finally:
        try:
            m.logout()
        except Exception:  # noqa: BLE001
            pass
    return {"items": items, "raw": raw, "dropped": dict(dropped)}
