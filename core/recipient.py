"""Be 100% sure who a message or email is going to before any auto-send.

Exactly one match, with a verified phone number or email. Prefer the handle
already used in recent chat history. Any doubt returns the candidates so the
caller can ask, listing name and full handle.
"""
from __future__ import annotations

import re
from typing import Iterable

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def verified_handle(handle: str) -> bool:
    h = (handle or "").strip()
    if _EMAIL.match(h):
        return True
    digits = "".join(c for c in h if c.isdigit())
    return h.startswith("+") and 8 <= len(digits) <= 15


def label(person: dict) -> str:
    name = str(person.get("name") or "").strip() or "unknown"
    handle = str(person.get("handle") or "").strip()
    return f"{name} ({handle})" if handle else name


def listing(people: Iterable[dict]) -> str:
    return "; ".join(label(p) for p in list(people)[:8])


def decide(spoken: str, candidates: list[dict], *, recent_handles: set[str] | None = None,
           uncertain: bool = False, nickname_only: bool = False) -> tuple[dict | None, str]:
    """(person, "") when certain; (None, question) when the owner must choose.

    candidates: dicts with name, handle, and optional chat_id / used.
    """
    spoken = " ".join(str(spoken or "").split())
    recent = {h.strip() for h in (recent_handles or set()) if h}
    if uncertain or len(spoken) < 2:
        pool = candidates or []
        extra = listing(pool) if pool else "no verified handle"
        return None, f"not sure of the name '{spoken}'. Which contact? {extra}"

    # A full handle the owner typed or said is certain only if it is verified.
    if verified_handle(spoken) or ("@" in spoken and _EMAIL.match(spoken)):
        handle = spoken.strip()
        match = next((c for c in candidates if str(c.get("handle") or "").casefold() == handle.casefold()), None)
        person = match or {"name": handle, "handle": handle, "chat_id": None}
        if not verified_handle(person["handle"]):
            return None, f"that handle is not a full phone number or email: {handle}"
        return person, ""

    if nickname_only and len(candidates) != 1:
        return None, f"'{spoken}' is only a nickname. Which contact? {listing(candidates)}"

    verified = [c for c in candidates if verified_handle(str(c.get("handle") or ""))]
    if not verified:
        return None, f"no verified phone or email for '{spoken}'. Who, with the full number or email?"

    # Prefer handles already used in chat history.
    used = [c for c in verified if c.get("chat_id") is not None or str(c.get("handle")) in recent
            or c.get("used")]
    pool = used or verified

    def _fold(text: str) -> str:
        import unicodedata
        raw = unicodedata.normalize("NFD", str(text or "").casefold())
        return "".join(ch for ch in raw if unicodedata.category(ch) != "Mn").replace("đ", "d")

    spoken_fold = _fold(spoken)
    exact = [c for c in pool if _fold(c.get("name") or "") == spoken_fold]
    if len(exact) == 1:
        chosen = exact[0]
    elif len(exact) > 1:
        return None, f"several contacts match '{spoken}'. Which one? {listing(exact)}"
    elif len(pool) == 1 and not nickname_only:
        # One verified handle, but the spoken name was not an exact match.
        only = pool[0]
        name = str(only.get("name") or "")
        if spoken.casefold() not in name.casefold() and name.casefold() not in spoken.casefold():
            return None, f"'{spoken}' is only a partial match. Did you mean {label(only)}?"
        # Partial but unique: still ask, because speech can clip a name.
        return None, f"'{spoken}' is only a partial match for {label(only)}. Send to that exact handle?"
    else:
        return None, f"which contact is '{spoken}'? {listing(pool)}"

    if not verified_handle(str(chosen.get("handle") or "")):
        return None, f"{label(chosen)} has no verified phone or email"
    # Several handles for the same person and no recent chat to prefer.
    same_name = [c for c in verified if _fold(c.get("name") or "") == spoken_fold]
    handles = {str(c.get("handle")) for c in same_name}
    if len(handles) > 1 and chosen.get("chat_id") is None and str(chosen.get("handle")) not in recent:
        return None, f"{spoken} has several numbers or emails. Which one? {listing(same_name)}"
    # Never used before: ask before an auto-send.
    if chosen.get("chat_id") is None and str(chosen.get("handle")) not in recent and not chosen.get("used"):
        return None, f"{label(chosen)} has no recent chat. Send to that exact handle?"
    return chosen, ""
