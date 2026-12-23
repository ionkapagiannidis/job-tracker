"""Job-search profile from the default master CV (cv-profiler agent, Sonnet), cached per CV version in
data/cv/profile.json. Used by the 'Search from my CV' option of the jobs search form."""
import json
import os

from . import claude_agent, config, fitscore, sectors
from .config import DATA_DIR

FILE = DATA_DIR / "cv" / "profile.json"
MODEL = os.environ.get("PROFILE_MODEL") or "sonnet"
L = {"type": "array", "items": {"type": "string"}}
SCHEMA = {"type": "object", "properties": {"summary": {"type": "string"}, "sectors": L, "levels": L, "countries": L,
                                           "cities": L, "titles": L, "keywords": L, "languages": L},
          "required": ["summary", "sectors", "levels", "titles"]}


def get(refresh=False) -> dict:
    m, text, h = fitscore.current_cv()
    if not m:
        raise ValueError("Upload a master CV first (CV & letters tab).")
    try:
        cached = json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cached = {}
    if cached.get("cv_hash") == h and not refresh:
        return cached
    eea = sorted(config.EEA_COUNTRIES)
    prompt = (f"MASTER CV:\n{text}\n\nALLOWED SECTORS: {', '.join(sectors.SECTORS)}\n"
              f"ALLOWED LEVELS: {', '.join(sectors.LEVELS)}\nALLOWED COUNTRIES: {', '.join(eea)}\n\nReturn only the JSON.")
    data, cost = claude_agent.run("cv-profiler", prompt, SCHEMA, MODEL, timeout=5 * 60)
    data["sectors"] = [s for s in data.get("sectors") or [] if s in sectors.SECTORS]
    data["levels"] = [s for s in data.get("levels") or [] if s in sectors.LEVELS]
    data["countries"] = [s for s in data.get("countries") or [] if s in eea]
    data.update(cv_hash=h, cv_name=m["name"], cost_usd=cost)
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data
