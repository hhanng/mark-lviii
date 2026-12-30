"""Import the owner's social/message exports into a local style profile."""
from __future__ import annotations

from core import outcome
from core import style_profile as sp
from core.activity import record


def style_profile(parameters: dict, player=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or "show").strip().lower()
    try:
        if action == "import":
            path = str(p.get("path") or "").strip()
            if not path:
                return outcome.ask("style_profile", "where is the export file or folder?")
            profile = sp.ingest(path, source=str(p.get("source") or ""))
            record("style_profile", f"imported {profile.get('samples')} samples from {path}")
            return outcome.done("style_profile", samples=profile.get("samples"),
                                tone=profile.get("tone"), stored="memory/style_profile.json",
                                note="kept locally; nothing was uploaded")
        if action in ("show", "guide"):
            return sp.guide()
        if action == "rebuild_hub":
            from actions.imessage import _rpc
            res = _rpc("voice_build_profile", {})
            record("style_profile", "asked iMessage Hub to rebuild Voice Twin")
            return outcome.untrusted("imessage-style", str(res)[:3000])
        return outcome.failed("style_profile", f"unknown action '{action}'")
    except Exception as e:
        return outcome.failed("style_profile", f"{type(e).__name__}: {e}")


TOOL = {
    "name": "style_profile",
    "description": (
        "The owner's writing style. import = ingest a local X/Twitter, Facebook, Instagram, "
        "Messenger or text export (path). show/guide = tone, slang, emoji, examples used when "
        "drafting messages in his voice. rebuild_hub = refresh iMessage Hub's Voice Twin. "
        "Data stays on this computer."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["import", "show", "guide", "rebuild_hub"]},
            "path": {"type": "STRING"},
            "source": {"type": "STRING"},
        },
        "required": ["action"],
    },
    "handler": style_profile,
}
