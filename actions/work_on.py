"""Run a multi-step request: plan, call tools, observe, finish or ask once.

Short jobs stay in this turn. Long jobs go to background_tasks.
"""
from __future__ import annotations

from core import agent_loop, outcome


def work_on(parameters: dict, player=None) -> str:
    p = parameters or {}
    request = str(p.get("request") or p.get("task") or "").strip()
    if not request:
        return outcome.ask("work_on", "What should I work on?")
    long_job = bool(p.get("background")) or len(request) > 280
    if long_job:
        from actions.background_tasks import background_tasks
        return background_tasks({"action": "start", "task": request,
                                 "agent": p.get("agent") or "general",
                                 "minutes": p.get("minutes") or 15}, player=player)

    # Without a live model callback, hand the plan back so the voice model
    # keeps calling tools. Tests inject decide/execute through parameters.
    decide = p.get("_decide")
    execute = p.get("_execute")
    if callable(decide) and callable(execute):
        result = agent_loop.run(request, decide, execute, max_steps=int(p.get("max_steps") or 8),
                                confirm=p.get("_confirm"))
        if result.status == "ask":
            return outcome.ask("work_on", result.text)
        if result.status == "confirm":
            return outcome.ask("work_on", result.text)
        return outcome.done("work_on", result=result.text, steps=len(result.observations))

    return outcome.done(
        "work_on",
        plan="Break this into steps, call the matching tools one after another, "
             "use each result, and finish or ask one question.",
        request=request,
        note="Keep calling tools until the request is done. Confirm before sending, deleting or buying.",
    )


TOOL = {
    "name": "work_on",
    "description": (
        "A multi-step request: plan, use tools in order, check each result, then finish "
        "or ask one clarifying question. Set background=true for long work so the "
        "conversation can continue. Confirm before sending messages or email, deleting, or buying."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "request": {"type": "STRING"},
            "task": {"type": "STRING"},
            "background": {"type": "BOOLEAN"},
            "agent": {"type": "STRING"},
            "minutes": {"type": "INTEGER"},
        },
        "required": ["request"],
    },
    "handler": work_on,
}
