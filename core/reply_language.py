"""Mochi's spoken reply language.

Default is English, even when the owner speaks Vietnamese, so he can practise
listening. Vietnamese is used only after an explicit request, and the next
session starts in English again. Drafted iMessages follow vault text_language
rules, not this spoken-reply setting.
"""
from __future__ import annotations

import re
import threading

from memory.obsidian_vault import fold_vi

_lock = threading.Lock()
_session_language = ""  # empty → use the configured default


_TO_VI = (
    "noi tieng viet",
    "noi tieng viet di",
    "speak vietnamese",
    "switch to vietnamese",
    "talk vietnamese",
    "reply in vietnamese",
    "answer in vietnamese",
)
_TO_EN = (
    "noi tieng anh",
    "noi tieng anh di",
    "speak english",
    "switch to english",
    "talk english",
    "reply in english",
    "answer in english",
    "english again",
    "back to english",
)


def configured_default() -> str:
    try:
        from memory.config_manager import get_reply_language
        return get_reply_language()
    except Exception:
        return "en"


def reset_session() -> str:
    """Start a session in the configured default (English unless config says otherwise)."""
    global _session_language
    with _lock:
        _session_language = configured_default()
        return _session_language


def current() -> str:
    with _lock:
        return _session_language or configured_default()


def speech_language_code(lang: str | None = None) -> str:
    code = (lang or current()).strip().lower()
    return "vi-VN" if code == "vi" else "en-US"


def spoken_name(lang: str | None = None) -> str:
    return "Vietnamese" if (lang or current()) == "vi" else "English"


def detect_explicit_switch(utterance: str) -> str | None:
    """Return 'vi' or 'en' only when the owner explicitly asks to switch."""
    folded = fold_vi(utterance or "")
    folded = re.sub(r"[^\w\s]", " ", folded)
    folded = " ".join(folded.split())
    if not folded:
        return None
    for phrase in _TO_VI:
        if phrase in folded:
            return "vi"
    for phrase in _TO_EN:
        if phrase in folded:
            return "en"
    return None


def note_utterance(utterance: str) -> str | None:
    """Apply an explicit switch. Returns the new language when it changed."""
    wanted = detect_explicit_switch(utterance)
    if not wanted:
        return None
    global _session_language
    with _lock:
        current_lang = _session_language or configured_default()
        if current_lang == wanted:
            return None
        _session_language = wanted
        return wanted


def language_prompt_block() -> str:
    lang = current()
    if lang == "vi":
        speak = (
            "This session the owner explicitly asked you to speak Vietnamese. "
            "Reply in warm, casual Vietnamese until he asks for English again."
        )
    else:
        speak = (
            "Speak English by default, always, even when he talks to you in Vietnamese. "
            "He wants English listening practice. Keep the warm, casual persona, in English. "
            "Understand Vietnamese input, Vietnamese contact names, and Vietnamese voice "
            "commands such as nhớ là, ghi lại, and hủy. Switch to Vietnamese only when he "
            "explicitly asks (for example 'nói tiếng Việt đi' or 'speak Vietnamese'). "
            "Return to English when he asks, and start every new session in English."
        )
    return (
        "[LANGUAGE]\n"
        f"{speak}\n"
        "Outgoing texts you draft or send default to English. Per-recipient overrides "
        "come from Người/ notes: text_language: en means always English (translate his "
        "Vietnamese dictation faithfully and keep names); text_language: match means send "
        "in the language he spoke. A group chat is English if any member is en. "
        "When you translate, the confirmation or cancel window must show the translated "
        "text that will actually be sent. Recipient-certainty and owner-command send "
        "rules stay exactly as they are.\n"
        "Do not mix two languages in one spoken reply."
    )
