"""iMessage through the local iMessage Hub (127.0.0.1:8765).

Sending waits for the user's own yes (core/confirm.py), then goes through the
Hub's draft queue. The Hub may still show its own macOS dialog when incoming
texts were read recently; this file never works around that.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

from core import confirm, outcome

_URL = "http://127.0.0.1:8765/api/rpc"
_TOKEN = Path.home() / ".imessage-hub" / "token"


def _rpc(action: str, params: dict, timeout: float = 30.0) -> dict:
    req = urllib.request.Request(
        _URL,
        data=json.dumps({"action": action, "params": params}).encode("utf-8"),
        headers={"Authorization": f"Bearer {_TOKEN.read_text(encoding='utf-8').strip()}",
                 "Content-Type": "application/json"},
        method="POST")
    # No proxy: the token must never leave this machine.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"iMessage Hub: {e.read().decode('utf-8', 'replace')[:300]}") from e


def _is_handle(text: str) -> bool:
    return "@" in text or sum(c.isdigit() for c in text) >= 7


def _find(contact: str) -> list[dict]:
    """One-on-one chats for a name; exact name matches win over partial ones."""
    chats = _rpc("imsg_list_chats", {"query": contact, "include_previews": False}).get("chats") or []
    people = {}
    for c in chats:
        handle = str(c.get("chat_identifier") or "")
        if handle and not c.get("is_group"):
            people.setdefault(handle, {"handle": handle, "name": c.get("display_name") or handle,
                                       "chat_id": c.get("chat_id")})
    found = list(people.values())
    exact = [p for p in found if p["name"].casefold() == contact.casefold()]
    return exact or found


def _send(contact: str, text: str) -> str:
    if not contact or not text:
        return outcome.failed("imessage", "send needs both a contact and the text")
    if _is_handle(contact):
        person = {"handle": contact, "name": contact, "chat_id": None}
    else:
        found = _find(contact)
        if not found:
            return outcome.ask("imessage", f"no iMessage chat matches {contact}; what is the phone number?")
        if len(found) > 1:
            return outcome.ask("imessage", "which one is meant?",
                               matches=", ".join(f"{p['name']} ({p['handle']})" for p in found[:5]))
        person = found[0]

    def run() -> str:
        draft = _rpc("draft_create", {"recipient_handle": person["handle"], "recipient_name": person["name"],
                                      "chat_id": person["chat_id"], "body": text})
        # The Hub may hold this open for its own 120 s dialog.
        res = _rpc("draft_request_send", {"draft_id": draft["id"]}, timeout=150)
        if res.get("sent"):
            return outcome.done("imessage", to=person["name"])
        return outcome.failed("imessage", str(res.get("message") or res.get("reason") or "the Hub did not send it"),
                              to=person["name"])

    return confirm.request(key="imessage", title=f"Send iMessage to {person['name']} ({person['handle']})",
                           detail=text, run=run)


def imessage(parameters: dict, player=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or "").strip().lower()
    contact = str(p.get("contact") or "").strip()
    try:
        if action == "send":
            return _send(contact, str(p.get("text") or "").strip())
        if action == "style":
            res = _rpc("voice_get_profile", {"contact": contact} if contact else {})
        elif action == "read":
            if not contact:
                return outcome.failed("imessage", "read needs a contact")
            res = _rpc("imsg_read_chat", {"contact": contact, "limit": 15})
        elif action == "inbox":
            res = _rpc("imsg_get_triage_inbox", {"only_needs_reply": True, "limit": 15})
        else:
            return outcome.failed("imessage", f"unknown action '{action}'")
        return outcome.untrusted("imessage", json.dumps(res, ensure_ascii=False)[:8000])
    except Exception as e:
        return outcome.failed("imessage", f"{type(e).__name__}: {e}")


TOOL = {
    "name": "imessage",
    "description": (
        "The user's iMessage/SMS. style = how the user texts this contact; call it before writing a "
        "message for them. send = send 'text' to 'contact' (a name, phone number or email); it waits "
        "for the user's spoken yes. read = recent messages with a contact. inbox = messages that need "
        "a reply. Always use this for iMessage, never send_message."),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["style", "send", "read", "inbox"]},
            "contact": {"type": "STRING"},
            "text": {"type": "STRING", "description": "for send: the exact message"},
        },
        "required": ["action"],
    },
    "handler": imessage,
}
