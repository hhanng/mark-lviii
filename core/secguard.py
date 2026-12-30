"""Turn taint and outbound URL gates.

Untrusted content (messages, mail, web, screen, skills) marks the current turn
tainted. While tainted, a URL with a query string or an unfamiliar host cannot
leave the machine until the owner says yes. A new owner utterance clears taint.
"""
from __future__ import annotations

import re
import threading
from urllib.parse import urlparse

_lock = threading.Lock()
_tainted = False
_source = ""

_FAMILIAR = (
    "google.com", "youtube.com", "github.com", "gmail.com", "apple.com",
    "icloud.com", "wikipedia.org", "stackoverflow.com", "microsoft.com",
    "live.com", "outlook.com", "office.com",
)

_URL = re.compile(r"https?://[^\s]+", re.I)
_TOKENISH = re.compile(r"[A-Za-z0-9_\-]{24,}")


def taint(source: str = "external") -> None:
    global _tainted, _source
    with _lock:
        _tainted = True
        _source = str(source or "external")[:40]


def clear() -> None:
    global _tainted, _source
    with _lock:
        _tainted = False
        _source = ""


def is_turn_tainted() -> bool:
    with _lock:
        return _tainted


def note_result(text: str, source: str = "tool") -> None:
    blob = str(text or "")
    if "<<<UNTRUSTED" in blob or "UNTRUSTED_EXTERNAL_DATA" in blob:
        taint(source)


def _host_familiar(host: str) -> bool:
    host = (host or "").lower().rstrip(".")
    if not host:
        return False
    return any(host == item or host.endswith("." + item) for item in _FAMILIAR)


def url_risk(url: str) -> str:
    """Why this URL must wait while the turn is tainted, or '' if it may proceed."""
    if not is_turn_tainted():
        return ""
    raw = (url or "").strip()
    if not raw or raw.casefold() in ("about:blank", "about:blank/"):
        return ""
    parsed = urlparse(raw if "://" in raw else "https://" + raw)
    if parsed.scheme and parsed.scheme not in ("http", "https", "about"):
        return f"scheme {parsed.scheme}"
    if parsed.query:
        return "query parameters"
    if parsed.hostname and not _host_familiar(parsed.hostname):
        return "unfamiliar domain"
    return ""


def query_risk(query: str) -> str:
    if not is_turn_tainted():
        return ""
    text = str(query or "")
    for match in _URL.findall(text):
        why = url_risk(match)
        if why:
            return why
    if _TOKENISH.search(text) and ("?" in text or "http" in text.lower()):
        return "query parameters"
    return ""


def confirm_outbound(kind: str, target: str, run):
    """Run now, or park behind the owner's yes when the turn is tainted."""
    why = url_risk(target) if "://" in target or target.startswith("www.") else query_risk(target)
    if not why and is_turn_tainted() and kind == "web_search":
        why = query_risk(target)
    if not why:
        return run()
    from core import confirm
    return confirm.request(
        key=f"outbound_{kind}",
        title=f"Open or search {target[:80]}",
        detail=f"This turn already read outside content. {why}: {target[:180]}",
        run=run,
        same=f"{kind}|{target}".casefold(),
    )
