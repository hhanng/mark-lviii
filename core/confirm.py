"""
core/confirm.py — a confirmation the model cannot forge.

THE PROBLEM WITH THE OLD GATE
    computer_settings guarded shutdown and restart like this:

        confirmed = str(params.get("confirmed", "")).lower()
        if confirmed not in ("yes", "true", "1", "confirm"):
            return "Please confirm by calling again with confirmed=yes."

    `confirmed` is a tool parameter, which means the *model* writes it. Nothing
    stops it from sending confirmed=yes on the first call, and nothing checks
    that a human was ever involved. It is a convention, not a gate — and its
    coverage was two actions, so deleting files and switching off the WiFi the
    assistant is talking over went through with no gate at all.

THE DESIGN HERE
    The confirmation token is issued by the *interface*, never by the model:

      1. An action calls `request(...)` with a callable that does the real work.
      2. This module hands the UI a banner with CONFIRM / CANCEL and returns
         IMMEDIATELY with a sentence for the model to say out loud.
      3. If — and only if — the user presses CONFIRM, the UI calls `resolve()`,
         which runs the stored callable off the Qt thread.
      4. Or the user says yes. main.py passes what the MICROPHONE heard to
         `voice_turn()`; the model has no way to call it. The yes counts only as
         the whole reply to the question, right after the assistant asked it.

    Nothing blocks. The model keeps talking while the banner is up, so this
    costs no latency at all; in fact it is cheaper than the old gate, which
    burned two tool round trips (reject, then re-call) on every shutdown.

WHAT BELONGS HERE AND WHAT DOES NOT
    Only genuinely irreversible things. Anything that can be reversed should be
    done at once and pushed onto core/undo.py instead — undo is faster than a
    question, and an assistant that asks before every action is one nobody uses.
"""

from __future__ import annotations

import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from typing import Callable, Optional

# A pending confirmation is abandoned after this long. Chosen to outlast a
# normal "hang on, let me look at the screen" pause without leaving a live
# shutdown button sitting on the HUD for the rest of the day.
TIMEOUT_SECONDS = 90.0


@dataclass
class _Pending:
    key:     str
    title:   str
    detail:  str
    run:     Callable[[], str]
    at:      float
    # Plugins written for Torvis (the same file runs in both) pass these:
    # what to do with the result once it ran, and what to do when it is
    # cancelled, expires or cannot be asked - a caller waiting on the answer
    # (plugins/screen_agent) is released at once.
    report:    Optional[Callable[[str], None]] = None
    on_cancel: Optional[Callable[[], None]] = None
    # Spoken answers: asking -> armed (question was spoken) -> lapsed (the talk moved on).
    voice:     str = "asking"
    spoken:    bool = False


_pending: Optional[_Pending] = None
_lock = threading.Lock()

# Set once at startup by main.py. Signature: (title, detail) -> None for show,
# and () -> None for hide. Both are marshalled onto the Qt thread by the UI.
_show_cb: Optional[Callable[[str, str], None]] = None
_hide_cb: Optional[Callable[[], None]] = None
_log_cb:  Optional[Callable[[str], None]] = None
_say_cb:  Optional[Callable[[str], None]] = None


def bind(show, hide, log=None, say=None) -> None:
    """Wire this module to the HUD. Called once from main.py at startup."""
    global _show_cb, _hide_cb, _log_cb, _say_cb
    _show_cb, _hide_cb, _log_cb, _say_cb = show, hide, log, say


def _log(msg: str) -> None:
    if _log_cb:
        try:
            _log_cb(msg)
        except Exception:
            pass


def _call(fn, *args) -> None:
    if fn is None:
        return
    try:
        fn(*args)
    except Exception as e:
        print(f"[Confirm] callback failed: {type(e).__name__}: {e}")


def request(key: str, title: str, detail: str, run: Callable[[], str],
            report: Optional[Callable[[str], None]] = None,
            on_cancel: Optional[Callable[[], None]] = None,
            always: Optional[Callable[[], None]] = None,
            on_behalf: bool = False) -> str:
    """Park an irreversible action behind the on-screen gate.

    `report(result)` receives what `run` returned once it ran; `on_cancel()`
    is called when it is cancelled, expires or cannot be asked. `always` and
    `on_behalf` are accepted for plugins written for Torvis: here every such
    step is simply asked, as a plain confirmation.

    Returns the sentence the tool should hand back to the model — phrased as an
    instruction so the assistant asks the user out loud in their own language,
    rather than reading an English string verbatim."""
    global _pending

    if _show_cb is None:
        # No interface bound (headless, or a very early call). Refuse rather
        # than silently performing something irreversible.
        _call(on_cancel)
        return (f"I cannot confirm '{title}' right now because the interface is "
                f"not available, so I have not done it.")

    with _lock:
        p = _pending
        if (p and p.voice == "armed" and time.monotonic() - p.at <= TIMEOUT_SECONDS
                and (p.key, p.title, p.detail) == (key, title, detail)):
            # The model called again on hearing the yes. Replacing the question
            # here would throw that yes away.
            return "[CONFIRMATION_PENDING] Already asked; the app is handling the user's answer."
        _pending = _Pending(key=key, title=title, detail=detail,
                            run=run, at=time.monotonic(),
                            report=report, on_cancel=on_cancel)

    try:
        _show_cb(title, detail)
    except Exception as e:
        with _lock:
            _pending = None
        _call(on_cancel)
        return f"Could not ask for confirmation: {e}. Nothing was done."

    _log(f"SYS: Awaiting confirmation — {title}")
    return (
        f"[CONFIRMATION_PENDING] NOT done yet. {title}. Content: {detail}\n"
        f"Now say in the user's own language exactly who or what this affects and the "
        f"content (word for word for a message, a short summary for a long task), then "
        f"ask for a yes. The app hears the yes itself and does it: do NOT call this tool "
        f"again on a yes, and do not claim it is done until you are told the result. If "
        f"they want a change, call the tool again with the new content."
    )


