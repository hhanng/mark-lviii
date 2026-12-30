"""Start a NEW Claude or Antigravity task, inside the matching project.

Claude is opened with its documented claude:// links, which prefill the box and
never send, so an already running conversation is never touched.
"""
from __future__ import annotations

import difflib
import os
import platform
import re
import subprocess
from pathlib import Path
from urllib.parse import quote

from core import outcome

_ROOT = Path.home() / "projects"
_SKIP = {"node_modules", "venv", "__pycache__", "build", "dist", "_to_delete"}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _projects() -> list[Path]:
    """Top-level folders of ~/projects, plus git repos up to three levels down."""
    found: list[Path] = []
    for base, dirs, _ in os.walk(_ROOT):
        here = Path(base)
        depth = len(here.relative_to(_ROOT).parts)
        if depth and (depth == 1 or (here / ".git").exists()):
            found.append(here)
        dirs[:] = [] if depth >= 3 else sorted(
            d for d in dirs if not d.startswith(".") and d not in _SKIP)
    return found


def _match(name: str, projects: list[Path]) -> list[Path]:
    want = _norm(name)
    if not want:
        return []
    for test in (lambda p: _norm(str(p.relative_to(_ROOT))) == want,
                 lambda p: _norm(p.name) == want,
                 lambda p: want in _norm(p.name),
                 lambda p: difflib.SequenceMatcher(None, want, _norm(p.name)).ratio() >= 0.8):
        hits = [p for p in projects if test(p)]
        if hits:
            return hits
    return []


def _open(*args: str) -> bool:
    return subprocess.run(["open", *args], timeout=15).returncode == 0


def ai_task(parameters: dict, player=None) -> str:
    a = parameters or {}
    target = str(a.get("target") or "").strip().lower()
    prompt = str(a.get("prompt") or "").strip()
    name = str(a.get("project") or "").strip()
    if platform.system() != "Darwin":
        return outcome.failed("ai_task", "only macOS is supported")
    if target not in ("claude_chat", "claude_code", "antigravity"):
        return outcome.ask("ai_task", "Claude chat, Claude Code or Antigravity?")
    if not prompt:
        return outcome.ask("ai_task", "What should it do?")

    if target == "claude_chat":
        if not _open(f"claude://claude.ai/new?q={quote(prompt, safe='')}"):
            return outcome.failed("ai_task", "could not open the Claude app")
        return outcome.done("ai_task", opened="new Claude chat", sent=False,
                            note="The prompt is filled in; the user presses Enter to send.")

    projects = _projects()
    hits = _match(name, projects)
    if len(hits) > 1:
        return outcome.ask("ai_task", "Which project?",
                           choices=", ".join(str(p.relative_to(_ROOT)) for p in hits[:8]))
    created = False
    if hits:
        folder = hits[0]
    else:
        slug = re.sub(r"[^\w-]+", "-", name.lower()).strip("-")
        if not a.get("new_project") or not slug:
            return outcome.ask(
                "ai_task", "No project by that name. If one below is clearly related, call again "
                "with it; otherwise call again with new_project=true and a short project name.",
                projects=", ".join(str(p.relative_to(_ROOT)) for p in projects[:60]))
        folder = _ROOT / slug
        folder.mkdir(parents=True, exist_ok=True)
        created = True

    if target == "claude_code":
        link = f"claude://code/new?q={quote(prompt, safe='')}&folder={quote(str(folder), safe='')}"
        if not _open(link):
            return outcome.failed("ai_task", "could not open the Claude app")
        note = "New session prefilled; the user confirms the folder and presses Enter."
    else:
        subprocess.run(["pbcopy"], input=prompt, text=True, check=True, timeout=5)
        if not _open("-a", "Antigravity", str(folder)):
            return outcome.failed("ai_task", "could not open Antigravity")
        note = "Project opened; prompt is on the clipboard. Start a new agent chat and paste it."
    return outcome.done("ai_task", project=str(folder.relative_to(_ROOT)), created=created,
                        sent=False, note=note)


TOOL = {
    "name": "ai_task",
    "description": (
        "Start a NEW task in Claude or Antigravity without touching any conversation already "
        "running. Use this whenever the user asks Claude or Antigravity to do something. "
        "target: claude_code for anything that changes code, files, a repo, a website or GitHub; "
        "claude_chat for questions, ideas, writing or study help; antigravity only when the user "
        "names it. project = the project or folder the request is about (needed unless "
        "claude_chat). prompt = the full task, written clearly with the user's details."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "target": {"type": "STRING", "enum": ["claude_chat", "claude_code", "antigravity"]},
            "prompt": {"type": "STRING"},
            "project": {"type": "STRING"},
            "new_project": {"type": "BOOLEAN"},
        },
        "required": ["target", "prompt"],
    },
    "handler": ai_task,
}
