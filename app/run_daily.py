"""Merge agent/fetcher results from data/inbox/ into data/tracker.csv + data/startups.csv and write
(and optionally email) the digest for one mode.

Usage: python -m app.run_daily [--mode jobs|events|startups|all] [--no-email] [--dry] [--run-id N]
  --run-id    the run (app.runs) this merge belongs to: new rows get it in their `run` column, and the
              run records what each inbox file yielded
  --mode      which digest to build (default jobs). Every inbox file present is merged, whatever its mode.
  --no-email  merge and write the digest files, but do not send the email
  --dry       do not touch the CSVs or the inbox and do not email (preview only)
Writes data/digests/<mode>-<date>.html, data/last-digest-<mode>.html and data/last_runs.json.
Exit codes: 0 ok, 1 a CSV could not be saved, 2 email failed (data still saved).
"""
import argparse
import html as _html
import json
import logging
import sys
from datetime import date, datetime, timedelta

from . import config, geo, inbox, runs, startups, tracker
from .dedupe import item_key
from .config import DATA_DIR, DIGESTS_DIR

LOG_FILE = DATA_DIR / "run.log"
LAST_RUNS_FILE = DATA_DIR / "last_runs.json"
MODES = ("jobs", "events", "startups")

log = logging.getLogger("run_daily")


