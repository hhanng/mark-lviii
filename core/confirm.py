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
      2. This module hands the UI a banner that shows what is asked and returns
         IMMEDIATELY with a sentence for the model to say out loud.
      3. The user says yes. There is no button (the owner's choice, 2026-12-29).
         main.py passes what the MICROPHONE heard to `voice_early()` and
         `voice_turn()`; the model has no way to call them. The yes counts only as
         the whole reply to the question, after the assistant asked it.
      4. `resolve()` then runs the stored callable on its own thread.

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
    injected:  bool = False   # the app made the assistant speak about something else
    same:      str = ""   # what was asked for, however the caller words the detail


_pending: Optional[_Pending] = None
_lock = threading.Lock()

# (same, time) of the last accepted step. On hearing the yes the model often
# calls the tool once more; without this that call would ask, and send, again.
_accepted: Optional[tuple[str, float]] = None
_ACCEPTED_SECONDS = 20.0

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
            on_behalf: bool = False,
            same: str = "") -> str:
    """Park an irreversible action behind the on-screen gate.

    `report(result)` receives what `run` returned once it ran; `on_cancel()`
    is called when it is cancelled, expires or cannot be asked. `always` and
    `on_behalf` are accepted for plugins written for Torvis: here every such
    step is simply asked, as a plain confirmation. `same` identifies the request
    for already().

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

    if not same:
        same = "|".join((key, title, detail))
    if report is None and on_cancel is None:    # those callers wait for an answer
        repeat = already(same)
        if repeat:
            return repeat

    with _lock:
        if _pending is not None and time.monotonic() - _pending.at <= TIMEOUT_SECONDS:
            if _pending.key != key:
                return (
                    f"[CONFIRMATION_BUSY] Another confirmation is already waiting: "
                    f"'{_pending.title}'. Do NOT replace it; wait for the user to answer "
                    f"or cancel the current one first."
                )
        # Same key with new content (e.g. user editing a message) starts fresh and
        # unarmed (spoken=False), so a yes meant for the old content can never fire it.
        _pending = _Pending(key=key, title=title, detail=detail,
                            run=run, at=time.monotonic(),
                            report=report, on_cancel=on_cancel, same=same)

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
        f"Now ask for a yes in ONE short sentence in English unless the user asked for Vietnamese: who or what "
        f"this affects and the content (word for word for a message, a short summary for a "
        f"long task). Then stop talking: the microphone is closed while you speak. "
        f"The app hears the yes itself and does it: do NOT call this tool again on a yes, and do not claim it is done until you are told the result. If "
        f"they want a change, call the tool again with the new content."
    )


def already(same: str) -> Optional[str]:
    """The reply for a repeated call of a step that was just asked or accepted,
    else None. Call it before slow work, such as making a GIF again."""
    with _lock:
        now = time.monotonic()
        if _accepted and _accepted[0] == same and now - _accepted[1] <= _ACCEPTED_SECONDS:
            return ("[CONFIRMED] The user already said yes and the app is doing it now. Do NOT ask again, "
                    "do NOT call this tool again, and do not say it is pending. You will be told the result.")
        p = _pending
        if p and p.same == same and p.voice == "armed" and now - p.at <= TIMEOUT_SECONDS:
            return ("[CONFIRMATION_PENDING] Already asked; the app is handling the user's answer. "
                    "Do not ask again.")
    return None


def resolve(accepted: bool) -> None:
    """Run or drop the waiting step: a spoken answer, or the banner timing out.

    Runs the stored callable on a worker thread, so neither the Qt thread nor the
    event loop is held up by it."""
    global _pending, _accepted

    with _lock:
        p, _pending = _pending, None
        if p and p.same and accepted and time.monotonic() - p.at <= TIMEOUT_SECONDS:
            _accepted = (p.same, time.monotonic())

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
_YES = set("ok okay oke okê okie yes yeah yea yep yup sure confirm confirmed approve send sent go do "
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


def note_injected() -> None:
    """The app itself gave the assistant something to say (news, a finished job)."""
    with _lock:
        if _pending is not None:
            _pending.injected = True


def voice_lapse() -> None:
    """The question was cut off or the talk moved on: it has to be asked again."""
    with _lock:
        if _pending is not None:
            _pending.voice = "lapsed"


def new_utterance() -> None:
    """The user started saying something new: the same request may be meant again."""
    global _accepted
    with _lock:
        _accepted = None


def voice_early(heard: str) -> None:
    """A plain yes or no counts once the user stops talking, instead of after the
    assistant has finished its whole reply to it. Anything else waits for voice_turn()."""
    with _lock:
        ready = (_pending is not None and _pending.voice == "armed"
                 and time.monotonic() - _pending.at <= TIMEOUT_SECONDS)
    if ready and spoken_answer(heard) is not None:
        voice_turn(heard, "")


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
            # More of the same reply, or one stray word from the room, does not
            # move the talk on. A real sentence or another announcement does.
            if len(heard.split()) > 1 or (spoke and not heard and p.injected):
                p.voice = "lapsed"
                print("[Confirm] the talk moved on; the question must be asked again")
            return
    print(f"[Confirm] heard {'yes' if answer else 'no'} ({state})")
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
