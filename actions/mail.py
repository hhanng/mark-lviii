"""Gmail read and send. Sending waits for the user's yes."""
from __future__ import annotations

from core import confirm, outcome
from core import google_api


def mail(parameters: dict, player=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or "inbox").strip().lower()
    try:
        if action in ("inbox", "unread", "search"):
            query = str(p.get("query") or "").strip()
            if action == "unread" or not query:
                query = query or "is:unread newer_than:3d -category:promotions -category:social"
            rows = google_api.list_mail(query, int(p.get("limit") or 10))
            if not rows:
                return "No matching mail."
            lines = [f"{r['from']}: {r['subject']} — {r['snippet']}" for r in rows]
            return outcome.untrusted("email", "\n".join(lines))

        if action == "send":
            to = str(p.get("to") or "").strip()
            subject = str(p.get("subject") or "").strip() or "(no subject)"
            body = str(p.get("body") or p.get("text") or "").strip()
            commanded = bool(p.get("commanded"))
            try:
                from core.owner_turn import asked_to_send
                if commanded and not asked_to_send():
                    commanded = False
            except Exception:
                commanded = False
            if not to or not body:
                return outcome.failed("mail", "send needs to and body")
            from core.recipient import verified_handle
            if not verified_handle(to) or "@" not in to:
                return outcome.ask("mail", f"need the exact email address, not '{to}'")

            def run() -> str:
                sent = google_api.send_mail(to, subject, body)
                return outcome.done("mail", id=sent.get("id"), to=to, subject=subject)

            if commanded:
                from core import cancel_window
                return cancel_window.start(
                    "mail", f"Gửi email cho {to}: {subject}", run,
                    lambda: f"Đã hủy, chưa gửi email cho {to}.")

            return confirm.request(
                key="mail_send",
                title=f"Send email to {to}",
                detail=f"{subject}\n{body}",
                run=run,
                same=f"mail|{to}|{subject}|{body}".casefold(),
            )
        return outcome.failed("mail", f"unknown action '{action}'")
    except Exception as e:
        return outcome.failed("mail", f"{type(e).__name__}: {e}")


TOOL = {
    "name": "mail",
    "behavior": "BLOCKING",
    "description": (
        "Gmail. inbox/unread/search = read mail (query optional). send = send an email; "
        "NOT done until the user says yes. Never send without that yes."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["inbox", "unread", "search", "send"]},
            "commanded": {"type": "BOOLEAN", "description": "true only when the user himself ordered this exact email"},
            "query": {"type": "STRING"},
            "to": {"type": "STRING"},
            "subject": {"type": "STRING"},
            "body": {"type": "STRING"},
            "text": {"type": "STRING"},
            "limit": {"type": "INTEGER"},
        },
        "required": ["action"],
    },
    "handler": mail,
}
