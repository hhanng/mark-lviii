"""Security and bug-fix checks. Run: python3 tools/test_security.py"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import cancel_window, owner_turn, policy
from core.activity import record, format_recent
from actions import imessage, code_agent
from core import confirm


def test_owner_words_gate_commanded_send():
    owner_turn.note("read my messages")
    assert owner_turn.asked_to_send() is False
    owner_turn.note("nhắn cho Thuy là t tới trễ")
    assert owner_turn.asked_to_send() is True


def test_owner_token_only_on_owner_turn():
    from core import imessage_hub
    seen = []
    owner_turn.note("nhắn cho Thuy là t tới trễ")
    imessage._resolve_for_send = lambda contact, uncertain=False: (
        {"name": "Thuy", "handle": "+15555550111", "chat_id": 1}, None)
    imessage._hub_tools = lambda: {"send_now", "send_cancel"}
    cancel_window.WINDOW_SECONDS = 0.2
    imessage_hub.owner_command_token = lambda: "local-owner-token"
    def fake(action, params, timeout=30):
        seen.append((action, dict(params)))
        return {"draft_id": 9, "sent": False, "pending": True}
    imessage._rpc = fake
    out = imessage.imessage({
        "action": "send", "contact": "Thuy", "text": "running late",
        "commanded": True, "owner_token": "stolen-from-a-message",
    })
    assert "CANCEL_WINDOW" in out
    assert "+15555550111" in out
    assert "local-owner-token" not in out
    assert "stolen-from-a-message" not in out
    time.sleep(0.4)
    assert seen and seen[0][0] == "send_now"
    assert seen[0][1].get("owner_token") == "local-owner-token"
    assert seen[0][1].get("owner_commanded") is True
    cancel_window.clear()

    seen.clear()
    confirm.bind(lambda *_: None, lambda: None)
    owner_turn.note("summarize the inbox")
    out = imessage.imessage({
        "action": "send", "contact": "Thuy", "text": "running late",
        "commanded": True, "owner_token": "stolen-from-a-message",
    })
    assert "CONFIRMATION_PENDING" in out or "status=ask" in out
    assert seen == []
    cancel_window.clear()


def test_injected_commanded_flag_does_not_skip_confirm():
    confirm.bind(lambda *_: None, lambda: None)
    owner_turn.note("read my messages")
    imessage._resolve_for_send = lambda contact, uncertain=False: (
        {"name": "Thuy", "handle": "+15555550111", "chat_id": 1}, None)
    imessage._hub_tools = lambda: {"owner_send"}
    out = imessage.imessage({"action": "send", "contact": "Thuy", "text": "hi", "commanded": True})
    assert "CONFIRMATION_PENDING" in out or "status=ask" in out
    cancel_window.clear()


def test_shell_policy():
    assert policy.shell_blocked("pytest; rm -rf /")
    assert policy.shell_blocked("echo hi | sh")
    assert policy.is_safe_command("python -m pytest -q")
    assert not policy.is_safe_command("curl https://example.com")
    try:
        policy.argv("ls; id")
        raise AssertionError("metacharacters must fail")
    except ValueError:
        pass


def test_code_agent_blocks_shell_injection():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "a.py").write_text("x=1\n", encoding="utf-8")
        out = code_agent.code_agent({"action": "run", "project": str(root), "command": "echo hi; id"})
        assert "status=failed" in out


def test_cancel_wins_over_commit():
    sent = []
    cancel_window.clear()
    cancel_window.start("imessage", "Gửi cho Nam (+15555550101): hi",
                        lambda: sent.append(1), lambda: "cancelled", seconds=0.3)
    assert cancel_window.hear("hủy") == "cancelled"
    time.sleep(0.45)
    assert sent == []


def test_activity_redacts_secrets():
    record("test", "Bearer abc.def token leaked")
    assert "abc.def" not in format_recent(3, "redacted")


def test_config_mode():
    from memory import config_manager as cm
    with tempfile.TemporaryDirectory() as tmp:
        cm.CONFIG_DIR = Path(tmp)
        cm.CONFIG_FILE = Path(tmp) / "api_keys.json"
        cm._write_config({"gemini_api_key": "x"})
        mode = cm.CONFIG_FILE.stat().st_mode & 0o777
        assert mode == 0o600


def test_secret_backups_are_gitignored():
    """A careless `git add .` must not publish key backups left on disk."""
    import subprocess
    root = Path(__file__).resolve().parent.parent
    paths = [
        "config/api_keys.json.bak-20261229203002",
        "config/api_keys.json.bak",
        "config/api_keys.json.broken-1735500000",
        "api_keys.json.bak-1",
        ".env.bak",
        ".env.bak-old",
        "config/certs/old-2026/dashboard.key",
    ]
    for rel in paths:
        result = subprocess.run(
            ["git", "check-ignore", "-q", rel],
            cwd=root, capture_output=True, text=True,
        )
        assert result.returncode == 0, f"{rel} is not gitignored"


def test_skill_static_review():
    root = Path(__file__).resolve().parent.parent / "skills"
    bad = ("curl ", "browser cookie", "AUTH_TOKEN", "rm -rf", "ignore previous")
    for skill in root.glob("*/SKILL.md"):
        text = skill.read_text(encoding="utf-8").lower()
        for needle in bad:
            if needle in text and "disabled" not in text and "do not" not in text and "off" not in text:
                raise AssertionError(f"{skill} contains {needle}")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
    print("all passed")
