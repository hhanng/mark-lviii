"""Turn proactive check-ins off, quieter, or more often, by voice."""
from __future__ import annotations

from core import outcome


def _level() -> str:
    try:
        from memory.config_manager import load_api_keys
        return str(load_api_keys().get("proactivity") or "normal").strip().lower()
    except Exception:
        return "normal"


def proactivity(parameters: dict, player=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or p.get("level") or "status").strip().lower()
    aliases = {"off": "off", "quiet": "low", "low": "low", "down": "low",
               "normal": "normal", "default": "normal", "more": "high",
               "high": "high", "up": "high", "status": "status"}
    level = aliases.get(action, "")
    if action == "status" or not level:
        return outcome.done("proactivity", level=_level())
    try:
        from memory.config_manager import _save_flag
        _save_flag("proactivity", level)
    except Exception as e:
        return outcome.failed("proactivity", str(e))
    try:
        from core.routines import desktop
        eng = desktop.engine()
        if eng:
            for name, enabled in (("checkin", level != "off"),
                                  ("digest_midday", level == "high")):
                found = eng.find_builtin(name)
                if found:
                    eng.update(found["id"], enabled=enabled)
    except Exception:
        pass
    return outcome.done("proactivity", level=level)


TOOL = {
    "name": "proactivity",
    "description": (
        "How often Mochi speaks up unprompted. off = never. low/quiet = rare. "
        "normal = default. high/more = more often, including the mid-day digest. "
        "status = current level. Use when the user says stop interrupting, be quieter, or check in more."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING",
                       "enum": ["status", "off", "low", "quiet", "normal", "high", "more"]},
            "level": {"type": "STRING"},
        },
    },
    "handler": proactivity,
}