def _setup_logging() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("[%(asctime)s] %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if getattr(root, "_vc_tracker_handlers", False):  # main() called twice in one process
        return
    root._vc_tracker_handlers = True
    fh = logging.FileHandler(LOG_FILE, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root.addHandler(fh)
    root.addHandler(sh)


def h(s) -> str:
    return _html.escape("" if s is None else str(s), quote=True)


TD = 'style="padding:6px 8px;border-bottom:1px solid #eee;vertical-align:top"'
TH = 'style="padding:6px 8px;text-align:left"'
TABLE = '<table style="border-collapse:collapse;font:14px system-ui,sans-serif;width:100%">'


def _table(headers, rows_html, empty) -> str:
    if not rows_html:
        return f'<p style="color:#666">{h(empty)}</p>'
    head = "".join(f"<th {TH}>{h(c)}</th>" for c in headers)
    return f'{TABLE}<tr style="background:#f5f5f5">{head}</tr>{"".join(rows_html)}</table>'


def _link(url, label) -> str:
    return f'<a href="{h(url)}">{h(label)}</a>' if url else h(label)


def job_table(rows, empty: str) -> str:
    return _table(
        ["Title", "Organisation", "City", "Country", "Level", "Languages", "Posted", "Deadline"],
        [f"<tr><td {TD}>{_link(r['url'], r['title'])}</td><td {TD}>{h(r['organization'])}</td>"
         f"<td {TD}>{h(r.get('city') or r['location'])}</td><td {TD}>{h(r.get('country'))}</td><td {TD}>{h(r['level'])}</td>"
         f"<td {TD}>{h(r.get('languages') or 'English')}</td>"
         f"<td {TD} nowrap>{h(r['date'])}</td><td {TD} nowrap>{h(r['deadline'])}</td></tr>" for r in rows],
        empty)


def event_table(rows, empty: str) -> str:
    return _table(
        ["Date", "Time", "Type", "Event", "Organiser", "City", "Venue", "Cost"],
        [f"<tr><td {TD} nowrap>{h(r['date'] or '?')}</td><td {TD} nowrap>{h(r.get('time'))}</td>"
         f"<td {TD}>{h(r.get('event_type'))}</td><td {TD}>{_link(r['url'], r['title'])}</td>"
         f"<td {TD}>{h(r['organization'])}</td><td {TD}>{h(r.get('city'))}</td><td {TD}>{h(r['location'])}</td>"
         f"<td {TD} nowrap>{h(r.get('cost') or '?')}</td></tr>" for r in rows],
        empty)


def startup_table(rows, empty: str) -> str:
    return _table(
        ["Company", "Sector", "Amount (EUR m)", "Announced", "Investors", "Source"],
        [f"<tr><td {TD}>{_link(r.get('website'), r['company'])}</td><td {TD}>{h(r['sector'])}</td>"
         f"<td {TD} nowrap>{h(r['amount_eur'] or '?')}</td><td {TD} nowrap>{h(r['announced'])}</td>"
         f"<td {TD}>{h(r['investors'])}</td><td {TD}>{_link(r['url'], r.get('source') or 'article')}</td></tr>"
         for r in rows],
        empty)


def _page(title, intro, warnings, body, footer) -> str:
    warn_html = "".join(f'<p style="color:#b00;margin:4px 0">&#9888; {h(w)}</p>' for w in warnings)
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>{h(title)}</title></head>
<body><div style="font:14px system-ui,sans-serif;max-width:1040px">
<h2 style="margin:0 0 4px">{h(title)}</h2>
<p style="color:#555;margin:0 0 12px">{intro}</p>
{warn_html}
{body}
<p style="color:#555;margin-top:20px">{footer}</p>
</div></body></html>"""


def _text_head(title, intro, warnings):
    lines = [title, "", intro, ""]
    lines += [f"WARNING: {w}" for w in warnings]
    if warnings:
        lines.append("")
    return lines


def _date_key(r):
    return r.get("date") or "9999-99-99"


def _ui_url() -> str:
    return f"http://localhost:{config.TRACKER_PORT}"


def _footer(csv_name) -> str:
    url = _ui_url()
    return (f'To tick things off: run <code>start-tracker.cmd</code> and open <a href="{url}">{url}</a>, '
            f'or edit <code>vc-tracker\\data\\{csv_name}</code> directly.')


def build_jobs_digest(today, new_rows, items, warnings):
    jobs = [r for r in new_rows if r["type"] == "job"]
    groups = [(c, [r for r in jobs if r["category"] == c]) for c in tracker.JOB_CATEGORIES]
    other = [r for r in jobs if r["category"] not in tracker.JOB_CATEGORIES]
    if other:
        groups.append(("Other", other))
    applied = sum(1 for r in items if r["type"] == "job" and tracker.is_ticked(r.get("applied")))
    tracked = sum(1 for r in items if r["type"] == "job")
    counts = " &middot; ".join(f"{len(rs)} {h(c)}" for c, rs in groups)
    subject = f"VC/PE jobs {today}: {len(jobs)} new jobs"
    intro = f"{len(jobs)} new jobs ({counts}) &middot; {tracked} jobs tracked &middot; {applied} applied."
    body = "".join(f"<h3>New {h(c)} jobs</h3>{job_table(rs, f'No new {c} jobs today.')}" for c, rs in groups)
    html = _page(f"VC / PE jobs digest - {today}", intro, warnings, body, _footer("tracker.csv"))
    lines = _text_head(f"VC / PE jobs digest - {today}", f"{len(jobs)} new jobs, {applied} applied.", warnings)
    for c, rs in groups:
        lines.append(f"NEW {c.upper()} JOBS:")
        lines += [f"- {r['title']} @ {r['organization']} ({r['location']}) [{r['level'] or '-'}] "
                  f"languages: {r.get('languages') or 'English'}"
                  f"{' posted ' + r['date'] if r['date'] else ''}{' apply by ' + r['deadline'] if r['deadline'] else ''}"
                  f"\n  {r['url']}" for r in rs] or ["- none"]
        lines.append("")
    lines.append(f"Tick boxes: run start-tracker.cmd and open {_ui_url()}, or edit data\\tracker.csv.")
    return subject, html, "\n".join(lines), f"{len(jobs)} new jobs"


def build_events_digest(today, new_rows, items, warnings):
    horizon = (date.fromisoformat(today) + timedelta(days=inbox.EVENT_DAYS)).isoformat()
    new = sorted((r for r in new_rows if r["type"] == "event"), key=_date_key)
    new_ids = {r["id"] for r in new}
    upcoming = sorted((r for r in items if r["type"] == "event" and r["id"] not in new_ids
                       and r["date"] and today <= r["date"] <= horizon), key=_date_key)
    subject = f"VC events {today}: {len(new)} new, {len(new) + len(upcoming)} in the next 30 days"
    intro = (f"{len(new)} new events &middot; {len(upcoming)} more already in your tracker "
             f"&middot; window {h(today)} to {h(horizon)}.")
    body = (f"<h3>New events</h3>{event_table(new, 'No new events.')}"
            f"<h3>Already in your tracker (next 30 days)</h3>{event_table(upcoming, 'None.')}")
    html = _page(f"VC events - {today}", intro, warnings, body, _footer("tracker.csv"))
    lines = _text_head(f"VC events - {today}", f"{len(new)} new events, {len(upcoming)} already tracked.",
                       warnings)
    for title, rs in [("NEW EVENTS:", new), ("ALREADY IN YOUR TRACKER (next 30 days):", upcoming)]:
        lines.append(title)
        lines += [f"- {r['date'] or '?'} {r.get('time') or ''} {r['title']} [{r.get('event_type') or '?'}, {r.get('cost') or 'cost ?'}] ({r['organization']}, {r.get('city') or ''}, {r['location']})\n  {r['url']}"
                  for r in rs] or ["- none"]
        lines.append("")
    return subject, html, "\n".join(lines), f"{len(new)} new events, {len(new) + len(upcoming)} in next 30 days"


def build_startups_digest(today, new_rows, all_rows, warnings):
    groups = [(rnd, sorted((r for r in new_rows if r["round"] == rnd), key=lambda r: r["announced"], reverse=True))
              for rnd in startups.ROUNDS]
    n = sum(len(rs) for _, rs in groups)
    counts = " &middot; ".join(f"{len(rs)} {h(c)}" for c, rs in groups)
    subject = f"Startups {today}: {n} new funding rounds"
    intro = f"{n} new startup rounds ({counts}) &middot; {len(all_rows)} startups tracked."
    body = "".join(f"<h3>{h(c)}</h3>{startup_table(rs, f'No new {c} rounds.')}" for c, rs in groups)
    html = _page(f"Startups - {today}", intro, warnings, body, _footer("startups.csv"))
    lines = _text_head(f"Startups - {today}", f"{n} new funding rounds.", warnings)
    for c, rs in groups:
        lines.append(f"{c.upper()}:")
        lines += [f"- {r['company']} ({r['sector'] or '?'}): EUR {r['amount_eur'] or '?'}m, {r['announced']}; "
                  f"investors: {r['investors'] or '?'}\n  {r['url']}" for r in rs] or ["- none"]
        lines.append("")
    return subject, html, "\n".join(lines), f"{n} new startup rounds"


def _update_last_runs(mode: str, line: str) -> None:
    try:
        data = json.loads(LAST_RUNS_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    for m in MODES:
        data.setdefault(m, "")
    data[mode] = line
    LAST_RUNS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def read_last_runs() -> dict:
    try:
        data = json.loads(LAST_RUNS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {m: str(data.get(m) or "") for m in MODES}


def _record_run(run_id, box, added_i, added_s) -> None:
    """Per inbox file: items, added (new rows), known (already tracked), dropped, duplicates."""
    if not run_id:
        return
    added_keys = {item_key(r) for r in added_i} | {item_key(dict(r, type="startup")) for r in added_s}
    files = {}
    for p in box["files"]:
        files[p.name] = {"agent": p.stem.rsplit("-", 3)[0], "mode": box["modes"].get(p.name, ""),
                         "items": 0, "added": 0, "known": 0, "dropped": 0,
                         "duplicates": box["dup_by_file"].get(p.name, 0),
                         "notes": (box["notes_by_file"].get(p.name) or "")[:1500]}
    for it in box["items"] + box["startups"]:
        f = files.get(it.get("_file"))
        if f is None:
            continue
        f["items"] += 1
        key = item_key(tracker._clean(it)) if it.get("type") != "startup" else item_key(it)
        if key in added_keys:
            f["added"] += 1
            added_keys.discard(key)
        else:
            f["known"] += 1
    for d in box["dropped"]:
        name = d.split(":", 1)[0]
        if name in files:
            files[name]["dropped"] += 1
    try:
        runs.record(run_id, files)
    except Exception as e:  # noqa: BLE001 - the merge itself succeeded
        log.warning("could not record run %s: %s", run_id, e)


def _is_mode_row(mode, r) -> bool:
    return (mode == "jobs" and r.get("type") == "job") or (mode == "events" and r.get("type") == "event")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.run_daily")
    ap.add_argument("--mode", choices=list(MODES) + ["all"], default="jobs")
    ap.add_argument("--no-email", action="store_true")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--run-id", default="")
    args = ap.parse_args(argv)
    _setup_logging()
    today = date.today().isoformat()
    modes = list(MODES) if args.mode == "all" else [args.mode]
    exit_code = 0
    log.info("run started: mode %s (%s)", args.mode,
             " ".join(f for f, on in [("--no-email", args.no_email), ("--dry", args.dry)] if on) or "full")

    box = inbox.read_inbox(today)
    log.info("inbox: %d file(s), %d job/event item(s), %d startup item(s), %d dropped, %d cross-file duplicate(s)",
             len(box["files"]), len(box["items"]), len(box["startups"]), len(box["dropped"]), box["duplicates"])
    for d in box["dropped"]:
        log.info("dropped %s", d)
    warnings = list(box["errors"])
    for e in box["errors"]:
        log.warning(e)
    agents_in_mode = {m: [p.name for p in box["files"] if box["modes"].get(p.name) == m] for m in MODES}
    for p in tracker.check_pending() + startups.check_pending():
        warnings.append(f"Unmerged pending save: {p.name} (a CSV was open in Excel). Copy it over the CSV.")

    items, new_items, srows, new_startups = [], [], [], []
    merged_ok = True
    if args.dry:
        items, new_items = tracker.preview_merge(box["items"])
        srows, new_startups = startups.preview_merge(box["startups"])
    else:
        try:
            items, added_i = tracker.merge(box["items"], today, args.run_id)
            srows, added_s = startups.merge(box["startups"], today, args.run_id)
            _record_run(args.run_id, box, added_i, added_s)
        except tracker.TrackerLockedError as e:
            log.error("save FAILED: %s", e)
            warnings.append(str(e) + " Inbox files were left in place and will be merged next run.")
            merged_ok, exit_code = False, 1
            try:
                items, srows = tracker.load(), startups.load()
            except tracker.TrackerLockedError:
                pass
        if merged_ok:
            inbox.archive(box["files"])
        # Digest covers everything first seen today, incl. rows merged by an earlier run today.
        new_items = [i for i in items if i.get("first_seen") == today]
        new_startups = [i for i in srows if i.get("first_seen") == today]

    DIGESTS_DIR.mkdir(parents=True, exist_ok=True)
    for mode in modes:
        mode_warn = list(warnings)
        mode_warn += [f"{agent}: {note}" for agent, note in box["notes_by_mode"].get(mode, [])]
        if not agents_in_mode[mode]:
            mode_warn.append(f"No {mode} results found in data/inbox/ - did the {mode} search run?")
        if mode == "jobs":
            region = ", ".join(sorted(config.allowed_countries() - config.EEA_COUNTRIES))
            jobs_all = [r for r in items if r["type"] == "job"]
            new_jobs = [r for r in new_items if r["type"] == "job"
                        and (not r.get("country") or geo.is_allowed(r["country"]))]
            log.info("jobs region: EEA%s", f" + {region}" if region else "")
            subject, html, text, summary = build_jobs_digest(today, new_jobs, jobs_all, mode_warn)
        elif mode == "events":
            subject, html, text, summary = build_events_digest(
                today, [r for r in new_items if _is_mode_row(mode, r)], items, mode_warn)
        else:
            subject, html, text, summary = build_startups_digest(today, new_startups, srows, mode_warn)

        digest = DIGESTS_DIR / f"{mode}-{today}.html"
        if not args.dry:
            digest.write_text(html, encoding="utf-8")
        (DATA_DIR / f"last-digest-{mode}.html").write_text(html, encoding="utf-8")
        if mode == "jobs":  # v1 location, kept for old links
            (DATA_DIR / "last-digest.html").write_text(html, encoding="utf-8")
        log.info("%s digest written: %s", mode, digest.name if not args.dry else f"last-digest-{mode}.html (dry)")

        email_state = "skipped"
        if not args.no_email and not args.dry:
            from .mailer import send_mail
            try:
                send_mail(subject, html, text)
                email_state = f"sent to {config.EMAIL_TO}"
                log.info("%s email %s", mode, email_state)
            except Exception as e:  # noqa: BLE001 - any SMTP/config error
                email_state = "FAILED"
                log.error("%s email FAILED: %s", mode, e)
                exit_code = 2
        tracked = len(srows) if mode == "startups" else sum(1 for r in items if _is_mode_row(mode, r))
        run = runs.get(args.run_id) if args.run_id else None
        if run is not None:  # what THIS run added (the digest itself covers everything first seen today)
            summary = f"run #{run['id']}: {run.get('added', 0)} new ({summary.split(',')[0]} today)"
        line = (f"{datetime.now().strftime('%Y-%m-%d %H:%M')}: {summary}, {tracked} tracked, email {email_state}"
                f"{'' if merged_ok else ', SAVE FAILED'}{' (dry run)' if args.dry else ''}")
        log.info("run finished %s: %s", mode, line)
        if not args.dry:
            _update_last_runs(mode, line)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
