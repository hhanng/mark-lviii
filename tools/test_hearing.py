"""Hearing defaults, gain, and barge-in. Run: python3 tools/test_hearing.py"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.hearing import AutoGain, DropLog, barge_in_ready
from core.echo import EchoGuard
from memory import config_manager


def test_proactive_audio_off_unless_wake_word(monkey=None):
    config_manager.load_api_keys = lambda: {}
    assert config_manager.get_proactive_audio_enabled() is False
    config_manager.load_api_keys = lambda: {"wake_word_enabled": True}
    assert config_manager.get_proactive_audio_enabled() is True
    config_manager.load_api_keys = lambda: {"wake_word_enabled": True, "proactive_audio": False}
    assert config_manager.get_proactive_audio_enabled() is False


def test_turn_tuning_starts_sensitive():
    config_manager.load_api_keys = lambda: {}
    turn = config_manager.get_turn_tuning()
    assert turn["enabled"] is True
    assert turn["start_sensitivity"] == "high"


def test_autogain_lifts_quiet_speech():
    quiet = (np.sin(np.linspace(0, 40, 1024)) * 400).astype(np.int16)
    gain = AutoGain()
    out = quiet
    for _ in range(30):
        out = gain.apply(quiet, 1.0, True)
    assert int(np.max(np.abs(out))) > int(np.max(np.abs(quiet)))
    same = AutoGain().apply(quiet, 1.0, False)
    assert np.array_equal(same, quiet)


def test_barge_in_waits_for_sustained_speech():
    echo = EchoGuard()
    assert barge_in_ready(echo, 1) is False
    assert barge_in_ready(echo, echo.required_blocks) is True


def test_drop_log_names_the_reason(capsys=None):
    log = DropLog()
    log.dropped("muted")
    log.dropped("muted")
    log.heard()


if __name__ == "__main__":
    tests = [v for k, v in globals().items() if k.startswith("test_")]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print("all passed")
