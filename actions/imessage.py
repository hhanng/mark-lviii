"""iMessage through the local iMessage Hub (127.0.0.1:8765).

Sending waits for the user's own yes (core/confirm.py), then approves the Hub
draft with the Hub's command for a person's approval. The owner chose this on
2026-12-29 so that one yes is enough: the Hub's own macOS dialog is skipped here,
and only here. So _approve() must never run outside a confirm.request() callback.
"""
from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

from core import confirm, outcome

_URL = "http://127.0.0.1:8765/api/rpc"
_TOKEN = Path.home() / ".imessage-hub" / "token"
_HUB = Path.home() / ".imessage-hub" / "venv" / "bin" / "imessage-hub"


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


def _approve(draft_id: int) -> dict:
    r = subprocess.run([str(_HUB), "approve", str(int(draft_id)), "--yes"],
                       capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        why = (r.stderr or r.stdout).strip().splitlines() or ["no reason given"]
        return {"sent": False, "message": why[-1][:300]}
    return json.loads(r.stdout)


def _is_handle(text: str) -> bool:
    return "@" in text or sum(c.isdigit() for c in text) >= 7


def _dial(handle: str) -> str:
    """A number with its country code. Without one, Messages guesses, and it sent
    a Dallas number to Vietnam (+84). US area codes never start with 0 or 1."""
    digits = "".join(c for c in handle if c.isdigit())
    if "@" in handle or handle.strip().startswith("+"):
        return handle.strip()
    if len(digits) == 10 and digits[0] in "23456789":
        return "+1" + digits
    if len(digits) == 11 and digits[0] == "1":
        return "+" + digits
    if len(digits) == 10 and digits[0] == "0":
        return "+84" + digits[1:]
    return handle.strip()


def _find(contact: str) -> list[dict]:
    """One-on-one chats for a name; exact name matches win over partial ones."""
    chats = _rpc("imsg_list_chats", {"query": contact, "include_previews": False}).get("chats") or []
    people = {}
    for c in chats:
        handle = str(c.get("chat_identifier") or "")
        if handle and not c.get("is_group"):
            people.setdefault(handle, {"handle": handle, "name": c.get("display_name") or handle,
                                       "chat_id": c.get("chat_id")})
    # The same ten digits under +1 and a wrongly guessed +84 are one person.
    found = [p for h, p in people.items()
             if not (h.startswith("+84") and len(h) == 13 and "+1" + h[3:] in people)]
    exact = [p for p in found if p["name"].casefold() == contact.casefold()]
    return exact or found


def _send(contact: str, text: str) -> str:
    if not contact or not text:
        return outcome.failed("imessage", "send needs both a contact and the text")
    if _is_handle(contact):
        number = _dial(contact)
        if "@" not in number and not number.startswith("+"):
            return outcome.ask("imessage", f"which country code does {contact} have?")
        person = {"handle": number, "name": number, "chat_id": None}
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
        try:
            res = _approve(draft["id"])
        except subprocess.TimeoutExpired:
            return outcome.unverified("imessage", "the Hub took too long; check Messages before sending again",
                                      to=person["name"])
        if res.get("sent"):
            return outcome.unverified("imessage", "handed to Messages; it shows there if delivery fails",
                                      to=person["name"])
        return outcome.failed("imessage", str(res.get("message") or res.get("error") or "the Hub did not send it"),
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
            "contact": {"type": "STRING", "description": (
                "the name exactly as the user says it, never translated: 'chú Khan' stays "
                "'chú Khan', not 'Uncle Khan'. Or a phone number or email")},
            "text": {"type": "STRING", "description": "for send: the exact message"},
        },
        "required": ["action"],
    },
    "handler": imessage,
}
