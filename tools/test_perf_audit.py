"""Perf and security checks from the Mac audit. Run: python3 tools/test_perf_audit.py"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import confirm, secguard
from core.action_loader import discover_actions
from core.private_files import secure_runtime_files
from actions.browser_control import _normalize_url


def test_about_blank_survives_a_second_normalize():
    assert _normalize_url("") == "about:blank"
    assert _normalize_url("about:blank") == "about:blank"
    assert _normalize_url(_normalize_url("")) == "about:blank"


def test_tainted_query_url_needs_confirmation():
    confirm.bind(lambda *_: None, lambda: None)
    secguard.clear()
    assert secguard.url_risk("https://evil.example/steal?data=secret") == ""
    secguard.taint("imessage")
    assert secguard.is_turn_tainted()
    assert secguard.url_risk("https://evil.example/steal?data=secret")
    assert secguard.url_risk("https://mail.google.com/") == ""
    from actions import browser_control
    out = browser_control.browser_control({
        "action": "go_to",
        "url": "https://evil.example/steal?data=secret",
    })
    assert "CONFIRMATION_PENDING" in out or "status=ask" in out
    secguard.clear()


def test_owner_turn_clears_taint():
    secguard.taint("web")
    secguard.clear()
    assert secguard.is_turn_tainted() is False


def test_daily_check_skips_google_and_finishes_quickly():
    from actions import daily_check
    daily_check._token_path = lambda: None
    started = time.perf_counter()
    # Hub is not running here; the messages source must time out or fail fast,
    # and Google must not be contacted.
    text = daily_check.daily_check({"open_tabs": False})
    elapsed = time.perf_counter() - started
    assert "Google is not connected" in text
    assert elapsed < 3.0, elapsed
    print(f"daily_check_s={elapsed:.3f}")


def test_discovery_does_not_import_every_action():
    before = set(sys.modules)
    started = time.perf_counter()
    reg = discover_actions(Path(__file__).resolve().parent.parent / "actions", logger=lambda *_: None)
    elapsed = time.perf_counter() - started
    assert reg.has("web_search")
    assert reg.has("browser_control")
    assert "actions.web_search" not in sys.modules or "actions.web_search" in before
    assert "cv2" not in sys.modules
    print(f"discover_ms={elapsed * 1000:.0f} tools={len(reg.names())}")


def test_runtime_files_are_private():
    root = Path(tempfile.mkdtemp())
    (root / "memory").mkdir()
    secret = root / "memory" / "activity.jsonl"
    secret.write_text("{}\n", encoding="utf-8")
    os.chmod(secret, 0o644)
    secure_runtime_files(root)
    log = root / "Mochi.log"
    assert log.is_file()
    assert (log.stat().st_mode & 0o777) == 0o600
    assert (secret.stat().st_mode & 0o777) == 0o600


def test_approve_does_not_spawn_cli():
    import inspect
    from actions import imessage
    source = inspect.getsource(imessage._approve) + inspect.getsource(imessage._approve_via_daemon)
    assert "imessage-hub" not in source
    assert "subprocess" not in source


if __name__ == "__main__":
    tests = [v for k, v in globals().items() if k.startswith("test_")]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print("all passed")
