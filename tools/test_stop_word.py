"""Stopping a reply by voice. Run: .venv/bin/python tools/test_stop_word.py"""
import asyncio
import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core.stop_word import is_stop
from main import JarvisLive

for t in ("Mochi stop", "mochi, stop.", "Moshi stop", "Mo chi please stop"):
    assert is_stop(t), t
for t in ("the bus stop", "stop", "Mochi will stop by", "Mochi", ""):
    assert not is_stop(t), t

for speaking, turn_done, discard in ((True, False, True), (True, True, False), (False, False, True)):
    live = MagicMock(_is_speaking=speaking, audio_in_queue=asyncio.Queue(), _turn_done_event=asyncio.Event())
    live.audio_in_queue.put_nowait(b"x")
    if turn_done:
        live._turn_done_event.set()
    JarvisLive.interrupt(live)
    assert live.audio_in_queue.empty()
    assert live._interrupted is discard, "a finished reply must not swallow the next one"

print("all passed")
