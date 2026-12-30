"""A small plan → tool → observe loop for multi-step requests.

The live voice session already calls tools. This loop is for work that should
keep going after one tool result: secretary triage, a text command, a test
with a fake model. Irreversible tools are not executed here; the caller must
confirm them through core.confirm.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

IRREVERSIBLE = {
    "send", "send_email", "gmail_send", "imessage_send", "purchase", "delete",
    "shutdown", "restart",
}


@dataclass
class Step:
    kind: str  # call | say | ask | done
    name: str = ""
    args: dict = field(default_factory=dict)
    text: str = ""


@dataclass
class LoopResult:
    status: str  # done | ask | confirm | failed
    text: str
    observations: list[str] = field(default_factory=list)
    pending: Optional[Step] = None


def needs_confirm(name: str, args: dict | None = None) -> bool:
    n = (name or "").lower()
    if n in IRREVERSIBLE:
        return True
    action = str((args or {}).get("action") or "").lower()
    if n in ("imessage", "secretary") and action in ("send", "send_gif", "make_gif", "send_draft"):
        return True
    if n in ("file_controller",) and action == "delete":
        return True
    if n in ("mail", "gmail") and action in ("send", "reply"):
        return True
    if n in ("calendar",) and action in ("create", "invite", "delete"):
        return True
    return False


def run(request: str, decide: Callable[[str, list[str]], Step],
        execute: Callable[[str, dict], str], *, max_steps: int = 8,
        confirm: Callable[[Step], bool] | None = None) -> LoopResult:
    """Drive one request to a finish, a question, or a confirmation gate.

    `decide(request, observations)` is the model. `execute(name, args)` runs a
    tool. `confirm(step)` returns True only when a person already approved.
    """
    observations: list[str] = []
    request = (request or "").strip()
    if not request:
        return LoopResult("ask", "What should I do?", observations)

    for _ in range(max(1, max_steps)):
        step = decide(request, observations)
        if step.kind in ("say", "done"):
            return LoopResult("done", step.text or "Done.", observations)
        if step.kind == "ask":
            return LoopResult("ask", step.text or "Which one?", observations, step)
        if step.kind != "call" or not step.name:
            return LoopResult("failed", "The planner returned an unusable step.", observations)
        if needs_confirm(step.name, step.args):
            approved = bool(confirm and confirm(step))
            if not approved:
                return LoopResult("confirm", step.text or f"Confirm {step.name}?", observations, step)
        try:
            result = execute(step.name, step.args or {})
        except Exception as e:
            result = f"{step.name} failed: {type(e).__name__}: {e}"
        if isinstance(result, str) and ("failed" in result.lower() or "error" in result.lower()):
            try:
                retry = execute(step.name, step.args or {})
                if retry:
                    result = retry
            except Exception:
                pass
        observations.append(f"{step.name}: {result}")
    return LoopResult("done", observations[-1] if observations else "Stopped after the step limit.",
                      observations)
