"""When the microphone may close for a video, and how mute is reported.

Mute is never written to disk. A launch always starts with the microphone
open. Video auto-mute holds only while a video is actually making sound.
"""
from __future__ import annotations


def video_holds_mic(*, video_on: bool, kind: str, sound_muted: bool,
                    playing: bool) -> bool:
    """True while the HUD video is playing with its sound on."""
    return bool(video_on and kind == "video" and not sound_muted and playing)


def auto_mute_action(*, holds_mic: bool, mic_muted: bool,
                     auto_muted: bool) -> str:
    """'mute', 'unmute', or '' if the microphone should stay as it is.

    A microphone the user muted stays muted when the video goes quiet.
    Auto-mute always restores when the video no longer holds the mic.
    """
    if holds_mic and not mic_muted:
        return "mute"
    if not holds_mic and auto_muted:
        return "unmute"
    return ""


def mute_log_line(muted: bool, source: str) -> str:
    state = "muted" if muted else "unmuted"
    return f"[Mic] {state} source={source or 'unknown'}"
