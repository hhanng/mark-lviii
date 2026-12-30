"""Weekly review tool: generates/updates Nhật ký/Tuần YYYY-Www.md in the Obsidian vault."""
from __future__ import annotations


def weekly_review(parameters: dict, player=None) -> str:
    from datetime import date
    from core import outcome, secguard
    from life_modules.weekly_review import generate_weekly_review

    p = parameters or {}
    if secguard.is_turn_tainted():
        return outcome.failed(
            "weekly_review",
            "Cannot write weekly review while the turn is tainted by untrusted content.",
        )
    try:
        ref = date.fromisoformat(p["date"]) if p.get("date") else None
        week_str = str(p.get("week") or "").strip()
        res = generate_weekly_review(ref_date=ref, week_str=week_str)
        return (
            f"Weekly review updated at {res['rel_path']}: "
            f"{res['shift_count']} shift(s) ({res['total_hours']:g}h), "
            f"${res['expense_total']:.2f} spent across {res['expense_count']} expense(s), "
            f"{res['habit_count']} habit(s), {res['daily_count']} daily note(s), "
            f"and {res['project_count']} updated project(s)."
        )
    except Exception as exc:
        return outcome.failed("weekly_review", str(exc))


TOOL = {
    "name": "weekly_review",
    "description": (
        "Generate or refresh the weekly review note (Nhật ký/Tuần YYYY-Www.md) in the Obsidian vault, "
        "summarizing daily notes, Modish work shifts, USD expenses, habits, and updated projects. "
        "Use when the user says 'weekly review' or asks to summarize their week. Idempotent."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "week": {"type": "STRING", "description": "Optional ISO week like '2026-W53' (defaults to current week)"},
            "date": {"type": "STRING", "description": "Optional YYYY-MM-DD inside the target week"},
        },
    },
    "handler": weekly_review,
}
