"""What Mochi did recently."""
from __future__ import annotations

from core.activity import format_recent


def activity_log(parameters: dict, player=None) -> str:
    p = parameters or {}
    return format_recent(int(p.get("limit") or 20), str(p.get("query") or ""))


TOOL = {
    "name": "activity_log",
    "description": "What I did recently: tools run, drafts, coding jobs, imports. Use when the user asks what you did, what changed, or for a recap.",
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "limit": {"type": "INTEGER"},
            "query": {"type": "STRING"},
        },
    },
    "handler": activity_log,
}
