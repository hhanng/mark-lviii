"""Live Mac bug fixes: media once, MCP slash/redirect, mute restore, logs.
Run: python3 tools/test_mac_live_fixes.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions import computer_settings as cs
from core.mcp_client import HttpMcpClient, join_mcp_url
from core.mic_mute import auto_mute_action, mute_log_line, video_holds_mic
from core import runtime_log
from core.imessage_hub import mcp_url


def test_dispatcher_runs_media_play_pause_once():
    calls = []

    def fake():
        calls.append("play")
        return "status=unverified wanted=playpause"

    with mock.patch.dict(cs.ACTION_MAP, {"media_play_pause": fake}):
        out = cs.computer_settings({"action": "media_play_pause"})
    assert calls == ["play"], calls
    assert "unverified" in out


def test_dispatcher_runs_media_next_once_per_times():
    calls = []

    def fake():
        calls.append("next")
        return "status=unverified wanted=nexttrack"

    with mock.patch.dict(cs.ACTION_MAP, {"media_next": fake}):
        cs.computer_settings({"action": "media_next", "times": 2})
    assert calls == ["next", "next"], calls


def test_applescript_preferred_when_spotify_running_and_key_is_silent():
    posted = []
    commands = []

    def fake_post(key_type):
        posted.append(key_type)
        return True  # the old bug: True even when the event does nothing

    def fake_command(command):
        commands.append(command)
        return True

    states = iter(["playing", "paused"])
    with mock.patch.object(cs, "_OS", "Darwin"), \
         mock.patch.object(cs, "_post_macos_media_key", side_effect=fake_post), \
         mock.patch.object(cs, "_mac_player_command", side_effect=fake_command), \
         mock.patch.object(cs, "_mac_player_state", side_effect=lambda: next(states)), \
         mock.patch.object(cs, "_mac_player_track", return_value="Song"), \
         mock.patch.object(cs.time, "sleep", return_value=None):
        out = cs.media_play_pause()
    assert commands == ["playpause"]
    assert posted == []
    assert "status=done" in out
    assert "paused" in out


def test_media_unverified_when_neither_path_changes_state():
    with mock.patch.object(cs, "_OS", "Darwin"), \
         mock.patch.object(cs, "_post_macos_media_key", return_value=True), \
         mock.patch.object(cs, "_mac_player_command", return_value=True), \
         mock.patch.object(cs, "_mac_player_state", return_value="playing"), \
         mock.patch.object(cs, "_mac_player_track", return_value="Song"), \
         mock.patch.object(cs.time, "sleep", return_value=None):
        out = cs.media_play_pause()
    assert "status=done" not in out
    assert "unverified" in out


def test_join_mcp_url_keeps_trailing_slash():
    assert join_mcp_url("http://127.0.0.1:8765") == "http://127.0.0.1:8765/mcp/"
    assert join_mcp_url("http://127.0.0.1:8765/", "/mcp") == "http://127.0.0.1:8765/mcp/"
    client = HttpMcpClient("http://127.0.0.1:8765/mcp/")
    assert client.url.endswith("/mcp/")


def test_default_hub_mcp_url_keeps_slash():
    with mock.patch("core.imessage_hub._cfg", return_value={}), \
         mock.patch.dict(os.environ, {"IMESSAGE_HUB_MCP_URL": ""}, clear=False):
        url = mcp_url()
    assert url.endswith("/mcp/"), url


class _RedirectMcp(BaseHTTPRequestHandler):
    last_auth = ""
    last_ctype = ""
    hits = []

    def log_message(self, *_a):
        return

    def do_POST(self):
        # Drain the body before any response, including the 307. On macOS a
        # close with unread bytes resets the client (ConnectionResetError).
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        type(self).hits.append(self.path)
        if self.path == "/mcp":
            self.send_response(307)
            self.send_header("Location", "/mcp/")
            self.end_headers()
            return
        type(self).last_auth = self.headers.get("Authorization") or ""
        type(self).last_ctype = self.headers.get("Content-Type") or ""
        req = json.loads(raw.decode("utf-8"))
        method = req.get("method")
        if method == "notifications/initialized":
            self.send_response(202)
            self.end_headers()
            return
        if method == "initialize":
            result = {"protocolVersion": "2025-03-26", "serverInfo": {"name": "fake"}}
        elif method == "tools/list":
            result = {"tools": [{"name": "contacts_search", "description": "search"}]}
        elif method == "tools/call":
            result = {"content": [{"type": "text", "text": json.dumps({"ok": True})}]}
        else:
            result = {}
        body = json.dumps({"jsonrpc": "2.0", "id": req.get("id"), "result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_mcp_follows_307_and_keeps_auth():
    _RedirectMcp.hits = []
    server = HTTPServer(("127.0.0.1", 0), _RedirectMcp)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/mcp"
        client = HttpMcpClient(url, headers={"Authorization": "Bearer test-token"}, timeout=5)
        client.connect()
        names = {t["name"] for t in client.tools}
        assert "contacts_search" in names
        assert "/mcp/" in _RedirectMcp.hits
        assert _RedirectMcp.last_auth == "Bearer test-token"
        assert "json" in _RedirectMcp.last_ctype.lower()
        # Trailing-slash URL talks to the Hub without needing the redirect.
        _RedirectMcp.hits = []
        direct = HttpMcpClient(url + "/", headers={"Authorization": "Bearer test-token"}, timeout=5)
        direct.connect()
        assert _RedirectMcp.hits
        assert all(path == "/mcp/" for path in _RedirectMcp.hits)
    finally:
        server.shutdown()


def test_video_auto_mute_always_restores():
    assert video_holds_mic(video_on=True, kind="video", sound_muted=False, playing=True)
    assert not video_holds_mic(video_on=True, kind="video", sound_muted=False, playing=False)
    assert not video_holds_mic(video_on=False, kind="video", sound_muted=False, playing=True)
    assert auto_mute_action(holds_mic=True, mic_muted=False, auto_muted=False) == "mute"
    assert auto_mute_action(holds_mic=False, mic_muted=True, auto_muted=True) == "unmute"
    # User-muted mic stays muted after the video goes quiet.
    assert auto_mute_action(holds_mic=False, mic_muted=True, auto_muted=False) == ""
    assert "source=video" in mute_log_line(True, "video")


def test_mute_is_not_persisted_in_config_keys():
    from memory import config_manager
    blob = json.dumps(config_manager.load_api_keys() if hasattr(config_manager, "load_api_keys") else {})
    assert "mic_muted" not in blob
    text = Path(__file__).resolve().parent.parent.joinpath("gui", "window.py").read_text(encoding="utf-8")
    assert "self._muted            = False" in text
    ui = Path(__file__).resolve().parent.parent.joinpath("ui.py").read_text(encoding="utf-8")
    assert "_set_muted" in ui


def test_log_appends_timestamps_rotates_and_redacts():
    root = Path(tempfile.mkdtemp())
    path = root / "Mochi.log"
    path.write_text("previous session\n", encoding="utf-8")
    runtime_log.rotate_if_needed(path, max_bytes=10, backups=2)
    assert (root / "Mochi.log.1").read_text(encoding="utf-8") == "previous session\n"
    path.write_text("second\n", encoding="utf-8")
    runtime_log.rotate_if_needed(path, max_bytes=3, backups=2)
    assert (root / "Mochi.log.1").read_text(encoding="utf-8") == "second\n"
    assert (root / "Mochi.log.2").read_text(encoding="utf-8") == "previous session\n"

    stamped = runtime_log.stamp_line("hello\n")
    assert stamped.startswith("[")
    assert "T" in stamped[:22]
    assert stamped.endswith("hello\n")
    assert runtime_log.redact("Authorization: Bearer abc") == "[redacted]"
    assert "abc" not in runtime_log.stamp_line("api_key=abc\n")

    out = root / "session.log"
    old_out, old_err = sys.stdout, sys.stderr
    try:
        runtime_log._installed = False
        runtime_log.install(out, max_bytes=5 * 1024 * 1024)
        print("boot line")
        print("password=hunter2")
        sys.stdout.flush()
    finally:
        sys.stdout = old_out
        sys.stderr = old_err
        runtime_log._installed = False
    text = out.read_text(encoding="utf-8")
    assert "previous session" not in text
    assert "boot line" in text
    assert "hunter2" not in text
    assert "[redacted]" in text
    # A second launch appends rather than wiping the file.
    with out.open("a", encoding="utf-8") as fh:
        fh.write("keep-me\n")
    old_out, old_err = sys.stdout, sys.stderr
    try:
        runtime_log.install(out)
        print("second launch")
        sys.stdout.flush()
    finally:
        sys.stdout = old_out
        sys.stderr = old_err
        runtime_log._installed = False
    again = out.read_text(encoding="utf-8")
    assert "keep-me" in again
    assert "second launch" in again
    assert (out.stat().st_mode & 0o777) == 0o600


def test_macos_launcher_appends():
    text = Path(__file__).resolve().parent.parent.joinpath("packaging", "macos", "Mochi").read_text(encoding="utf-8")
    assert '>>"$LOG"' in text
    assert '>"$HOME/Library/Logs/Mochi.log"' not in text


if __name__ == "__main__":
    tests = [v for k, v in globals().items() if k.startswith("test_")]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print("all passed")
