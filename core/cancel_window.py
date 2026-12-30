"""Short cancel window after an owner-commanded send.

The send is queued, Mochi reads back the name and exact handle, and the owner
can say hủy / cancel before the window closes.
"""
from __future__ import annotations

import threading
import time
from typing import Callable, Optional

WINDOW_SECONDS = 8.0

_lock = threading.Lock()
_pending: Optional[dict] = None


def pending() -> bool:
    with _lock:
        return _pending is not None and time.monotonic() < _pending["until"]


def start(kind: str, readback: str, commit: Callable[[], str], cancel: Callable[[], str] | None = None,
          seconds: float | None = None) -> str:
    if seconds is None:
        seconds = WINDOW_SECONDS
    global _pending
    with _lock:
        _pending = {
            "kind": kind,
            "readback": readback,
            "commit": commit,
            "cancel": cancel,
            "until": time.monotonic() + seconds,
            "done": False,
        }
        token = _pending

    def _later():
        time.sleep(seconds)
        with _lock:
            current = _pending
            if current is not token or current.get("done"):
                return
            current["done"] = True
        try:
            commit()
        except Exception as e:
            print(f"[CancelWindow] commit failed: {e}")

    threading.Thread(target=_later, daemon=True, name="cancel-window").start()
    return (
        f"[CANCEL_WINDOW] {readback} "
        f"Say hủy within {int(seconds)} seconds to cancel. Do not ask for a yes."
    )


def hear(text: str) -> Optional[str]:
    """If a cancel window is open and the owner said hủy/cancel, cancel it."""
    global _pending
    low = (text or "").casefold()
    words = set(low.replace(".", " ").replace(",", " ").split())
    if not words & {"hủy", "huy", "cancel", "huỷ", "thôi", "stop", "đừng", "dung"}:
        return None
    with _lock:
        current = _pending
        if current is None or current.get("done") or time.monotonic() > current["until"] + 1:
            return None
        current["done"] = True
        _pending = None
    if current.get("cancel"):
        try:
            return current["cancel"]() or "Cancelled."
        except Exception as e:
            return f"Cancel failed: {e}"
    return "Cancelled. Nothing was sent."


def clear() -> None:
    global _pending
    with _lock:
        if _pending:
            _pending["done"] = True
        _pending = None
