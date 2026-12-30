"""Gmail and Calendar using the token the owner already connected.

Looks for config/token.json, then token.json next to the project. Never stores
a client secret in source. Sending mail and creating events with guests are
outward actions: callers must confirm first.
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta
from email.mime.text import MIMEText
from pathlib import Path

_BASE = Path(__file__).resolve().parent.parent
_TOKENS = [_BASE / "config" / "token.json", _BASE / "token.json"]


def token_path() -> Path | None:
    return next((p for p in _TOKENS if p.is_file()), None)


def service(api: str, version: str):
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    path = token_path()
    if path is None:
        raise RuntimeError("Google is not connected on this computer (no token.json).")
    creds = Credentials.from_authorized_user_file(str(path))
    return build(api, version, credentials=creds, cache_discovery=False)


def list_mail(query: str, limit: int = 10) -> list[dict]:
    gmail = service("gmail", "v1").users().messages()
    found = gmail.list(userId="me", q=query, maxResults=limit).execute().get("messages", [])
    mails = []
    for item in found:
        msg = gmail.get(userId="me", id=item["id"], format="metadata",
                        metadataHeaders=["From", "Subject", "Date"]).execute()
        head = {h["name"]: h["value"] for h in msg.get("payload", {}).get("headers", [])}
        mails.append({"id": item["id"], "from": head.get("From", ""),
                      "subject": head.get("Subject", ""), "date": head.get("Date", ""),
                      "snippet": (msg.get("snippet") or "")[:200]})
    return mails


def send_mail(to: str, subject: str, body: str) -> dict:
    raw = MIMEText(body, _charset="utf-8")
    raw["to"] = to
    raw["subject"] = subject
    encoded = base64.urlsafe_b64encode(raw.as_bytes()).decode("ascii")
    sent = service("gmail", "v1").users().messages().send(
        userId="me", body={"raw": encoded}).execute()
    if not sent.get("id"):
        raise RuntimeError("Gmail did not return a message id")
    return sent


def list_events(days: int = 2) -> list[dict]:
    start = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    found = service("calendar", "v3").events().list(
        calendarId="primary", timeMin=start.isoformat(),
        timeMax=(start + timedelta(days=days)).isoformat(),
        singleEvents=True, orderBy="startTime", maxResults=20).execute().get("items", [])
    out = []
    for e in found:
        start_at = (e.get("start") or {}).get("dateTime") or (e.get("start") or {}).get("date")
        out.append({"id": e.get("id"), "start": start_at, "summary": e.get("summary") or "(no title)",
                    "attendees": [a.get("email") for a in e.get("attendees") or [] if a.get("email")]})
    return out


def create_event(summary: str, start_iso: str, end_iso: str, description: str = "",
                 attendees: list[str] | None = None) -> dict:
    body = {
        "summary": summary,
        "description": description,
        "start": {"dateTime": start_iso},
        "end": {"dateTime": end_iso},
    }
    if attendees:
        body["attendees"] = [{"email": a} for a in attendees]
    created = service("calendar", "v3").events().insert(calendarId="primary", body=body).execute()
    if not created.get("id"):
        raise RuntimeError("Calendar did not return an event id")
    return created
