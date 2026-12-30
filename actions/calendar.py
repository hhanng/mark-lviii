"""Google Calendar read and create. Invites wait for the user's yes."""
from __future__ import annotations

from datetime import datetime, timedelta

from core import confirm, outcome
from core import google_api


def calendar(parameters: dict, player=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or "list").strip().lower()
    try:
        if action in ("list", "today"):
            days = 1 if action == "today" else int(p.get("days") or 2)
            rows = google_api.list_events(days)
            if not rows:
                return "No events in that window."
            return "\n".join(f"{r['start']}: {r['summary']}" for r in rows)

        if action == "create":
            summary = str(p.get("summary") or p.get("title") or "").strip()
            start = str(p.get("start") or "").strip()
            end = str(p.get("end") or "").strip()
            if not summary or not start:
                return outcome.failed("calendar", "create needs summary and start (ISO datetime)")
            if not end:
                try:
                    end = (datetime.fromisoformat(start) + timedelta(hours=1)).isoformat()
                except ValueError:
                    return outcome.failed("calendar", "start must be an ISO datetime")
            attendees = p.get("attendees") or []
            if isinstance(attendees, str):
                attendees = [a.strip() for a in attendees.split(",") if a.strip()]
            description = str(p.get("description") or "")

            def run() -> str:
                created = google_api.create_event(summary, start, end, description, attendees)
                return outcome.done("calendar", id=created.get("id"), summary=summary, start=start)

            if attendees:
                return confirm.request(
                    key="calendar_invite",
                    title=f"Create event and invite {', '.join(attendees)}",
                    detail=f"{summary} at {start}",
                    run=run,
                    same=f"cal|{summary}|{start}|{','.join(attendees)}".casefold(),
                )
            return run()
        return outcome.failed("calendar", f"unknown action '{action}'")
    except Exception as e:
        return outcome.failed("calendar", f"{type(e).__name__}: {e}")


TOOL = {
    "name": "calendar",
    "behavior": "BLOCKING",
    "description": (
        "Google Calendar. list/today = upcoming events. create = add an event "
        "(summary, start ISO, optional end). Inviting other people waits for the user's yes."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["list", "today", "create"]},
            "summary": {"type": "STRING"},
            "title": {"type": "STRING"},
            "start": {"type": "STRING"},
            "end": {"type": "STRING"},
            "description": {"type": "STRING"},
            "attendees": {"type": "ARRAY", "items": {"type": "STRING"}},
            "days": {"type": "INTEGER"},
        },
        "required": ["action"],
    },
    "handler": calendar,
}
