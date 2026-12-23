"""Run a Claude Code agent headlessly with a JSON schema: `claude -p --append-system-prompt <agent .md body>
--json-schema ...`. (`--agent` ignores --json-schema in headless mode, so the agent body is appended instead.)"""
import json
import os
import subprocess
from pathlib import Path
from shutil import which

from .config import ROOT

AGENTS = ROOT / ".claude" / "agents"


class AgentError(RuntimeError):
    pass


def find_claude():
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    appdata = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
    for c in (home / ".local" / "bin" / "claude.exe",
              appdata / "npm" / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe",
              appdata / "npm" / "claude.cmd"):
        if c.exists():
            return str(c)
    return which("claude") or which("claude.exe")


def agent_body(name: str) -> str:
    text = (AGENTS / f"{name}.md").read_text(encoding="utf-8")
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            text = text[end + 4:]
    return text.strip()


def run(agent: str, prompt: str, schema: dict, model: str, tools=(), add_dirs=(), timeout=20 * 60,
        transcript: Path | None = None):
    """Returns (structured_output, cost_usd). Raises AgentError (subprocess.TimeoutExpired on timeout)."""
    claude = find_claude()
    if not claude:
        raise AgentError("Claude Code CLI not found.")
    cmd = [claude, "-p", "--append-system-prompt", agent_body(agent), "--model", model,
           "--output-format", "json", "--json-schema", json.dumps(schema),
           "--permission-mode", "dontAsk", "--no-session-persistence"]
    if tools:
        cmd += ["--allowedTools", ",".join(tools)]
    for d in add_dirs:
        cmd += ["--add-dir", str(d)]
    p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, cwd=str(ROOT), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if transcript:
        transcript.write_text(p.stdout + ("\n\n--- STDERR ---\n" + p.stderr if p.stderr else ""), encoding="utf-8")
    try:
        out = json.loads(p.stdout)
    except ValueError:
        raise AgentError(f"{agent} returned no JSON (exit {p.returncode}): {(p.stderr or p.stdout)[:300]}")
    if out.get("is_error"):
        raise AgentError(str(out.get("result"))[:300])
    data = out.get("structured_output")
    if not isinstance(data, dict):
        raise AgentError(f"{agent}: no structured output: {str(out.get('result'))[:300]}")
    return data, round(out.get("total_cost_usd") or 0, 3)
