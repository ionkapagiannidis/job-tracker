"""Excel export (jobs, applications, events, people, startups, offers) and weekly backups of data/.

The .xlsx is written with the standard library (no openpyxl needed): one sheet per list, bold frozen header,
filters on, sensible column widths.
Backups: data/backups/data-YYYY-MM-DD.zip of every file in data/ except inbox, logs, digests and backups;
the newest 8 are kept. Each new backup is also copied to %OneDrive%\vc-tracker-backups (newest 8 kept there too;
override with VC_TRACKER_BACKUP_COPY=<folder> or =off).

CLI: python -m app.export --backup-if-due     (daily.ps1, before each run: backs up when the last one is 7+ days old)
     python -m app.export --backup            (now)
"""
import argparse
import io
import os
import re
import shutil
import sys
import zipfile
from datetime import date, datetime
from pathlib import Path
from xml.sax.saxutils import escape

from . import applications, contacts, fitscore, jobwork, offers, postings, recruiters, startups, tracker
from .config import DATA_DIR

BACKUPS = DATA_DIR / "backups"
KEEP = 8


def copy_dir():
    """Second home for each backup zip (the user chose OneDrive): VC_TRACKER_BACKUP_COPY, else
    %OneDrive%\\vc-tracker-backups; None when neither exists (or VC_TRACKER_BACKUP_COPY is "off")."""
    v = os.environ.get("VC_TRACKER_BACKUP_COPY")
    if v:
        return None if v.lower() == "off" else Path(v)
    od = os.environ.get("OneDrive") or os.environ.get("OneDriveConsumer")
    return Path(od) / "vc-tracker-backups" if od and Path(od).is_dir() else None
SKIP_DIRS = {"inbox", "logs", "digests", "backups"}
_BAD_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


# ---------------------------------------------------------------- xlsx
def _col(n):
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _cell(ref, v, style=0):
    st = f' s="{style}"' if style else ""
    if isinstance(v, bool):
        v = "yes" if v else ""
    if isinstance(v, (int, float)) and v == v:
        return f'<c r="{ref}"{st}><v>{v}</v></c>'
    t = _BAD_XML.sub("", str(v if v is not None else ""))
    if not t:
        return ""
    if t[:1] in "=+-@":
        t = "'" + t  # never let a cell become a formula
    return f'<c r="{ref}" t="inlineStr"{st}><is><t xml:space="preserve">{escape(t[:32000])}</t></is></c>'


def _sheet(head, rows, widths):
    cols = "".join(f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths))
    xml_rows = ['<row r="1">' + "".join(_cell(f"{_col(i)}1", h, 1) for i, h in enumerate(head)) + "</row>"]
    for k, r in enumerate(rows, start=2):
        xml_rows.append(f'<row r="{k}">' + "".join(_cell(f"{_col(i)}{k}", v) for i, v in enumerate(r)) + "</row>")
    last = f"{_col(len(head) - 1)}{max(1, len(rows) + 1)}"
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
            f'</sheetView></sheetViews><cols>{cols}</cols><sheetData>{"".join(xml_rows)}</sheetData>'
            f'<autoFilter ref="A1:{last}"/></worksheet>')


def xlsx(sheets) -> bytes:
    """sheets: [(name, head, rows, widths)] -> .xlsx bytes."""
    ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                   '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                   + "".join(f'<Override PartName="/xl/worksheets/sheet{i + 1}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                             for i in range(len(sheets))) + "</Types>")
        z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   f'<Relationship Id="rId1" Type="{ns}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   f'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="{ns}"><sheets>'
                   + "".join(f'<sheet name="{escape(s[0][:31])}" sheetId="{i + 1}" r:id="rId{i + 1}"/>' for i, s in enumerate(sheets))
                   + "</sheets>"
                   + "<definedNames>" + "".join(
                       f'<definedName name="_xlnm._FilterDatabase" localSheetId="{i}" hidden="1">\'{escape(s[0][:31])}\'!$A$1:${_col(len(s[1]) - 1)}${max(1, len(s[2]) + 1)}</definedName>'
                       for i, s in enumerate(sheets)) + "</definedNames></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + "".join(f'<Relationship Id="rId{i + 1}" Type="{ns}/worksheet" Target="worksheets/sheet{i + 1}.xml"/>' for i in range(len(sheets)))
                   + f'<Relationship Id="rId{len(sheets) + 1}" Type="{ns}/styles" Target="styles.xml"/></Relationships>')
        z.writestr("xl/styles.xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                   '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
                   '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
                   '<borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs>'
                   '<cellXfs count="2"><xf fontId="0"/><xf fontId="1" applyFont="1"/></cellXfs></styleSheet>')
        for i, (_, head, rows, widths) in enumerate(sheets):
            z.writestr(f"xl/worksheets/sheet{i + 1}.xml", _sheet(head, rows, widths))
    return buf.getvalue()


