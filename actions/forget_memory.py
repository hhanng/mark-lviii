"""Forget a stored fact when the user asks."""
from __future__ import annotations

from core import outcome
from memory.memory_manager import forget_query


def forget_memory(parameters: dict, player=None) -> str:
    query = str((parameters or {}).get("query") or (parameters or {}).get("key") or "").strip()
    if not query:
        return outcome.ask("forget_memory", "what should I forget?")
    return forget_query(query)


TOOL = {
    "name": "forget_memory",
    "description": "Forget a stored fact about the user. Call when they say forget X, don't remember that, or delete that memory. query = what to forget.",
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {"query": {"type": "STRING"}, "key": {"type": "STRING"}},
        "required": ["query"],
    },
    "handler": forget_memory,
}
