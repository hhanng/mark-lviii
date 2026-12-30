"""Start a FaceTime video, FaceTime audio or phone call (macOS).

People are resolved the same way as for iMessage. macOS asks the user to press
Call before anything rings, which is the confirmation.
"""
from __future__ import annotations

import platform
import subprocess
from urllib.parse import quote

from actions import imessage
from core import outcome

_SCHEMES = {"video": "facetime", "audio": "facetime-audio", "phone": "tel"}


def _handle(contact: str):
    """Resolve a spoken name to one phone number through iMessage Hub."""
    entry = imessage._entry("people", contact)
    lookup = (entry.get("search") or entry.get("name") or contact) if entry else contact
    if entry and entry.get("handles"):
        phones = [h for h in entry["handles"] if "@" not in h]
        if len(phones) == 1:
            return phones[0], entry["name"], None
        if len(phones) > 1:
            return None, "", outcome.ask(
                "call", "which number is meant?",
                matches=", ".join(f"{entry['name']} ({p})" for p in phones[:5]))
    person, err = imessage._resolve_for_send(lookup, uncertain=False)
    if err:
        # A unique contact with no recent chat still has a number to call.
        try:
            found = imessage._candidates(lookup)
        except Exception as exc:
            return None, "", outcome.failed("call", str(exc))
        phones = [p for p in found if str(p.get("handle") or "").startswith("+")]
        names = {imessage._fold_name(p.get("name") or "") for p in phones}
        if len(phones) == 1:
            return phones[0]["handle"], phones[0]["name"], None
        if len(names) == 1 and len(phones) > 1:
            return None, "", outcome.ask(
                "call", "which number is meant?",
                matches=", ".join(f"{p['name']} ({p['handle']})" for p in phones[:5]))
        # FaceTime can use an email when the contact has no phone number.
        emails = [p for p in found if "@" in str(p.get("handle") or "")]
        if not phones and len(emails) == 1:
            return emails[0]["handle"], emails[0]["name"], None
        local = [p for p in found if "@" not in str(p.get("handle") or "")
                 and not str(p.get("handle") or "").startswith("+")]
        if len(local) == 1:
            return None, "", outcome.ask(
                "call", f"which country code does {local[0]['handle']} have?")
        return None, "", err
    return person["handle"], person["name"], None


def call(parameters: dict, player=None) -> str:
    p = parameters or {}
    contact = str(p.get("contact") or "").strip()
    kind = str(p.get("kind") or "video").strip().lower()
    if platform.system() != "Darwin":
        return outcome.failed("call", "only macOS is supported")
    if not contact or kind not in _SCHEMES:
        return outcome.ask("call", "Who should I call, and video, audio or phone?")
    if imessage._entry("groups", contact):
        return outcome.failed("call", "group calls cannot be started from here; call one person")
    try:
        handle, name, err = _handle(contact)
    except Exception as e:
        return outcome.failed("call", f"{type(e).__name__}: {e}")
    if err:
        return err
    if kind == "phone" and "@" in handle:
        try:
            phones = [p for p in imessage._contacts(name) if p["handle"].startswith("+")]
        except Exception as e:
            return outcome.failed("call", f"{type(e).__name__}: {e}")
        if len(phones) > 1:
            return outcome.ask("call", "which number is meant?",
                               matches=", ".join(f"{p['name']} ({p['handle']})" for p in phones[:5]))
        handle = phones[0]["handle"] if phones else handle
    if kind == "phone" and "@" in handle:
        return outcome.failed("call", f"no phone number saved for {name}; try FaceTime")
    url = f"{_SCHEMES[kind]}://{quote(handle, safe='+@.')}"
    if subprocess.run(["open", url], timeout=10).returncode != 0:
        return outcome.failed("call", "macOS could not start the call")
    return outcome.unverified("call", "the Mac is asking to confirm; the user presses Call",
                              to=name, kind=kind)


TOOL = {
    "name": "call",
    "description": (
        "Call someone: kind video = FaceTime (default), audio = FaceTime audio, phone = phone "
        "call through the iPhone. contact = the name or nickname exactly as the user says it "
        "('chú', 'dì'), or a number."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "contact": {"type": "STRING"},
            "kind": {"type": "STRING", "enum": ["video", "audio", "phone"]},
        },
        "required": ["contact"],
    },
    "handler": call,
}
