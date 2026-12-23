"""Settings for the VC/PE tracker. Reads vc-tracker/.env (KEY=VALUE); real env vars win."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_env(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


_load_env(ROOT / ".env")


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name) or default)
    except ValueError:
        return default


EMAIL_TO = os.environ.get("EMAIL_TO") or os.environ.get("SMTP_USER") or ""
SMTP_HOST = os.environ.get("SMTP_HOST") or "smtp.gmail.com"
SMTP_PORT = _int("SMTP_PORT", 465)
SMTP_USER = os.environ.get("SMTP_USER") or ""
SMTP_PASS = (os.environ.get("SMTP_PASS") or "").replace(" ", "")  # Gmail shows app passwords with spaces
EMAIL_FROM = os.environ.get("EMAIL_FROM") or SMTP_USER
TRACKER_PORT = _int("TRACKER_PORT", 4321)

# Data folder: VC_TRACKER_DATA_DIR (used by tests) overrides ROOT/data.
_data_env = (os.environ.get("VC_TRACKER_DATA_DIR") or "").strip()
DATA_DIR = Path(_data_env).resolve() if _data_env else ROOT / "data"
INBOX_DIR = DATA_DIR / "inbox"
LOGS_DIR = DATA_DIR / "logs"
DIGESTS_DIR = DATA_DIR / "digests"

# Job region: "EEA" (default) or "EEA+UK+CH".
JOB_REGION = (os.environ.get("JOB_REGION") or "EEA").strip().upper().replace(" ", "") or "EEA"

EEA_COUNTRIES = frozenset({
    # EU-27
    "Austria", "Belgium", "Bulgaria", "Croatia", "Cyprus", "Czechia", "Denmark", "Estonia",
    "Finland", "France", "Germany", "Greece", "Hungary", "Ireland", "Italy", "Latvia",
    "Lithuania", "Luxembourg", "Malta", "Netherlands", "Poland", "Portugal", "Romania",
    "Slovakia", "Slovenia", "Spain", "Sweden",
    # EFTA members of the EEA
    "Norway", "Iceland", "Liechtenstein",
})
UK_CH = frozenset({"United Kingdom", "Switzerland"})


def allowed_countries() -> frozenset:
    """Countries whose jobs are kept, per JOB_REGION."""
    if "UK" in JOB_REGION or "CH" in JOB_REGION:
        return EEA_COUNTRIES | UK_CH
    return EEA_COUNTRIES