def workbook() -> bytes:
    items = tracker.load()
    fit = fitscore._load()["scores"]
    apps = applications.state()
    post = postings.state()["jobs"]
    sal = jobwork.SALARY.load()
    off = offers.state()["offers"]
    jobs = [r for r in items if r["type"] == "job"]
    def salary(r):
        s = sal.get(jobwork.salary_key(r)) or {}
        if s.get("status") != "done" or (s.get("base_low") is None and s.get("base_high") is None):
            return ""
        return f"{s.get('currency', '')} {s.get('base_low') or '?'}–{s.get('base_high') or '?'}"
    sheets = [("Jobs", ["Fit", "Sector", "Level", "Title", "Organisation", "City", "Country", "Languages", "Posted",
                        "Deadline", "Status", "Applied", "Posting", "Salary benchmark", "Link", "Source", "First seen", "Notes"],
               [[(fit.get(r["id"]) or {}).get("score", ""), r["category"], r["level"], r["title"], r["organization"],
                 r.get("city", ""), r["country"], r["languages"], r["date"], r["deadline"], r["status"],
                 tracker.is_ticked(r["applied"]), (post.get(r["id"]) or {}).get("status", ""), salary(r), r["url"],
                 r["source"], r["first_seen"], r["notes"]] for r in jobs],
               [6, 14, 14, 44, 28, 14, 12, 18, 11, 11, 12, 8, 9, 18, 40, 22, 11, 30])]
    app_rows = [r for r in jobs if r["status"] not in ("", "Interested") or tracker.is_ticked(r["applied"])]
    sheets.append(("Applications", ["Title", "Organisation", "Stage", "Applied on", "Last change", "Next step", "Next date",
                                    "History", "Link"],
                   [[r["title"], r["organization"], r["status"] or "Applied", (apps.get(r["id"]) or {}).get("applied_date", ""),
                     ((apps.get(r["id"]) or {}).get("history") or [{}])[-1].get("date", ""),
                     (apps.get(r["id"]) or {}).get("next_step", ""), (apps.get(r["id"]) or {}).get("next_date", ""),
                     " → ".join(f"{h['stage']} {h['date']}" for h in (apps.get(r["id"]) or {}).get("history") or []), r["url"]]
                    for r in app_rows], [40, 26, 13, 11, 11, 30, 11, 60, 40]))
    sheets.append(("Events", ["Date", "Time", "Type", "Title", "Organiser", "City", "Venue", "Cost", "Status", "Registered", "Link"],
                   [[r["date"], r["time"], r["event_type"], r["title"], r["organization"], r.get("city", ""), r["location"],
                     r["cost"], r["status"], tracker.is_ticked(r["applied"]), r["url"]]
                    for r in sorted((x for x in items if x["type"] == "event"), key=lambda x: x["date"] or "")],
                   [11, 12, 18, 44, 24, 12, 24, 9, 11, 10, 40]))
    titles = {r["id"]: r["title"] for r in items}
    sheets.append(("People", ["Name", "Firm", "Role", "Email", "LinkedIn", "Where met", "Met on", "Linked to", "Last contact",
                              "Next follow-up", "Notes"],
                   [[c["name"], c.get("firm"), c.get("role"), c.get("email"), c.get("linkedin"), c.get("met_at"), c.get("met_on"),
                     titles.get(c.get("item_id"), ""), c.get("last_contact"), c.get("next_follow_up"), c.get("notes")]
                    for c in contacts.listing()], [22, 22, 20, 26, 34, 22, 11, 34, 11, 12, 40]))
    recs = recruiters.state()["items"]
    if recs:
        sheets.append(("Recruiters", ["Name", "Specialism", "Countries", "Consultants", "Status", "Last contact", "Next follow-up",
                                      "Linked jobs", "Website", "Notes"],
                       [[x["name"], x.get("specialism"), x.get("countries"),
                         "; ".join(c["name"] + (f" ({c['role']})" if c.get("role") else "") for c in x.get("consultants") or []),
                         x.get("status"), x.get("last_contact"), x.get("next_follow_up"),
                         "; ".join(titles.get(j, j) for j in x.get("job_ids") or []), x.get("website"), x.get("notes")] for x in recs],
                       [26, 36, 18, 40, 12, 11, 12, 40, 30, 40]))
    sheets.append(("Startups", ["Company", "Sector", "Round", "€M", "Announced", "Investors", "Website", "Watch", "Status", "Notes"],
                   [[s["company"], s["sector"], s["round"], _f(s.get("amount_eur")), s["announced"], s["investors"], s["website"],
                     str(s.get("watch") or "").lower() in ("x", "true", "1"), s["status"], s["notes"]] for s in startups.load()],
                   [24, 20, 10, 7, 11, 40, 30, 7, 12, 30]))
    if off:
        sheets.append(("Offers", ["Job", "Organisation", "Title", "Currency", "Base", "Bonus %", "Carry / equity", "Location",
                                  "Start", "Reply by", "Notes"],
                       [[titles.get(j, j), next((r["organization"] for r in jobs if r["id"] == j), ""), o.get("title"),
                         o.get("currency"), o.get("base") if o.get("base") is not None else "",
                         o.get("bonus_pct") if o.get("bonus_pct") is not None else "", o.get("carry_equity"), o.get("location"),
                         o.get("start_date"), o.get("reply_by"), o.get("notes")] for j, o in off.items()],
                       [36, 24, 24, 8, 10, 8, 30, 16, 11, 11, 40]))
    return xlsx(sheets)


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return v or ""


