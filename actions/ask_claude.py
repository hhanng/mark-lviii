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


def ask_claude(parameters: dict, player=None) -> str:
    question = str((parameters or {}).get("question") or "").strip()
    if not question:
        return outcome.ask("ask_claude", "What should I ask Claude?")
    exe = shutil.which("claude", path=_PATH)
    if not exe:
        return outcome.failed("ask_claude", "the claude command is not installed")
    about = _ABOUT.read_text(encoding="utf-8") if _ABOUT.exists() else ""
    system = ("Your answer is read aloud by a voice assistant: be short, clear and reply in the "
              "language of the question.\n" + about)
    try:
        with tempfile.TemporaryDirectory() as empty:
            res = subprocess.run([exe, "-p", "--tools", "", "--append-system-prompt", system],
                                 input=question, cwd=empty, capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=120,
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
        "Ask Claude and get its answer back. Use for anything that needs careful thinking: "
        "explanations, study help, planning, advice, code questions, writing. Then tell the user "
        "Claude's answer. To make Claude change files or a project, use ai_task instead."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {"question": {"type": "STRING", "description": "The full question with context"}},
        "required": ["question"],
    },
    "handler": ask_claude,
}
