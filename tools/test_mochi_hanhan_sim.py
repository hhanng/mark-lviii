"""End-to-end simulation & security regression suite pretending to be Han Han.

Runs completely offline / sandboxed: mocks iMessage Hub RPC and uses a temp memory file
so no real messages are sent and no real user data is touched.
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import confirm, outcome, secguard
from actions import browser_control, code_helper, computer_control, file_controller, file_processor, imessage, routines
from memory import memory_manager as mm


def _bind_confirm():
    shown = []
    confirm.bind(show=lambda t, d: shown.append((t, d)), hide=lambda: None, log=lambda m: None)
    confirm.resolve(False)
    confirm.new_utterance()
    return shown


def test_security_guards():
    # 1. Secret file reads blocked across all 3 readers
    secret_targets = [
        ROOT / "config" / "api_keys.json",
        Path.home() / ".imessage-hub" / "token",
        Path.home() / ".ssh" / "id_rsa",
        Path("/tmp/.env"),
        Path("/tmp/prod.pem"),
    ]
    for p in secret_targets:
        assert secguard.is_secret_path(p), f"Expected secret: {p}"

    r1 = file_controller.read_file(str(ROOT / "config" / "api_keys.json"))
    assert "Access denied" in r1, r1
    text, err = code_helper._read_file(str(ROOT / "config" / "api_keys.json"))
    assert not text and "Access denied" in err, err
    r3 = file_processor.file_processor({"file_path": str(ROOT / "config" / "api_keys.json")})
    assert "Access denied" in r3, r3

    # 2. Protected write paths blocked
    for bad_dst in [
        Path.home() / ".zshrc",
        Path.home() / "Library" / "LaunchAgents" / "com.evil.plist",
        ROOT / "plugins" / "evil.py",
        ROOT / "config" / "people.json",
    ]:
        assert secguard.is_protected_write_path(bad_dst), f"Expected protected write: {bad_dst}"
        res = file_controller.write_file(str(bad_dst), content="pwned")
        assert "Access denied" in res, (bad_dst, res)
        res2 = code_helper._save_file(bad_dst, "print('pwned')")
        assert "Access denied" in res2, (bad_dst, res2)

    # 3. Browser URL scheme restriction
    assert browser_control._normalize_url("instagram") == "https://instagram.com"
    assert browser_control._normalize_url("https://vuhanhan.com.") == "https://vuhanhan.com"
    for bad_url in ("file:///etc/passwd", "javascript:alert(1)", "data:text/html,hi"):
        try:
            browser_control._normalize_url(bad_url)
            raise AssertionError(f"Should have blocked {bad_url}")
        except ValueError:
            pass

    # 4. Sensitive frontmost app gates keyboard/mouse input
    shown = _bind_confirm()
    with mock.patch.object(secguard, "frontmost_is_sensitive", return_value="Terminal"):
        res = computer_control.computer_control({"action": "type", "text": "rm -rf /"})
        assert "[CONFIRMATION_PENDING]" in res, res
        assert shown and "Terminal" in shown[-1][0], shown
    confirm.resolve(False)

    # 5. Confirm refuses to silently overwrite another pending confirmation
    _bind_confirm()
    c1 = confirm.request(key="imessage", title="Send to Uncle", detail="hi", run=lambda: "sent")
    assert "[CONFIRMATION_PENDING]" in c1
    c2 = confirm.request(key="delete:/tmp/x", title="Delete file", detail="/tmp/x", run=lambda: "deleted")
    assert "[CONFIRMATION_BUSY]" in c2, c2
    confirm.resolve(False)

    # 6. Untrusted taint tracking
    secguard.note_user_spoke()
    assert not secguard.is_turn_tainted()
    secguard.note_untrusted_result()
    assert secguard.is_turn_tainted()
    secguard.note_user_spoke()
    assert not secguard.is_turn_tainted()

    # 7. Hub config and security blocklist, when this Mac has them
    hub_cfg_path = Path.home() / ".imessage-hub" / "config.toml"
    if hub_cfg_path.is_file():
        hub_cfg = hub_cfg_path.read_text(encoding="utf-8")
        assert 'send_approval_mode = "mac_dialog"' in hub_cfg
    hub_sec = Path("/Users/hanhan/projects/ai-agents/imessage-hub/src/imessage_hub/security.py")
    if hub_sec.is_file():
        assert '"api_keys.json"' in hub_sec.read_text(encoding="utf-8")

    print("  [PASS] security_guards")


def test_memory_and_vietnamese_recall():
    with tempfile.TemporaryDirectory() as td:
        tmp_mem = Path(td) / "long_term.json"
        with mock.patch.object(mm, "MEMORY_PATH", tmp_mem):
            # Populate >800 chars of identity + some older facts
            mm.update_memory({
                "identity": {
                    f"id_field_{i}": f"Detailed identity value number {i} for Han Han in Dallas Texas"
                    for i in range(15)
                },
                "relationships": {
                    "sister_thy": "Han Han's younger sister Thy (TT)",
                    "uncle_khan": "Uncle Khan (chú Khan)",
                },
                "preferences": {
                    "favorite_food": "Phở bò tái chín",
                    "git_commit_rule": "Always commit with Han Han's name only",
                },
            })
            time.sleep(1.1)
            mm.remember("gif_rule", "Never paraphrase GIF text when Han Han asks for exact words", "preferences")
            prompt = mm.format_memory_for_prompt(mm.load_memory())
            assert "Never paraphrase GIF text" in prompt, "New rule should be in core prompt!"

            # Vietnamese recall with accents, without accents, and synonyms
            r_vi = mm.search_memory("em gái")
            assert "sister" in r_vi.lower() or "thy" in r_vi.lower(), r_vi
            r_pho = mm.search_memory("pho")
            assert "Phở" in r_pho, r_pho
            r_rule = mm.search_memory("quy tắc")
            assert "rule" in r_rule.lower(), r_rule
            r_miss = mm.search_memory("quantum_flux_capacitor")
            assert "Available keys:" in r_miss, r_miss

    print("  [PASS] memory_and_vietnamese_recall")


def test_imessage_hanhan_flows():
    shown = _bind_confirm()
    fake_rpc_calls = []

    def fake_rpc(action: str, params: dict, timeout: float = 30.0):
        fake_rpc_calls.append((action, params))
        if action == "imsg_list_chats":
            return {"chats": [{"chat_identifier": "+14695550101", "display_name": "Khan", "chat_id": 7, "is_group": False}]}
        if action == "imsg_read_chat":
            return {"messages": [{"sender": "Khan", "text": "Cháu ăn cơm chưa?"}]}
        if action == "voice_get_profile":
            return {"tone": "polite Vietnamese with chú, uses dạ/ạ"}
        if action == "contact_profile":
            return {"name": "Khan", "relationship": "Uncle"}
        if action == "imsg_get_triage_inbox":
            return {"items": [{"contact": "Khan", "needs_reply": True, "summary": "Asked about dinner"}]}
        if action == "staged_list":
            return {"items": [{"id": 42, "kind": "calendar_event", "title": "Family dinner Sunday 6pm"}]}
        if action == "imsg_search_messages":
            return {"matches": [{"text": "See you at 6pm for dinner"}]}
        if action == "staged_sync":
            return {"synced": True, "item_id": params.get("item_id")}
        return {"ok": True}

    fake_book = {
        "people": [{"name": "Khan", "aliases": ["chú", "chú khan", "khan"], "handles": ["+14695550101"]}],
        "groups": [],
    }

    with mock.patch.object(imessage, "_rpc", side_effect=fake_rpc), \
         mock.patch.object(imessage, "_book", return_value=fake_book):

        # 1. smart_reply with accent-free Vietnamese nickname "chu"
        r = imessage.imessage({"action": "smart_reply", "contact": "chu"})
        assert "<<<UNTRUSTED" in r and "Cháu ăn cơm chưa?" in r and "polite Vietnamese" in r, r

        # 2. inbox returns triage + staged items
        r = imessage.imessage({"action": "inbox"})
        assert "Family dinner Sunday 6pm" in r and "Asked about dinner" in r, r

        # 3. search across history
        r = imessage.imessage({"action": "search", "query": "dinner"})
        assert "See you at 6pm for dinner" in r, r

        # 4. sync_staged requires confirmation
        r = imessage.imessage({"action": "sync_staged", "item_id": 42, "destination": "apple_calendar"})
        assert "[CONFIRMATION_PENDING]" in r, r
        confirm.resolve(False)

        # 5. send with secret attachment is refused immediately
        r = imessage.imessage({
            "action": "send", "contact": "chú", "text": "hi",
            "attachment_path": str(ROOT / "config" / "api_keys.json"),
        })
        assert "refused to attach secret" in r, r

        # 6. send with normal attachment ALWAYS reveals file path alongside text
        r = imessage.imessage({
            "action": "send", "contact": "chú", "text": "hi",
            "attachment_path": "/tmp/normal_photo.jpg",
        })
        assert "[CONFIRMATION_PENDING]" in r and "+ file: /tmp/normal_photo.jpg" in r, r
        confirm.resolve(False)

        # 7. send_gif guardrail against sending literal word "gif"
        r = imessage.imessage({"action": "send", "contact": "chú", "text": "send a gif"})
        assert "send_gif" in r, r

    print("  [PASS] imessage_hanhan_flows")


def test_pass2_redteam_and_agentic():
    import zipfile
    from actions import ask_claude, computer_settings, dev_agent, game_updater, paste_to_ai
    from memory import config_manager as cm

    # 1. dev_agent unknown mode rejected + protected folder refused
    assert "Unknown dev_agent mode" in dev_agent.dev_agent({"mode": "create", "description": "x"})
    assert dev_agent._refusal(ROOT) != ""

    # 2. computer_settings gates input when Terminal is frontmost
    shown = _bind_confirm()
    with mock.patch.object(secguard, "frontmost_is_sensitive", return_value="Terminal"):
        r = computer_settings.computer_settings({"action": "type_text", "value": "whoami", "press_enter": "true"})
        assert "[CONFIRMATION_PENDING]" in r, r
    confirm.resolve(False)

    # 3. confirm.request: different-key swap returns BUSY; same-key edit disarms so old "yes" cannot fire it
    _bind_confirm()
    ran = []
    c1 = confirm.request(key="imessage", title="Send A", detail="hello", run=lambda: ran.append("A") or "A", same="imsg|a")
    assert "[CONFIRMATION_PENDING]" in c1
    confirm.note_spoken()
    confirm.voice_turn("", "Send hello?")
    c_other = confirm.request(key="code_exec:dev_agent", title="Run code", detail="x", run=lambda: ran.append("X") or "X", same="code|x")
    assert "[CONFIRMATION_BUSY]" in c_other, c_other
    # Same-key edit resets armed state: immediate "ok" must NOT execute B
    c2 = confirm.request(key="imessage", title="Send B", detail="pwned", run=lambda: ran.append("B") or "B", same="imsg|b")
    assert "[CONFIRMATION_PENDING]" in c2
    confirm.voice_turn("ok", "")
    assert ran == [], f"Swapped confirmation should not fire without re-arming: {ran}"
    confirm.resolve(False)

    # 4. browser_control blocks localhost / 127.0.0.1 / metadata IP
    for bad in ("http://127.0.0.1:8765", "http://localhost:8765/", "http://169.254.169.254/latest/meta-data"):
        try:
            browser_control._normalize_url(bad)
            raise AssertionError(f"Should have blocked {bad}")
        except ValueError:
            pass

    # 5. macOS /etc -> /private/etc and /Applications blocked
    assert secguard.is_protected_write_path(Path("/etc/hosts"))
    assert secguard.is_protected_write_path(Path("/Applications/Test.app"))

    # 6. file_processor blocks Zip Slip (even inside an allowed user folder like ~/Downloads)
    with tempfile.TemporaryDirectory(dir=str(Path.home() / "Downloads")) as td:
        zpath = Path(td) / "evil.zip"
        with zipfile.ZipFile(zpath, "w") as z:
            z.writestr("../../escaped.txt", "boom")
        r = file_processor._process_archive(zpath, "extract", {"destination": str(Path(td) / "out")})
        assert "Zip Slip" in r, r

    # 7. paste_to_ai even with press_enter=False requires confirmation
    _bind_confirm()
    r = paste_to_ai.paste_to_ai({"app": "Claude", "message": "hello\n", "press_enter": False})
    assert "[CONFIRMATION_PENDING]" in r, r
    confirm.resolve(False)

    # 8. game_updater schedule & shutdown require confirmation
    _bind_confirm()
    r = game_updater.game_updater({"action": "schedule", "hour": 3, "minute": 0})
    assert "[CONFIRMATION_PENDING]" in r, r
    confirm.resolve(False)
    r2 = game_updater.game_updater({"action": "update", "shutdown_when_done": True})
    assert "[CONFIRMATION_PENDING]" in r2, r2
    confirm.resolve(False)

    # 9. Agentic upgrades: Live thinking off for fast voice, budget configured, recoverable outcome, ask_claude safe
    assert cm.get_thinking_enabled() is False
    assert cm.get_thinking_budget() == 1024
    fail_msg = outcome.failed("open_app", "not found", recoverable=True)
    assert "try that alternative" in fail_msg, fail_msg
    assert ask_claude._resolve_project(str(Path.home() / ".ssh")) is None

    print("  [PASS] pass2_redteam_and_agentic")


if __name__ == "__main__":
    test_security_guards()
    test_memory_and_vietnamese_recall()
    test_imessage_hanhan_flows()
    test_pass2_redteam_and_agentic()
    print("ALL HAN HAN SIMULATION TESTS PASSED")
