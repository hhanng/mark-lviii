"""Paste a prompt directly into Han's already-open Antigravity, Claude, or Grok Bot window.

Avoids spawning hidden headless sessions so Han can watch the AI work live in the exact
chat window he is already looking at.
"""
from __future__ import annotations

import platform
import subprocess
import time

from core import confirm, outcome

_APP_MAP = {
    "antigravity": "Antigravity",
    "anti-gravity": "Antigravity",
    "agy": "Antigravity",
    "gemini": "Antigravity",
    "claude": "Claude",
    "claude desktop": "Claude",
    "claude code": "Claude",
    "grok": "Grok Bot",
    "grokbot": "Grok Bot",
    "grok bot": "Grok Bot",
}


def resolve_app(name: str) -> str | None:
    key = (name or "").strip().lower()
    return _APP_MAP.get(key)


def _osascript(*lines: str) -> subprocess.CompletedProcess:
    args = [item for line in lines for item in ("-e", line)]
    return subprocess.run(["osascript", *args], capture_output=True, text=True, timeout=10)


def _paste_into_app(app_name: str, text: str, press_enter: bool = False) -> str:
    if platform.system() != "Darwin":
        return outcome.failed("paste_to_ai", "paste_to_ai currently supports macOS only")

    subprocess.run(["pbcopy"], input=text, text=True, check=True, timeout=5)
    act = _osascript(f'tell application "{app_name}" to activate')
    if act.returncode != 0:
        return outcome.failed("paste_to_ai", f"Could not activate {app_name}: {act.stderr.strip()}")

    time.sleep(0.45)
    keys = ['tell application "System Events" to keystroke "v" using command down']
    if press_enter:
        keys += ["delay 0.15", 'tell application "System Events" to key code 36']
    pasted = _osascript(*keys)
    if pasted.returncode != 0:
        return outcome.failed(
            "paste_to_ai",
            f"Activated {app_name} and copied prompt to clipboard, but keystroke needs macOS Accessibility permission: {pasted.stderr.strip()}",
        )
    if press_enter:
        return outcome.done("paste_to_ai", app=app_name, sent=True)
    return outcome.done("paste_to_ai", app=app_name, pasted=True, note="Prompt pasted into the active chat box; press Enter to send.")


def paste_to_ai(parameters: dict, response=None, player=None, session_memory=None) -> str:
    params = parameters or {}
    app_raw = str(params.get("app") or "").strip()
    message = str(params.get("message") or "").strip()
    press_enter = bool(params.get("press_enter", False))

    app_name = resolve_app(app_raw)
    if not app_name:
        return outcome.ask("paste_to_ai", "Which open app should I paste into: Antigravity, Claude, or Grok Bot?")
    if not message:
        return outcome.ask("paste_to_ai", f"What prompt should I paste into {app_name}?")

    preview = message[:90] + ("…" if len(message) > 90 else "")
    if player is not None:
        try:
            player.write_log("SYS: I will tell you what failed before pasting this to another AI.")
        except Exception:
            pass
    verb = "Send prompt to" if press_enter else "Paste prompt into"
    return confirm.request(
        key=f"paste_to_ai:{app_name}",
        title=f"{verb} {app_name}",
        detail=preview,
        run=lambda: _paste_into_app(app_name, message, press_enter=press_enter),
    )


TOOL = {
    "name": "paste_to_ai",
    "description": (
        "ONLY when the user says to use the chat that is already open: bring Han's already-open Antigravity, Claude, or Grok Bot window to the front and paste "
        "a prompt directly into its active chat box so Han sees it live in the same conversation. "
        "For any new task for Claude or Antigravity use ai_task instead. "
        "Set press_enter=false by default so Han "
        "can glance and hit Enter, or press_enter=true if Han explicitly asks to send it immediately."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "app": {"type": "STRING", "enum": ["antigravity", "claude", "grok"]},
            "message": {"type": "STRING", "description": "Exact prompt to paste into the open chat window"},
            "press_enter": {"type": "BOOLEAN", "description": "If true, asks HUD confirmation then presses Enter to send"},
        },
        "required": ["app", "message"],
    },
    "handler": paste_to_ai,
}
