"""Scheduled 'what matters today' briefing: voice, notification, next actions."""
from __future__ import annotations

import platform
import subprocess

from core import confirm, outcome
from core import briefing_digest as digest
from core.activity import record


def _notify(text: str) -> str:
    text = (text or "").strip()
    if not text:
        return "nothing to notify"
    # Prefer a text to the owner himself through iMessage Hub, draft + confirm
    # is too heavy for a briefing he already asked to receive; the Hub still
    # queues a draft. If that fails, fall back to a macOS notification.
    try:
        from actions.imessage import _rpc
        me = ""
        try:
            from memory.config_manager import load_api_keys, get_user_name
            cfg = load_api_keys()
            me = str(cfg.get("owner_imessage") or cfg.get("user_phone") or "").strip()
        except Exception:
            me = ""
        if me:
            draft = _rpc("draft_create", {"recipient_handle": me, "recipient_name": "me",
                                          "body": text[:900], "reason": "briefing to self"})
            return f"drafted briefing to self as draft {draft.get('id')}"
    except Exception:
        pass
    if platform.system() == "Darwin":
        script = 'on run argv\ndisplay notification (item 1 of argv) with title "Mochi"\nend run'
        subprocess.run(["osascript", "-e", script, text[:180]], capture_output=True, timeout=10)
        return "macos notification"
    return "no notification channel"


def _speak_payload(built: dict) -> str:
    if built.get("empty"):
        body = "Hôm nay không có gì đặc biệt. Mail với lịch đều yên."
    else:
        body = " ".join(built["lines"])
    offers = built.get("offers") or []
    if offers:
        body += " Nếu m muốn, t có thể: " + "; ".join(o["label"] for o in offers) + "."
    return body


def briefing(parameters: dict, player=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or "today").strip().lower()
    try:
        if action in ("today", "now", "morning", "midday"):
            built = digest.build(limit=int(p.get("limit") or 4), remember=True)
            text = _speak_payload(built)
            google_notes = [i for i in built.get("items") or [] if "Google is not connected" in str(i.get("detail"))]
            if google_notes:
                state = digest.load_state()
                if not state.get("google_hint_said"):
                    state["google_hint_said"] = True
                    digest.save_state(state)
                else:
                    built["items"] = [i for i in built["items"] if i not in google_notes]
                    built["lines"] = digest.speak_lines(built["items"])
                    text = _speak_payload(built)
            note = _notify(text)
            record("briefing", text[:200], notify=note)
            try:
                from core import secguard
                from memory.memory_manager import get_vault
                vault = get_vault(create_if_missing=False)
                if vault is not None and not secguard.is_turn_tainted():
                    vault.log_morning_briefing(built.get("lines") or [text])
            except Exception:
                pass
            if player:
                try:
                    player.show_content("Hôm nay", "\n".join(built.get("lines") or [text]))
                except Exception:
                    pass
            offers = "; ".join(o["label"] for o in built.get("offers") or [])
            return (outcome.untrusted("briefing", text)
                    + f"\nSpeak this in English unless the owner asked for Vietnamese this session. Only these items. "
                    f"Offers: {offers or 'none'}. Notification: {note}. "
                    "Do the offer only after the user says yes.")

        if action == "acted":
            digest.learn(str(p.get("item") or ""), True)
            return outcome.done("briefing", learned="acted")
        if action == "dismiss":
            digest.learn(str(p.get("item") or ""), False)
            return outcome.done("briefing", learned="dismissed")

        if action == "do":
            kind = str(p.get("offer") or "").strip().lower()
            item = str(p.get("item") or "")
            title = str(p.get("title") or p.get("text") or "Follow up")

            def run() -> str:
                digest.learn(item, True)
                if kind == "remind":
                    from datetime import datetime, timedelta
                    from actions.reminder import reminder
                    when = datetime.now() + timedelta(hours=2)
                    return reminder({"date": when.strftime("%Y-%m-%d"),
                                     "time": when.strftime("%H:%M"),
                                     "message": title}, player=player)
                if kind == "track":
                    from actions.notes import notes
                    return notes({"action": "add", "text": f"Track: {title}"}, player=player)
                if kind == "calendar":
                    return outcome.done("briefing", kept=title)
                if kind == "draft_reply":
                    from actions.secretary import secretary
                    return secretary({"action": "draft", "contact": p.get("contact") or "",
                                      "text": p.get("text") or ""}, player=player)
                return outcome.failed("briefing", f"unknown offer '{kind}'")

            return confirm.request(key="briefing_offer", title=f"Do this: {kind} {title}",
                                   detail=title, run=run, same=f"brief|{kind}|{item}|{title}")

        return outcome.failed("briefing", f"unknown action '{action}'")
    except Exception as e:
        return outcome.failed("briefing", f"{type(e).__name__}: {e}")


TOOL = {
    "name": "briefing",
    "description": (
        "What matters today. Reads mail, calendar, Google Tasks, iMessages and GitHub, "
        "then says only the 2-4 things that matter, each with its source. Skips promo and "
        "repeats. today/now/morning/midday = run it. Ends by offering next actions; "
        "do = carry one out after the user's yes (offer=remind|track|calendar|draft_reply). "
        "acted/dismiss = learn what he cared about. Speak English by default."
    ),
    "tier": "core",
    "behavior": "NON_BLOCKING",
    "scheduling": "WHEN_IDLE",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING",
                       "enum": ["today", "now", "morning", "midday", "do", "acted", "dismiss"]},
            "limit": {"type": "INTEGER"},
            "offer": {"type": "STRING"},
            "item": {"type": "STRING"},
            "title": {"type": "STRING"},
            "text": {"type": "STRING"},
            "contact": {"type": "STRING"},
        },
    },
    "handler": briefing,
}
