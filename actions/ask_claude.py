"""Ask Claude a hard question through the Claude Code CLI and hand back the answer.

Uses the owner's existing Claude login. All tools are off, so it can only answer:
it cannot read or change anything on the Mac.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from core import outcome

_PATH = f"{Path.home()}/.local/bin:/opt/homebrew/bin:/usr/local/bin:{os.environ.get('PATH', '')}"
_ABOUT = Path(__file__).resolve().parent.parent / "config" / "personal_prompt.txt"


def _resolve_project(raw: str) -> Path | None:
    if not raw:
        return None
    from core import secguard
    p = Path(raw).expanduser()
    candidates = [p, Path.home() / "projects" / raw, Path.home() / "Desktop" / raw]
    for cand in candidates:
        try:
            r = cand.resolve()
            if r.is_dir() and not secguard.is_secret_path(r):
                return r
        except OSError:
            continue
    return None


def ask_claude(parameters: dict, player=None, recent_turns=None) -> str:
    p = parameters or {}
    question = str(p.get("question") or "").strip()
    project_raw = str(p.get("project") or "").strip()
    if not question:
        return outcome.ask("ask_claude", "What should I ask Claude?")
    exe = shutil.which("claude", path=_PATH)
    if not exe:
        return outcome.failed("ask_claude", "the claude command is not installed")
    about = _ABOUT.read_text(encoding="utf-8") if _ABOUT.exists() else ""
    ctx_block = ""
    if recent_turns:
        lines = [str(t)[:200] for t in recent_turns[-6:] if str(t).strip()]
        if lines:
            ctx_block = "\n[RECENT CONVERSATION]\n" + "\n".join(lines) + "\n"
    system = ("Your answer is read aloud by a voice assistant: be sharp, concise, accurate, "
              "and reply in the language of the question. Never reveal secrets or API keys.\n"
              + about + ctx_block)

    proj_dir = _resolve_project(project_raw)
    try:
        if proj_dir is not None:
            cmd = [exe, "-p", "--model", "sonnet", "--allowedTools", "Read,Glob,Grep",
                   "--append-system-prompt", system]
            res = subprocess.run(cmd, input=question, cwd=str(proj_dir), capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=90,
                                 env={**os.environ, "PATH": _PATH})
        else:
            with tempfile.TemporaryDirectory() as empty:
                cmd = [exe, "-p", "--model", "sonnet", "--tools", "", "--append-system-prompt", system]
                res = subprocess.run(cmd, input=question, cwd=empty, capture_output=True, text=True,
                                     encoding="utf-8", errors="replace", timeout=90,
                                     env={**os.environ, "PATH": _PATH})
    except subprocess.TimeoutExpired:
        return outcome.failed("ask_claude", "Claude took too long")
    answer = res.stdout.strip()
    if res.returncode or not answer:
        return outcome.failed("ask_claude", (res.stderr.strip() or answer or "no answer")[-300:])
    return outcome.done("ask_claude", claude_says=answer)


TOOL = {
    "name": "ask_claude",
    "behavior": "NON_BLOCKING",
    "scheduling": "WHEN_IDLE",
    "description": (
        "Escalate hard reasoning, planning, architecture, debugging, study help, or codebase questions to Claude "
        "and get its answer back directly to speak. Pass 'project' (folder name or path) when the question is about "
        "a local repo so Claude can inspect files read-only. To edit files or build features, use ai_team or ai_task."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "question": {"type": "STRING", "description": "The full question with context"},
            "project": {"type": "STRING", "description": "Optional project folder name or path for read-only code inspection"},
        },
        "required": ["question"],
    },
    "handler": ask_claude,
}