def resolve(accepted: bool) -> None:
    """Called by the UI when the user presses CONFIRM or CANCEL.

    Runs the stored callable on a worker thread — this is invoked from the Qt
    thread, and shutting the machine down from inside a button handler would
    freeze the interface on its way out."""
    global _pending

    with _lock:
        p, _pending = _pending, None

    if _hide_cb:
        try:
            _hide_cb()
        except Exception:
            pass

    if p is None:
        return

    if time.monotonic() - p.at > TIMEOUT_SECONDS:
        _log(f"SYS: Confirmation expired — {p.title}")
        _call(p.on_cancel)
        return

    if not accepted:
        _log(f"SYS: Cancelled — {p.title}")
        _call(p.on_cancel)
        return

    def _worker():
        try:
            result = p.run() or "Done."
            _log(f"SYS: Confirmed — {p.title}. {result}")
        except Exception as e:
            result = f"It failed: {e}"
            _log(f"ERR: {p.title} failed — {e}")
        _call(p.report, str(result))

    threading.Thread(target=_worker, daemon=True,
                     name=f"confirm-{p.key}").start()


def pending_title() -> str:
    """'' when nothing is waiting. Lets an action avoid stacking two banners."""
    with _lock:
        if _pending is None:
            return ""
        if time.monotonic() - _pending.at > TIMEOUT_SECONDS:
            return ""
        return _pending.title


def withdraw(key: str) -> bool:
    """Take a waiting question of this `key` off the screen without running
    it (its asker stopped). True when there was one."""
    global _pending
    with _lock:
        if _pending is None or _pending.key != key:
            return False
        _pending = None
    if _hide_cb:
        try:
            _hide_cb()
        except Exception:
            pass
    return True


def pending_since() -> Optional[float]:
    """When (time.monotonic) the waiting question was put on screen, or None.
    An answer that is not a press - a gesture - must have begun after it."""
    with _lock:
        if _pending is None or time.monotonic() - _pending.at > TIMEOUT_SECONDS:
            return None
        return _pending.at


# ── Spoken answers ───────────────────────────────────────────────────────────
# Diacritics are kept on purpose: without them "đừng" (don't) reads as "đúng" (right).
_YES = set("ok okay oke okê okie yes yeah yep yup sure confirm confirmed approve send go do "
           "ừ ừa ừm ờ đồng đúng được gửi làm chạy duyệt chốt xác".split())
_FILLER = set("đi nha nhé nhá luôn rồi mochi ơi it please now ahead that đó đấy á giùm giúp tao "
              "mình em ý nhận vậy right".split())
_NO = set("no nope not don't dont cancel stop wait không khong ko đừng thôi khoan hủy huỷ dừng chưa".split())


def spoken_answer(text: str) -> Optional[bool]:
    """True for a plain yes, False for a no, None for anything else."""
    low = unicodedata.normalize("NFC", str(text or "")).lower().replace("\u2019", "'")
    words = re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?|\d+", low)
    if not words or len(words) > 8:
        return None
    if any(w in _NO for w in words):
        return False
    if "?" in low or not all(w in _YES or w in _FILLER for w in words):
        return None
    return True if any(w in _YES for w in words) else None


def note_spoken() -> None:
    """The assistant is speaking; called for each piece of its transcript."""
    with _lock:
        if _pending is not None:
            _pending.spoken = True


def voice_lapse() -> None:
    """The question was cut off or the talk moved on: only the button counts now."""
    with _lock:
        if _pending is not None:
            _pending.voice = "lapsed"


def voice_turn(heard: str, spoke: str) -> None:
    """End of one exchange: `heard` from the microphone, `spoke` by the assistant."""
    with _lock:
        p = _pending
        if p is None:
            return
        expired = time.monotonic() - p.at > TIMEOUT_SECONDS
        state = "lapsed" if expired else p.voice
        if state == "asking":
            if p.spoken:
                p.voice = "armed"
            return
        answer = spoken_answer(heard) if heard else None
        if answer is None:
            if heard or spoke:
                p.voice = "lapsed"
            return
    if answer is False:
        resolve(False)
        return
    if state == "lapsed":
        if _say_cb:
            _call(_say_cb, f"NOT done: '{p.title}' was not confirmed, because the user's yes did not come "
                           "right after the question. Say so, and call the tool again if they still want it.")
        return
    if p.report is None and _say_cb:
        p.report = lambda result: _call(
            _say_cb, f"The user confirmed '{p.title}'. Tell them the outcome in one short sentence, in "
                     f"their language, exactly as this says: {result}")
    resolve(True)
