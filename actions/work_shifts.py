"""Work shifts tool for Modish Nail Bar (stored in Obsidian vault)."""
from __future__ import annotations


def work_shifts(parameters: dict, player=None) -> str:
    from datetime import date
    from core import outcome, secguard
    from life_modules import shifts as mod

    p = parameters or {}
    action = str(p.get("action") or "list").strip().lower()
    try:
        if action in ("add", "edit", "update"):
            if secguard.is_turn_tainted():
                return outcome.failed(
                    "work_shifts",
                    "Cannot modify work shifts while the turn is tainted by untrusted content.",
                )
            phrase = str(p.get("phrase") or p.get("text") or "").strip()
            date_arg = str(p.get("date") or "").strip()
            start_arg = str(p.get("start") or "").strip()
            end_arg = str(p.get("end") or "").strip()
            note = str(p.get("note") or "").strip()

            if date_arg and start_arg and end_arg:
                d_iso = mod.parse_shift_date(date_arg)
                s_t, e_t, hrs = mod.parse_time_range(f"{start_arg} to {end_arg}")
                shift = mod.Shift(date=d_iso, start=s_t, end=e_t, hours=hrs, note=note)
            elif phrase:
                shift = mod.parse_shift_phrase(phrase)
                if note:
                    shift.note = note
            else:
                return outcome.failed(
                    "work_shifts",
                    "Provide either phrase (e.g. 'I work Saturday 10 to 6') or date + start + end.",
                )

            explicit_remind = "remind_evening_before" in p
            want_remind = bool(p.get("remind_evening_before", False))
            rem_report: dict = {}
            auto_reschedule = (action in ("edit", "update")) and not explicit_remind
            saved, _ = mod.upsert_shift(
                shift,
                replace_existing=True,
                preserve_existing=(action == "add"),
                reschedule_reminder=auto_reschedule,
                player=player,
                reminder_report=rem_report,
            )
            rem_msg = ""
            if rem_report.get("failed"):
                rem_msg = " Failed to cancel the previous evening-before reminder."
            elif want_remind:
                rem_time = str(p.get("reminder_time") or "20:00").strip()
                rem_res = mod.schedule_evening_before_reminder(saved, reminder_time=rem_time, player=player)
                prefix = " Cancelled the previous evening-before reminder." if rem_report.get("cancelled") else ""
                rem_msg = f"{prefix} {rem_res}"
            elif rem_report.get("rescheduled"):
                resched = str(rem_report["rescheduled"])
                if "already passed" in resched.lower():
                    rem_msg = f" Cancelled the previous evening-before reminder. {resched}"
                else:
                    rem_msg = (
                        f" Cancelled the previous evening-before reminder and rescheduled it "
                        f"for {rem_report.get('reminder_time', '20:00')}: {resched}"
                    )
            elif rem_report.get("cancelled"):
                rem_msg = " Cancelled the previous evening-before reminder."

            verb = "Updated" if action in ("edit", "update") else "Saved"
            return (
                f"{verb} your {mod.WORKPLACE} shift: {saved.day_name} {saved.date}, "
                f"{saved.start} to {saved.end} ({saved.hours:g} hours).{rem_msg}"
            )

        if action in ("remove", "delete"):
            if secguard.is_turn_tainted():
                return outcome.failed(
                    "work_shifts",
                    "Cannot remove work shifts while the turn is tainted by untrusted content.",
                )
            date_arg = str(p.get("date") or p.get("phrase") or "").strip()
            if not date_arg:
                return outcome.failed("work_shifts", "Specify which shift date to remove.")
            d_iso = mod.parse_shift_date(date_arg)
            rem_report: dict = {}
            if mod.remove_shift(d_iso, reminder_report=rem_report):
                if rem_report.get("failed"):
                    rem_note = " Failed to cancel its evening-before reminder."
                elif rem_report.get("cancelled"):
                    rem_note = " Cancelled its evening-before reminder."
                else:
                    rem_note = ""
                return f"Removed your {mod.WORKPLACE} shift on {d_iso}.{rem_note}"
            return f"No {mod.WORKPLACE} shift found on {d_iso}."

        if action == "next":
            nxt = mod.get_next_shift()
            if not nxt:
                return f"You have no upcoming {mod.WORKPLACE} shifts scheduled."
            return f"Your next {mod.WORKPLACE} shift is {nxt.day_name} {nxt.date} from {nxt.start} to {nxt.end} ({nxt.hours:g} hours)."

        if action in ("weekly_hours", "hours", "summary"):
            ref = date.fromisoformat(p["date"]) if p.get("date") else None
            w_start, w_end, rows, total = mod.get_week_shifts(ref_date=ref)
            if not rows:
                return f"You have 0 hours scheduled at {mod.WORKPLACE} for {w_start.isoformat()} to {w_end.isoformat()}."
            parts = [f"{s.day_name} {s.date} ({s.start}-{s.end}, {s.hours:g}h)" for s in rows]
            return (
                f"You have {total:g} hours across {len(rows)} shift(s) at {mod.WORKPLACE} "
                f"({w_start.isoformat()} to {w_end.isoformat()}): " + "; ".join(parts) + "."
            )

        if action == "list":
            rows = mod.load_shifts()
            if not rows:
                return f"No {mod.WORKPLACE} shifts recorded yet."
            lines = [f"- {s.day_name} {s.date}: {s.start}-{s.end} ({s.hours:g}h)" + (f" — {s.note}" if s.note else "") for s in rows[-14:]]
            return f"{mod.WORKPLACE} shifts:\n" + "\n".join(lines)

        return outcome.failed("work_shifts", f"Unknown action '{action}'.")
    except Exception as exc:
        return outcome.failed("work_shifts", str(exc))


TOOL = {
    "name": "work_shifts",
    "description": (
        "Track receptionist work shifts at Modish Nail Bar in the Obsidian vault "
        "(Công việc/Modish ca làm.md). Use for 'I work Saturday 10 to 6', editing or removing shifts, "
        "'when do I work next' (action='next'), weekly hours total (action='weekly_hours'), "
        "and optional evening-before reminders (remind_evening_before=true)."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["add", "edit", "remove", "list", "next", "weekly_hours"],
            },
            "phrase": {"type": "STRING", "description": "Natural-language shift phrase, e.g. 'I work Saturday 10 to 6'"},
            "date": {"type": "STRING", "description": "Shift date (YYYY-MM-DD or weekday like 'Saturday')"},
            "start": {"type": "STRING", "description": "Start time, e.g. '10:00' or '10am'"},
            "end": {"type": "STRING", "description": "End time, e.g. '18:00' or '6pm'"},
            "note": {"type": "STRING"},
            "remind_evening_before": {"type": "BOOLEAN", "description": "Set an evening-before reminder"},
            "reminder_time": {"type": "STRING", "description": "Evening reminder time in HH:MM (default 20:00)"},
        },
        "required": ["action"],
    },
    "handler": work_shifts,
}
