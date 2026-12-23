"""Strong-match alerts: a Windows notification after a jobs run when new jobs have a fit score of min_fit or
more, or a watchlist firm posted a new role. One notification per run (it lists up to 3 and counts the rest);
clicking it opens the tracker. Each job alerts once. No cost.

Settings + history: data/alerts.json {"enabled", "min_fit", "watchlist", "sent": {job_id: date}, "last": {...}}
CLI (daily.ps1 runs it after fit scoring):  python -m app.alerts --run-id 14
"""
import argparse
import base64
import subprocess
import sys
from datetime import date, datetime

from . import config, fitscore, tracker, watchlist
from .config import DATA_DIR
from .dedupe import norm_org
from .store import Store

STORE = Store(DATA_DIR / "alerts.json")
DEFAULTS = {"enabled": True, "min_fit": 85, "watchlist": True}
# the AppUserModelID of Windows PowerShell: toasts sent with it work without registering an app
APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"


def settings() -> dict:
    d = STORE.load()
    return {**DEFAULTS, **{k: d[k] for k in DEFAULTS if k in d}, "last": d.get("last")}


def update(patch: dict) -> dict:
    def go(d):
        if "enabled" in patch:
            d["enabled"] = bool(patch["enabled"])
        if "watchlist" in patch:
            d["watchlist"] = bool(patch["watchlist"])
        if "min_fit" in patch:
            try:
                d["min_fit"] = max(0, min(100, int(patch["min_fit"])))
            except (TypeError, ValueError):
                raise ValueError("min_fit must be a number from 0 to 100")
    STORE.change(go)
    return settings()


def _xml(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def toast(title: str, lines, url: str = "") -> str:
    """Show a Windows notification. Returns '' or an error message."""
    url = url or f"http://localhost:{config.TRACKER_PORT}/#today"
    body = "".join(f"<text>{_xml(l)}</text>" for l in list(lines)[:2])
    xml = (f'<toast activationType="protocol" launch="{_xml(url)}"><visual><binding template="ToastGeneric">'
           f"<text>{_xml(title)}</text>{body}</binding></visual></toast>")
    ps = ("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
          "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null;"
          "$x = New-Object Windows.Data.Xml.Dom.XmlDocument;"
          f"$x.LoadXml('{xml.replace(chr(39), chr(39) * 2)}');"
          f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{APP_ID}')"
          ".Show([Windows.UI.Notifications.ToastNotification]::new($x))")
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                            base64.b64encode(ps.encode("utf-16-le")).decode()], capture_output=True, text=True,
                           timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return (p.stderr or "").strip()[:300] if p.returncode else ""
    except Exception as e:  # noqa: BLE001
        return str(e)[:300]


def matches(job_ids):
    """New-to-alert jobs among job_ids that pass the settings: [(job, reason)]."""
    s, sent = settings(), STORE.load().get("sent") or {}
    scores = fitscore._load()["scores"]
    wl = {norm_org(w["name"]) for w in watchlist.all_rows()} if s["watchlist"] else set()
    want = set(job_ids)
    from . import postings
    closed = postings.closed_ids()
    out = []
    for r in tracker.load():
        if r["type"] != "job" or r["id"] not in want or r["id"] in sent or r["id"] in closed:
            continue
        fit = (scores.get(r["id"]) or {}).get("score")
        if fit is not None and fit >= s["min_fit"]:
            out.append((r, f"fit {fit}"))
        elif norm_org(r.get("organization") or "") in wl:
            out.append((r, "watchlist firm"))
    out.sort(key=lambda x: -((scores.get(x[0]["id"]) or {}).get("score") or 0))
    return out


def notify(job_ids, log=print) -> int:
    s = settings()
    if not s["enabled"]:
        log("alerts: off")
        return 0
    hits = matches(job_ids)
    if not hits:
        log("alerts: no new strong matches")
        STORE.change(lambda d: d.__setitem__("last", {"at": datetime.now().strftime("%Y-%m-%d %H:%M"), "count": 0}))
        return 0
    lines = [f"{r['title']} · {r.get('organization') or ''} ({why})" for r, why in hits[:3]]
    if len(hits) > 3:
        lines = [lines[0], f"{lines[1]}  +{len(hits) - 2} more"]
    title = f"{len(hits)} new strong match{'es' if len(hits) > 1 else ''} in your job tracker"
    err = toast(title, lines)
    def save(d):
        sent = d.setdefault("sent", {})
        for r, _ in hits:
            sent[r["id"]] = date.today().isoformat()
        d["last"] = {"at": datetime.now().strftime("%Y-%m-%d %H:%M"), "count": len(hits), "error": err or None,
                     "jobs": [r["id"] for r, _ in hits]}
    STORE.change(save)
    log(f"alerts: {len(hits)} strong match(es)" + (f"; notification failed: {err}" if err else "; notification shown"))
    return len(hits)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.alerts")
    ap.add_argument("--run-id", required=True)
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    notify([r["id"] for r in tracker.load() if r["type"] == "job" and r.get("run") == str(a.run_id)])
    return 0


if __name__ == "__main__":
    sys.exit(main())
