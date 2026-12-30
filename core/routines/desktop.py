"""core/routines/desktop.py — routines as the desktop app runs them.

main.py builds a host from its own session (can the assistant speak, how long
has the user been quiet, how to put words in its mouth) and calls attach().
The first time, the built-in routines are created from what the app did before
Mark LVII, so nobody loses a morning briefing to an upgrade:

    opening      the startup briefing — on if the MORNING BRIEF switch was on
    check-in     the proactive check-in after 15 quiet minutes, at most every 20
    news-watch   the topic watch, every 30 minutes

They stay routines from then on: switch them off, move the briefing to 08:30,
change its news topic or the check-in's subjects, by voice or from the panel.
"""
from __future__ import annotations

import threading
from pathlib import Path

_BASE = Path(__file__).resolve().parent.parent.parent
_lock = threading.Lock()
_engine = None

# What the check-in may be about, in rotation. Data now rather than code: the
# three focuses the proactive engine always had, and the user can change them.
DEFAULT_FOCUSES = [
    "The user's active projects or goals, if any are stored: ask how something is going, "
    "or offer a relevant tip.",
    "The time of day and the user's wellbeing: a warm check-in, a reminder to take a break, "
    "or something timely.",
    "Something genuinely interesting or useful — a fact, a suggestion, or a question based on "
    "what you know about this person.",
]


def routines_path() -> Path:
    return _BASE / "memory" / "routines.json"


def seed_defaults(engine, brief_enabled: bool) -> None:
    """Create the built-in routines once, from the settings the app had."""
    if engine.seeded:
        return
    if engine.find_builtin("briefing") is None:
        engine.add(name="Opening briefing", kind="builtin", builtin="briefing",
                   trigger={"type": "startup"}, system=True, enabled=bool(brief_enabled),
                   options={"news": True, "news_topic": "top world news today", "extra": ""})
    if engine.find_builtin("checkin") is None:
        engine.add(name="Check-in", kind="builtin", builtin="checkin",
                   trigger={"type": "idle", "minutes": 15, "cooldown": 20}, system=True, quiet=True,
                   options={"focuses": list(DEFAULT_FOCUSES)})
    if engine.find_builtin("news_watch") is None:
        engine.add(name="News watch", kind="builtin", builtin="news_watch",
                   trigger={"type": "time", "rule": {"type": "interval", "minutes": 30,
                                                     "start": "00:00", "end": "23:59"}},
                   system=True, quiet=True)
    engine.mark_seeded()
    ensure_digest_routines(engine)


def ensure_digest_routines(engine) -> None:
    """Morning 'what matters today' briefing, mid-day check, evening summary, and morning GitHub sync."""
    if engine.find_builtin("digest") is None:
        engine.add(name="Morning digest", kind="builtin", builtin="digest",
                   trigger={"type": "time", "rule": {"type": "weekly", "time": "08:00",
                                                     "days": [1, 2, 3, 4, 5, 6, 7]}},
                   system=True, enabled=True)
    if engine.find_builtin("digest_midday") is None:
        engine.add(name="Mid-day digest", kind="builtin", builtin="digest_midday",
                   trigger={"type": "time", "rule": {"type": "weekly", "time": "13:00",
                                                     "days": [1, 2, 3, 4, 5]}},
                   system=True, enabled=False, quiet=True)
    if engine.find_builtin("evening_summary") is None:
        engine.add(name="Evening summary", kind="builtin", builtin="evening_summary",
                   trigger={"type": "time", "rule": {"type": "weekly", "time": "21:00",
                                                     "days": [1, 2, 3, 4, 5, 6, 7]}},
                   system=True, enabled=True, quiet=True)
    if engine.find_builtin("github_sync") is None:
        engine.add(name="Morning GitHub sync", kind="builtin", builtin="github_sync",
                   trigger={"type": "time", "rule": {"type": "weekly", "time": "08:05",
                                                     "days": [1, 2, 3, 4, 5, 6, 7]}},
                   system=True, enabled=True, quiet=True)
    if engine.find_builtin("weekly_review") is None:
        engine.add(name="Weekly review", kind="builtin", builtin="weekly_review",
                   trigger={"type": "time", "rule": {"type": "weekly", "time": "20:30",
                                                     "days": [7]}},
                   system=True, enabled=True, quiet=True)


def attach(host, log=print):
    """Start the routine engine for this app. Returns it."""
    global _engine
    with _lock:
        if _engine is None:
            from core.routines.engine import RoutineEngine
            eng = RoutineEngine(routines_path(), host, log=log, autostart=False)
            try:
                from memory.config_manager import get_brief_enabled
                brief = get_brief_enabled()
            except Exception:
                brief = True
            seed_defaults(eng, brief)
            ensure_digest_routines(eng)
            eng.start()
            _engine = eng
        else:
            _engine.host = host
        return _engine


def engine():
    return _engine


def set_builtin_enabled(name: str, enabled: bool) -> None:
    """The HUD's switch for a built-in routine (MORNING BRIEF) turned it on or off."""
    eng = _engine
    found = eng.find_builtin(name) if eng else None
    if found and bool(found["enabled"]) != bool(enabled):
        eng.update(found["id"], enabled=bool(enabled))


def mirror_brief_switch(enabled: bool) -> None:
    """The briefing was switched by voice: keep the HUD's MORNING BRIEF setting
    telling the same story, and the fallback path too if routines ever fail."""
    from memory.config_manager import save_brief_enabled
    save_brief_enabled(bool(enabled))


class CallbackHost:
    """A host made of plain callables — what main.py hands to attach()."""

    def __init__(self, ready, idle_seconds, say, prompt, builtin, log):
        self.ready, self.idle_seconds, self.say = ready, idle_seconds, say
        self.prompt, self.builtin, self.log = prompt, builtin, log

    def start_task(self, text, agent, minutes, deliver):
        from core.tasks import desktop as tasks
        tasks.ensure().start(text, agent=agent, minutes=minutes, deliver=deliver, origin="routine")
