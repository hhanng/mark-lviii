"""The owner's latest spoken or typed words.

Tool calls cannot mark themselves as owner-commanded. A send runs without a
second yes only when these words themselves asked to send.
"""
from __future__ import annotations

import re
import threading
import time

_lock = threading.Lock()
_text = ""
_at = 0.0
_MAX_AGE = 90.0

_SEND_RE = re.compile(
    r"(?:\b(?:send|text|message|imessage|email|reply|tell|dm)\b|nhắn|\bnhan\b|gửi|\bgui\b)",
    re.IGNORECASE,
)


def note(text: str) -> None:
    global _text, _at
    with _lock:
        _text = " ".join(str(text or "").split())
        _at = time.monotonic()


def current() -> str:
    with _lock:
        if not _text or time.monotonic() - _at > _MAX_AGE:
            return ""
        return _text


def asked_to_send() -> bool:
    words = current()
    return bool(words) and bool(_SEND_RE.search(words))
