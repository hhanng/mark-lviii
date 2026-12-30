"""USD expense tracking tool stored in Obsidian vault (Chi tiêu/YYYY-MM.md)."""
from __future__ import annotations


def expenses(parameters: dict, player=None) -> str:
    from datetime import date
    from core import outcome, secguard
    from life_modules import expenses as mod

    p = parameters or {}
    action = str(p.get("action") or "summary").strip().lower()
    try:
        if action == "add":
            if secguard.is_turn_tainted():
                return outcome.failed(
                    "expenses",
                    "Cannot log expenses while the turn is tainted by untrusted content.",
                )
            phrase = str(p.get("phrase") or p.get("text") or "").strip()
            raw_amt = p.get("amount")
            note = str(p.get("note") or "").strip()
            category = str(p.get("category") or "").strip()
            exp_date = str(p.get("date") or "").strip() or None

            if raw_amt is not None and str(raw_amt).strip():
                saved, _ = mod.add_expense(
                    amount=raw_amt, note=note, category=category, expense_date=exp_date,
                )
            elif phrase:
                parsed = mod.parse_expense_phrase(phrase)
                saved, _ = mod.add_expense(
                    amount=parsed.amount,
                    note=note or parsed.note,
                    category=category or parsed.category,
                    expense_date=exp_date or parsed.date,
                )
            else:
                return outcome.failed("expenses", "Provide an amount or phrase like 'I spent 12 dollars on lunch'.")

            return (
                f"Logged ${saved.amount:.2f} under {saved.category} "
                f"({saved.note}) on {saved.date}."
            )

        if action in ("summary", "total", "report"):
            period = str(p.get("period") or "month").strip().lower()
            ref = date.fromisoformat(p["date"]) if p.get("date") else None
            s = mod.summarize_expenses(period=period, ref_date=ref)
            if s["count"] == 0:
                return f"You have no expenses logged for {s['label']}."
            cat_str = ", ".join(f"{cat}: ${amt:.2f}" for cat, amt in s["by_category"])
            return (
                f"You spent ${s['total']:.2f} across {s['count']} expense(s) for {s['label']}. "
                f"By category: {cat_str}."
            )

        if action == "list":
            period = str(p.get("period") or "month").strip().lower()
            ref = date.fromisoformat(p["date"]) if p.get("date") else None
            s = mod.summarize_expenses(period=period, ref_date=ref)
            if not s["items"]:
                return f"No expenses logged for {s['label']}."
            lines = [f"- {e.date}: ${e.amount:.2f} [{e.category}] {e.note}" for e in s["items"][-20:]]
            return f"Expenses for {s['label']} (total ${s['total']:.2f}):\n" + "\n".join(lines)

        return outcome.failed("expenses", f"Unknown action '{action}'.")
    except Exception as exc:
        return outcome.failed("expenses", str(exc))


TOOL = {
    "name": "expenses",
    "description": (
        "Track personal USD expenses in the Obsidian vault (Chi tiêu/YYYY-MM.md). "
        "Use for 'I spent 12 dollars on lunch' (action='add'), 'how much did I spend this week/month' "
        "(action='summary', period='week'|'month'|'YYYY-MM'), or listing entries (action='list')."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["add", "summary", "list"]},
            "phrase": {"type": "STRING", "description": "Natural-language phrase like 'I spent 12 dollars on lunch'"},
            "amount": {"type": "STRING", "description": "USD amount like '12', '$12.50', '12 dollars'"},
            "category": {"type": "STRING", "description": "Optional category (food, coffee, groceries, transport, bills, health, shopping, entertainment, work, other)"},
            "note": {"type": "STRING"},
            "date": {"type": "STRING", "description": "Optional YYYY-MM-DD"},
            "period": {"type": "STRING", "description": "'week', 'month', or 'YYYY-MM'"},
        },
        "required": ["action"],
    },
    "handler": expenses,
}
