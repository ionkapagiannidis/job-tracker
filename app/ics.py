"""Calendar export (.ics) for events, application deadlines, next steps (interviews) and contact follow-ups.
Times are written as local "floating" times, so your calendar shows them as typed. No agent, no cost.

entries(kind, id)  -> one item:  kind = item (job deadline or event) | app (next step) | contact (follow-up)
upcoming()         -> everything from today on that you are working on (tracked jobs, events marked
                      Interested / Attending / registered, next steps, follow-ups)
"""
import re
from datetime import date, datetime, timedelta

from . import applications, contacts, tracker

ACTIVE_EVENT = {"Interested", "Attending"}
DONE_STAGES = {"Rejected", "Withdrawn", "Offer"}


def _d(s):
    try:
        return datetime.strptime((s or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def parse_times(text):
    """'18:30', '6:30 PM', '18:30-21:00', '18:30 – 21:00 CET' -> (start (h, m) or None, end (h, m) or None)."""
    out = []
    for h, m, ap in re.findall(r"\b(\d{1,2})(?:[:.h](\d{2}))?\s*([ap]\.?m\.?)?(?![\w])", text or "", re.I):
        if not m and not ap:
            continue  # a bare number is not a time
        h, m = int(h), int(m or 0)
        if ap and ap[0].lower() == "p" and h < 12:
            h += 12
        if ap and ap[0].lower() == "a" and h == 12:
            h = 0
        if h < 24 and m < 60:
            out.append((h, m))
    return (out[0] if out else None), (out[1] if len(out) > 1 else None)


def _item_entries(r):
    if r["type"] == "event":
        day = _d(r.get("date"))
        if not day:
            return []
        start, end = parse_times(r.get("time"))
        e = {"uid": f"event-{r['id']}", "title": r.get("title") or "Event", "day": day, "url": r.get("url"),
             "location": ", ".join(x for x in (r.get("location"), r.get("city")) if x),
             "description": " · ".join(x for x in (r.get("organization"), r.get("event_type"), r.get("cost"), r.get("notes")) if x)}
        if start:
            s = datetime.combine(day, datetime.min.time()).replace(hour=start[0], minute=start[1])
            en = datetime.combine(day, datetime.min.time()).replace(hour=end[0], minute=end[1]) if end else s + timedelta(hours=2)
            e.update(start=s, end=en if en > s else s + timedelta(hours=2))
        return [e]
    day = _d(r.get("deadline"))
    if not day:
        return []
    return [{"uid": f"deadline-{r['id']}", "title": f"Deadline: {r.get('title')} ({r.get('organization') or ''})".replace(" ()", ""),
             "day": day, "url": r.get("url"), "description": "Application deadline. " + (r.get("notes") or ""), "alarm_days": 2}]


def _app_entries(r, a):
    day = _d(a.get("next_date"))
    if not day:
        return []
    step = a.get("next_step") or r.get("status") or "Next step"
    return [{"uid": f"app-{r['id']}-{day}", "title": f"{step}: {r.get('organization') or r.get('title')}", "day": day,
             "url": r.get("url"), "description": f"{r.get('title')} · stage: {r.get('status') or ''}", "alarm_days": 1}]


def _contact_entries(c):
    day = _d(c.get("next_follow_up"))
    if not day:
        return []
    return [{"uid": f"contact-{c['id']}-{day}", "title": f"Follow up: {c['name']}" + (f" ({c['firm']})" if c.get("firm") else ""),
             "day": day, "url": c.get("linkedin"), "description": " · ".join(x for x in (c.get("role"), c.get("email"), c.get("notes")) if x)}]


def entries(kind, ident):
    if kind == "contact":
        c = next((x for x in contacts.listing() if str(x["id"]) == str(ident)), None)
        return _contact_entries(c) if c else None
    r = next((x for x in tracker.load() if x["id"] == ident), None)
    if r is None:
        return None
    if kind == "app":
        return _app_entries(r, applications.state().get(ident) or {})
    return _item_entries(r)


def upcoming():
    today, out = date.today(), []
    apps = applications.state()
    for r in tracker.load():
        if r["type"] == "event" and (r.get("status") in ACTIVE_EVENT or tracker.is_ticked(r.get("applied"))):
            out += _item_entries(r)
        elif r["type"] == "job" and r.get("status") not in DONE_STAGES and (r.get("status") or tracker.is_ticked(r.get("applied"))):
            if (r.get("status") or "") in ("", "Interested"):
                out += _item_entries(r)  # deadline matters until you have applied
            out += _app_entries(r, apps.get(r["id"]) or {})
    for c in contacts.listing():
        out += _contact_entries(c)
    return [e for e in out if e["day"] >= today]


# ---------------------------------------------------------------- iCalendar text
def _esc(s):
    return str(s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")


def _fold(line):
    b, out = line.encode("utf-8"), []
    while len(b) > 74:
        cut = 74
        while cut > 0 and (b[cut] & 0xC0) == 0x80:  # do not split a UTF-8 character
            cut -= 1
        out.append(b[:cut].decode("utf-8"))
        b = b" " + b[cut:]
    out.append(b.decode("utf-8"))
    return "\r\n".join(out)


def build(evts, name="VC tracker") -> str:
    stamp = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    L = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//vc-tracker//local//EN", "CALSCALE:GREGORIAN",
         "METHOD:PUBLISH", f"X-WR-CALNAME:{_esc(name)}"]
    for e in evts:
        L += ["BEGIN:VEVENT", f"UID:{e['uid']}@vc-tracker.local", f"DTSTAMP:{stamp}", f"SUMMARY:{_esc(e['title'])}"]
        if e.get("start"):
            L += [f"DTSTART:{e['start']:%Y%m%dT%H%M%S}", f"DTEND:{e['end']:%Y%m%dT%H%M%S}"]
        else:
            L += [f"DTSTART;VALUE=DATE:{e['day']:%Y%m%d}", f"DTEND;VALUE=DATE:{e['day'] + timedelta(days=1):%Y%m%d}",
                  "TRANSP:TRANSPARENT"]
        if e.get("location"):
            L.append(f"LOCATION:{_esc(e['location'])}")
        desc = (e.get("description") or "") + (("\n" + e["url"]) if e.get("url") else "")
        if desc.strip():
            L.append(f"DESCRIPTION:{_esc(desc.strip())}")
        if e.get("url") and re.match(r"^https?://", e["url"]):
            L.append(f"URL:{e['url']}")
        if e.get("alarm_days"):
            L += ["BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{_esc(e['title'])}",
                  f"TRIGGER:-P{int(e['alarm_days'])}D", "END:VALARM"]
        L.append("END:VEVENT")
    L.append("END:VCALENDAR")
    return "\r\n".join(_fold(x) for x in L) + "\r\n"
