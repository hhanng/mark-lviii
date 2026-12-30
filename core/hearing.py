"""Microphone gain, barge-in, and drop logging for the built-in laptop mic.

Quiet speech, including casual Vietnamese on a MacBook Air mic, often sits
below the level a default detector treats as a turn. Gain lifts that speech
without changing the recogniser. While Mochi is talking, EchoGuard decides
whether a block is the owner or the speakers, and only a sustained voice
interrupts.
"""
from __future__ import annotations

import time

import numpy as np

_TARGET_RMS = 1800.0
_NOISE_RMS = 80.0
_MAX_AUTO = 4.0


class AutoGain:
    def __init__(self) -> None:
        self.gain = 1.0

    def apply(self, pcm, fixed_gain: float = 1.0, autogain: bool = True):
        x = np.asarray(pcm, dtype=np.float32)
        if x.size == 0:
            return np.asarray(pcm)
        gain = float(fixed_gain) if fixed_gain else 1.0
        if autogain:
            rms = float(np.sqrt(np.mean(x * x)))
            if rms >= _NOISE_RMS:
                want = min(_MAX_AUTO, max(1.0, _TARGET_RMS / rms))
                self.gain += (want - self.gain) * 0.08
            gain *= self.gain
        gain = max(0.25, min(8.0, gain))
        if abs(gain - 1.0) < 0.01:
            return np.asarray(pcm)
        y = np.clip(x * gain, -32768, 32767).astype(np.int16)
        return y


class DropLog:
    """Print one line when audio starts being dropped, and why. Not every block."""

    def __init__(self) -> None:
        self._reason = ""
        self._at = 0.0

    def dropped(self, reason: str) -> None:
        now = time.monotonic()
        if reason == self._reason and now - self._at < 2.0:
            return
        self._reason = reason
        self._at = now
        print(f"[Mic] dropped audio: {reason}")

    def heard(self) -> None:
        if self._reason:
            print(f"[Mic] listening again after {self._reason}")
            self._reason = ""


def barge_in_ready(echo, consecutive: int) -> bool:
    """True once the guard has seen enough user-speech blocks to interrupt."""
    need = getattr(echo, "required_blocks", 5) or 5
    return consecutive >= need
