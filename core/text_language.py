"""Outgoing iMessage language: English by default, vault overrides per recipient."""
from __future__ import annotations

import re

from memory.obsidian_vault import fold_vi

_VI_DIACRITIC_RE = re.compile(
    r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]",
    re.IGNORECASE,
)
_VI_WORDS = {
    "khong", "toi", "tre", "nhe", "chu", "di", "em", "anh", "chi", "minh",
    "voi", "roi", "nhe", "duoc", "khong", "giup", "nhe", "lam", "an", "com",
    "chua", "nhe", "nhe", "vay", "nhe",
}


def looks_vietnamese(text: str) -> bool:
    raw = str(text or "")
    if _VI_DIACRITIC_RE.search(raw):
        return True
    words = set(fold_vi(raw).split())
    return len(words & _VI_WORDS) >= 1 and not re.search(r"\b(the|and|you|please|thanks)\b", raw, re.I)


def translate_to_english(text: str) -> str:
    """Faithful English translation that keeps personal names. Empty on failure."""
    source = str(text or "").strip()
    if not source:
        return ""
    try:
        from core import gemini
        out = gemini.text(
            "Translate this iMessage into natural English. Keep every personal name "
            "exactly as written. Do not add a greeting, emoji, or commentary. "
            "Output ONLY the translated message:\n\n" + source,
            tier=gemini.FAST,
            timeout_ms=15_000,
            default="",
        )
        return str(out or "").strip()
    except Exception:
        return ""


def resolve_policy(contact: str, resolved_name: str = "") -> dict:
    info = {"policy": "en", "source": "", "kind": "default", "chat_guid": "", "rule": "default"}
    try:
        from memory.memory_manager import get_vault
        vault = get_vault(create_if_missing=False)
        if vault is not None:
            info = vault.text_language_for(contact, resolved_name=resolved_name)
    except Exception:
        pass
    rule = info.get("rule") or ("note" if info.get("source") else "default")
    policy = info.get("policy") or "en"
    kind = info.get("kind") or "default"
    print(f"[TextLanguage] rule={rule} policy={policy} kind={kind}")
    info["rule"] = rule
    return info


def prepare_outgoing_text(contact: str, text: str, resolved_name: str = "") -> dict:
    """Return the body that will actually be sent, plus translation metadata.

    policy en: Vietnamese dictation is translated to English.
    policy match: send the owner's words as spoken.
    Default when no vault key is present: en.
    """
    original = str(text or "")
    info = resolve_policy(contact, resolved_name=resolved_name)
    policy = info.get("policy") or "en"
    result = {
        "original": original,
        "body": original,
        "policy": policy,
        "translated": False,
        "source": info.get("source") or "",
        "kind": info.get("kind") or "default",
        "error": "",
    }
    if not original or policy == "match":
        return result
    if policy == "en" and looks_vietnamese(original):
        translated = translate_to_english(original)
        if not translated:
            result["error"] = "could not translate the message into English"
            return result
        result["body"] = translated
        result["translated"] = translated != original
    return result
