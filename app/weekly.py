"""Weekly digest: one page every Monday with what happened last week and what needs you this week.
No agent, free. Built from the tracker's own data.

- Last 7 days: new jobs, new strong matches, applications sent, stage moves, rejections.
- This week: next steps, deadlines, events you're going to, people and recruiters to follow up, offers to
  answer, applications that went quiet, tracked postings that closed.

Saved in data/weekly.json {"weeks": {monday: digest}} (the newest 12 weeks are kept) and shown as the
"This week" card on the Today tab. A Windows notification goes out when daily.ps1 builds a new one.

CLI (daily.ps1, every run):  python -m app.weekly --if-due      (builds once per week, on/after Monday)
                             python -m app.weekly --now
"""
import argparse
import sys
from datetime import date, datetime, timedelta

from . import alerts, applications, contacts, fitscore, offers, postings, recruiters, tracker
from .config import DATA_DIR
from .store import Store

STORE = Store(DATA_DIR / "weekly.json")
KEEP = 12
QUIET_DAYS = 10
STRONG = 70
DONE = ("Rejected", "Withdrawn", "Offer")


def _d(s):
    try:
        return datetime.strptime(str(s or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def monday(today=None) -> date:
    t = today or date.today()
    return t - timedelta(days=t.weekday())


def _job(r, **extra):
    return {"id": r["id"], "title": r.get("title") or "", "org": r.get("organization") or "", "url": r.get("url") or "",
            "city": r.get("city") or "", **extra}


def build(today=None) -> dict:
    today = today or date.today()
    week_start, since, until = monday(today), today - timedelta(days=7), today + timedelta(days=7)
    items = tracker.load()
    apps = applications.state()
    fit = fitscore._load()["scores"]
    post = postings.state()["jobs"]
    jobs = [r for r in items if r["type"] == "job"]
    closed = {j for j, p in post.items() if p.get("status") == "closed"}
    score = lambda r: (fit.get(r["id"]) or {}).get("score")
    tracked = lambda r: tracker.is_ticked(r.get("applied")) or bool(r.get("status"))
    stage = lambda r: r.get("status") or ("Applied" if tracker.is_ticked(r.get("applied")) else "")
    in_week = lambda d: d is not None and d <= until

    new_jobs = [r for r in jobs if (_d(r.get("first_seen")) or date.min) > since]
    strong = sorted((r for r in new_jobs if (score(r) or 0) >= STRONG and not tracked(r) and r["id"] not in closed),
                    key=lambda r: -score(r))
    sent, moves, rejected = [], [], []
    for r in jobs:
        a = apps.get(r["id"]) or {}
        if (_d(a.get("applied_date")) or date.min) > since:
            sent.append(_job(r))
        for h in a.get("history") or []:
            if (_d(h.get("date")) or date.min) > since and h.get("stage") not in ("Applied", "Interested"):
                (rejected if h["stage"] == "Rejected" else moves).append(_job(r, stage=h["stage"], date=h["date"]))
    active = [r for r in jobs if (tracked(r) and stage(r) not in ("", "Interested") + DONE)]
    steps, quiet = [], []
    for r in active:
        a = apps.get(r["id"]) or {}
        nd = _d(a.get("next_date"))
        if in_week(nd):
            steps.append(_job(r, step=a.get("next_step") or stage(r), date=a["next_date"], stage=stage(r)))
        hist = a.get("history") or []
        last = _d(hist[-1].get("date")) if hist else _d(a.get("applied_date"))
        if last and (today - last).days >= QUIET_DAYS and not (nd and nd >= today):
            quiet.append(_job(r, stage=stage(r), days=(today - last).days))
    deadlines = [_job(r, date=r["deadline"], fit=score(r)) for r in jobs
                 if (d := _d(r.get("deadline"))) and today <= d <= until and stage(r) in ("", "Interested")
                 and r["id"] not in closed and (tracked(r) or (score(r) or 0) >= 65)]
    evs = [r for r in items if r["type"] == "event" and (d := _d(r.get("date"))) and today <= d <= until]
    going = [r for r in evs if tracker.is_ticked(r.get("applied")) or r.get("status") in ("Interested", "Attending")]
    people = [{"name": c["name"], "firm": c.get("firm") or "", "date": c["next_follow_up"], "notes": (c.get("notes") or "")[:80]}
              for c in contacts.listing() if in_week(_d(c.get("next_follow_up")))]
    recs = [{"name": x["name"], "date": x["next_follow_up"], "status": x.get("status") or ""}
            for x in recruiters.state()["items"] if in_week(_d(x.get("next_follow_up")))]
    titles = {r["id"]: r for r in jobs}
    offer_due = [{"id": j, "title": (titles.get(j) or {}).get("title", ""), "org": (titles.get(j) or {}).get("organization", ""),
                  "date": o["reply_by"]} for j, o in offers.state()["offers"].items()
                 if (d := _d(o.get("reply_by"))) and d <= today + timedelta(days=14)]
    closed_now = [_job(r) for r in jobs if r["id"] in closed and tracked(r) and stage(r) not in DONE
                  and (_d(post[r["id"]].get("closed_on")) or date.min) > since]
    by_date = lambda x: x.get("date") or ""
    return {
        "week": week_start.isoformat(), "built": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "last_week": {"new_jobs": len(new_jobs), "strong": len(strong), "sent": len(sent), "moves": len(moves),
                      "rejected": len(rejected)},
        "strong": [_job(r, fit=score(r)) for r in strong[:10]], "sent": sent[:15], "moves": sorted(moves, key=by_date)[:15],
        "rejected": rejected[:15], "steps": sorted(steps, key=by_date), "deadlines": sorted(deadlines, key=by_date),
        "events": [{"id": r["id"], "title": r.get("title") or "", "date": r["date"], "time": r.get("time") or "",
                    "city": r.get("city") or "", "url": r.get("url") or ""} for r in sorted(going, key=lambda r: (r["date"], r.get("time") or ""))],
        "other_events": len(evs) - len(going), "people": sorted(people, key=by_date), "recruiters": sorted(recs, key=by_date),
        "offers": sorted(offer_due, key=by_date), "quiet": sorted(quiet, key=lambda x: -x["days"]), "closed": closed_now,
    }


def save(d: dict) -> dict:
    def go(s):
        weeks = s.setdefault("weeks", {})
        weeks[d["week"]] = d
        for old in sorted(weeks, reverse=True)[KEEP:]:
            weeks.pop(old)
    STORE.change(go)
    return d


def state() -> dict:
    weeks = STORE.load().get("weeks") or {}
    keys = sorted(weeks, reverse=True)
    return {"latest": weeks[keys[0]] if keys else None, "weeks": keys}


def get(week: str):
    return (STORE.load().get("weeks") or {}).get(week)


def headline(d: dict):
    todo = len(d["steps"]) + len(d["deadlines"]) + len(d["people"]) + len(d["recruiters"]) + len(d["offers"])
    title = (f"Your week: {d['last_week']['strong']} new strong match{'es' if d['last_week']['strong'] != 1 else ''}, "
             f"{todo} thing{'s' if todo != 1 else ''} due")
    lines = [f"{len(d['quiet'])} application(s) gone quiet · {len(d['events'])} event(s) you're going to",
             f"Last week: {d['last_week']['new_jobs']} new jobs, {d['last_week']['sent']} applications sent"]
    return title, lines


def if_due(today=None, notify=True, log=print):
    wk = monday(today).isoformat()
    if get(wk):
        log(f"weekly: digest for the week of {wk} already built")
        return None
    d = save(build(today))
    err = alerts.toast(*headline(d)) if notify else ""
    log(f"weekly: built the digest for the week of {wk}" + (f"; notification failed: {err}" if err else ""))
    return d


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.weekly")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--if-due", action="store_true")
    g.add_argument("--now", action="store_true")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    if a.now:
        d = save(build())
        print("weekly: rebuilt", d["week"])
    else:
        if_due()
    return 0


if __name__ == "__main__":
    sys.exit(main())
