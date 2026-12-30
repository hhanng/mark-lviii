"""Habit tracking tool stored in Obsidian vault (Thói quen/)."""
from __future__ import annotations


def habits(parameters: dict, player=None) -> str:
    from datetime import date
    from core import outcome, secguard
    from life_modules import habits as mod

    p = parameters or {}
    action = str(p.get("action") or "list").strip().lower()
    try:
        if action in ("define", "add", "track"):
            if secguard.is_turn_tainted():
                return outcome.failed(
                    "habits",
                    "Cannot define habits while the turn is tainted by untrusted content.",
                )
            raw = str(p.get("habit") or p.get("phrase") or p.get("name") or "").strip()
            if not raw:
                return outcome.failed("habits", "Tell me which habit(s) to track.")
            created = mod.define_habits(raw)
            names = ", ".join(name for name, _ in created)
            return f"Now tracking habit(s): {names}."

        if action in ("check_in", "checkin", "done"):
            if secguard.is_turn_tainted():
                return outcome.failed(
                    "habits",
                    "Cannot check in habits while the turn is tainted by untrusted content.",
                )
            raw = str(p.get("habit") or p.get("name") or p.get("phrase") or "").strip()
            if not raw:
                return outcome.failed("habits", "Which habit did you complete?")
            d_str = str(p.get("date") or "").strip() or None
            note = str(p.get("note") or "").strip()
            status, _ = mod.check_in_habit(raw, check_date=d_str, note=note)
            return (
                f"Checked in {status.name}. Current streak: {status.current_streak} day(s) "
                f"(best: {status.best_streak} day(s))."
            )

        if action in ("list", "status", "streaks"):
            ref = date.fromisoformat(p["date"]) if p.get("date") else None
            rows = mod.list_habits(ref_date=ref)
            if not rows:
                return "No habits tracked yet."
            lines = [
                f"- {h.name}: current streak {h.current_streak}d, best {h.best_streak}d ({h.total_checkins} total)"
                for h in rows
            ]
            return "Your habits:\n" + "\n".join(lines)

        return outcome.failed("habits", f"Unknown action '{action}'.")
    except Exception as exc:
        return outcome.failed("habits", str(exc))


TOOL = {
    "name": "habits",
    "description": (
        "Track daily habits and streaks in the Obsidian vault (Thói quen/). "
        "Use for 'track drinking water / gym / study English' (action='define'), "
        "voice check-ins like 'I went to the gym today' (action='check_in'), "
        "or checking streaks/status (action='list')."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["define", "check_in", "list"]},
            "habit": {"type": "STRING", "description": "Habit name or slash-separated list like 'drinking water / gym / study English'"},
            "date": {"type": "STRING", "description": "Optional YYYY-MM-DD check-in date"},
            "note": {"type": "STRING"},
        },
        "required": ["action"],
    },
    "handler": habits,
}