# ---------------------------------------------------------------- backups
def backups() -> list:
    if not BACKUPS.exists():
        return []
    out = [{"name": p.name, "size_kb": round(p.stat().st_size / 1024), "date": p.stem.replace("data-", "")}
           for p in BACKUPS.glob("data-*.zip")]
    return sorted(out, key=lambda b: b["name"], reverse=True)


def backup() -> dict:
    BACKUPS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d")
    dst = BACKUPS / f"data-{stamp}.zip"
    tmp = dst.with_suffix(".tmp")
    n = 0
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for p in DATA_DIR.rglob("*"):
            rel = p.relative_to(DATA_DIR)
            if p.is_dir() or rel.parts[0] in SKIP_DIRS or p.suffix in (".tmp", ".lock"):
                continue
            z.write(p, rel.as_posix())
            n += 1
    tmp.replace(dst)
    for old in backups()[KEEP:]:
        (BACKUPS / old["name"]).unlink(missing_ok=True)
    return {"name": dst.name, "files": n, "size_kb": round(dst.stat().st_size / 1024), **copy_latest()}


def copy_latest() -> dict:
    """Copy the newest local backup to copy_dir() (if not there yet) and keep the newest KEEP there.
    Only data-*.zip files this tracker wrote are ever removed from that folder."""
    d = copy_dir()
    b = backups()
    if not d or not b:
        return {"copied_to": None}
    try:
        d.mkdir(parents=True, exist_ok=True)
        src, dst = BACKUPS / b[0]["name"], d / b[0]["name"]
        if not dst.exists() or dst.stat().st_size != src.stat().st_size:
            tmp = dst.with_suffix(".tmp")
            shutil.copy2(src, tmp)
            tmp.replace(dst)
        for old in sorted(d.glob("data-????-??-??.zip"), key=lambda p: p.name, reverse=True)[KEEP:]:
            old.unlink(missing_ok=True)
        return {"copied_to": str(d)}
    except OSError as e:
        return {"copied_to": None, "copy_error": f"{d}: {e}"[:300]}


def copy_info() -> dict:
    d = copy_dir()
    if not d:
        return {"dir": None, "count": 0, "latest": None}
    names = sorted((p.name for p in d.glob("data-????-??-??.zip")), reverse=True) if d.is_dir() else []
    return {"dir": str(d), "count": len(names), "latest": names[0][5:15] if names else None}


def backup_if_due(days=7):
    b = backups()
    if b:
        try:
            if (date.today() - datetime.strptime(b[0]["date"], "%Y-%m-%d").date()).days < days:
                copy_latest()  # catch up if OneDrive was unavailable last time
                return None
        except ValueError:
            pass
    return backup()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.export")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--backup-if-due", action="store_true")
    g.add_argument("--backup", action="store_true")
    a = ap.parse_args(argv)
    r = backup() if a.backup else backup_if_due()
    print(f"backup: {r}" if r else "backup: not due (last one is less than 7 days old)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
