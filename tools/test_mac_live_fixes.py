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
from core import imessage_hub
from actions import imessage
from core.recipient import decide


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


class _HubMcp(BaseHTTPRequestHandler):
    tools = [
        {"name": "contacts_search", "description": "search"},
        {"name": "imsg_list_chats", "description": "chats"},
    ]

    def log_message(self, *_a):
        return

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        req = json.loads(raw.decode("utf-8"))
        method = req.get("method")
        if method == "notifications/initialized":
            self.send_response(202)
            self.end_headers()
            return
        if method == "initialize":
            result = {"protocolVersion": "2025-03-26", "serverInfo": {"name": "hub"}}
        elif method == "tools/list":
            result = {"tools": self.tools}
        elif method == "tools/call":
            name = req["params"]["name"]
            args = req["params"].get("arguments") or {}
            query = str(args.get("query") or "")
            if name == "contacts_search":
                book = {
                    "Khan": [{"name": "Khan", "handles": ["+15555550101"]}],
                    "Trang": [{"name": "Trang", "handles": ["+15555550102"]}],
                    "Anh": [
                        {"name": "Anh Nguyen", "handles": ["+15555550103"]},
                        {"name": "Anh Tran", "handles": ["+15555550104"]},
                    ],
                }
                payload = {"readable": True, "contacts": book.get(query, [])}
            elif name == "imsg_list_chats":
                chats = {
                    "Khan": [{"chat_id": 1, "chat_identifier": "+15555550101",
                              "display_name": "Khan", "is_group": False}],
                    "Trang": [{"chat_id": 2, "chat_identifier": "+15555550102",
                               "display_name": "Trang", "is_group": False}],
                }
                payload = {"chats": chats.get(query, [])}
            else:
                payload = {"ok": True, "tool": name}
            result = {"content": [{"type": "text", "text": json.dumps(payload)}]}
        else:
            result = {}
        body = json.dumps({"jsonrpc": "2.0", "id": req.get("id"), "result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_hub_mcp_call_resolves_without_rpc_fallback():
    """The MCP path must work on its own. RPC fallback used to hide UnboundLocalError."""
    server = HTTPServer(("127.0.0.1", 0), _HubMcp)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    cfg = {
        "imessage_hub_base_url": f"http://127.0.0.1:{port}",
        "imessage_hub_mcp_url": f"http://127.0.0.1:{port}/mcp/",
        "imessage_hub_token": "test-token",
    }
    imessage_hub.reset()
    try:
        with mock.patch.object(imessage_hub, "_cfg", return_value=cfg), \
             mock.patch.object(imessage_hub, "_token", return_value="test-token"), \
             mock.patch.object(imessage_hub, "_rpc_http", side_effect=AssertionError("RPC fallback hid the MCP bug")):
            assert imessage_hub.connect() == "mcp-http"
            khan = imessage_hub.call("contacts_search", {"query": "Khan"})
            trang = imessage_hub.call("contacts_search", {"query": "Trang"})
            anh = imessage_hub.call("contacts_search", {"query": "Anh"})
            assert khan["contacts"][0]["handles"] == ["+15555550101"]
            assert trang["contacts"][0]["handles"] == ["+15555550102"]
            with mock.patch.object(imessage, "_book", return_value={"people": [], "groups": []}):
                found_khan = imessage._candidates("Khan")
                found_trang = imessage._candidates("Trang")
                found_anh = imessage._candidates("Anh")
            chosen, why = decide("Khan", found_khan, recent_handles={"+15555550101"})
            assert chosen and chosen["handle"] == "+15555550101", why
            chosen, why = decide("Trang", found_trang, recent_handles={"+15555550102"})
            assert chosen and chosen["handle"] == "+15555550102", why
            chosen, why = decide("Anh", found_anh)
            assert chosen is None
            assert "+15555550103" in why and "+15555550104" in why
            assert anh["contacts"]
    finally:
        imessage_hub.reset()
        server.shutdown()


def test_redirected_stdout_is_not_written_twice_or_raw():
    """Launcher `>> log` makes stdout the log file. Each line once, timestamped, redacted."""
    root = Path(tempfile.mkdtemp())
    path = root / "Mochi.log"
    path.write_text("", encoding="utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND)
    old_out, old_err = sys.stdout, sys.stderr
    old_fd1, old_fd2 = os.dup(1), os.dup(2)
    try:
        os.dup2(fd, 1)
        os.dup2(fd, 2)
        sys.stdout = os.fdopen(1, "w", encoding="utf-8", closefd=False)
        sys.stderr = os.fdopen(2, "w", encoding="utf-8", closefd=False)
        assert runtime_log._same_file(sys.stdout, path)
        runtime_log._installed = False
        runtime_log.install(path)
        print("plain boot")
        print("password=hunter2")
        sys.stdout.flush()
        sys.stderr.flush()
    finally:
        sys.stdout = old_out
        sys.stderr = old_err
        os.dup2(old_fd1, 1)
        os.dup2(old_fd2, 2)
        os.close(old_fd1)
        os.close(old_fd2)
        os.close(fd)
        runtime_log._installed = False
    text = path.read_text(encoding="utf-8")
    assert text.count("plain boot") == 1, text
    assert "hunter2" not in text
    assert "[redacted]" in text
    for line in text.splitlines():
        if not line.strip():
            continue
        assert line.startswith("["), line
        assert "T" in line[:22]


def test_clean_quit_accepts_close_without_prompt():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtGui import QCloseEvent
    from gui.window import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow("face.png")
    event = QCloseEvent()
    win.closeEvent(event)
    assert event.isAccepted()
    assert win._force_quit is True
    win._clean_quit()
    ui_src = Path(__file__).resolve().parent.parent.joinpath("ui.py").read_text(encoding="utf-8")
    assert "SIGTERM" in ui_src
    assert "_install_clean_quit" in ui_src
    win.close()
    app.processEvents()


def test_approve_via_daemon_uses_local_approval_secret():
    from actions import imessage

    seen = {}

    class _ApproveHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            seen["path"] = self.path
            seen["secret"] = self.headers.get("X-Approval-Secret")
            body = json.dumps({"sent": True, "status": "approved_sent"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer(("127.0.0.1", 0), _ApproveHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        with mock.patch.object(imessage_hub, "base_url", return_value=f"http://127.0.0.1:{port}"), \
             mock.patch.object(imessage_hub, "approval_secret", return_value="test-secret"):
            res = imessage._approve_via_daemon(42)
        assert res and res.get("sent") is True
        assert seen == {"path": "/api/local/approve/42", "secret": "test-secret"}
    finally:
        server.shutdown()
        server.server_close()


def test_resolve_for_send_prefers_single_phone_handle_in_people_json():
    from actions import imessage

    orig_people = imessage._PEOPLE
    try:
        with tempfile.TemporaryDirectory() as tmp:
            pfile = Path(tmp) / "people.json"
            pfile.write_text(json.dumps({
                "people": [{
                    "name": "Sister Test",
                    "search": "Test",
                    "aliases": ["tt", "sis"],
                    "handles": ["+15555550113", "sis@example.com"],
                }],
                "groups": [],
            }), encoding="utf-8")
            imessage._PEOPLE = pfile
            chat = {"handle": "+15555550113", "name": "tt", "chat_id": 7}
            with mock.patch.object(imessage, "_find", return_value=[chat]):
                person, err = imessage._resolve_for_send("TT")
            assert err is None, err
            assert person and person["handle"] == "+15555550113"
    finally:
        imessage._PEOPLE = orig_people


def test_weather_strips_timezone_parenthetical():
    from core import weather_met

    assert weather_met._clean_city("Dallas, Texas (America/Chicago timezone)") == "Dallas, Texas"
    assert weather_met._clean_city("Ho Chi Minh City (ICT)") == "Ho Chi Minh City"


def test_ai_team_antigravity_uses_attached_p_flag_and_flags_denied():
    from actions import ai_team

    argv, stdin = ai_team._command("antigravity", "fix weather", "conv-1")
    assert argv[0] == "agy"
    assert "--output-format" in argv and "json" in argv
    assert "--conversation=conv-1" in argv
    assert "-p=fix weather" in argv
    assert stdin == ""
    parsed = ai_team._parse(json.dumps({
        "conversation_id": "c1",
        "status": "SUCCESS",
        "response": "",
        "denied_actions": [{"action": "command", "display_name": "Bash"}],
    }))
    assert parsed["error"] is True
    assert "Bash" in parsed["text"]


def test_imessage_raw_handle_group_cancel_and_compact():
    from actions import imessage
    from core import confirm

    with mock.patch.object(imessage, "_find", return_value=[{"handle": "+14697030528", "name": "tt", "chat_id": 11}]):
        person, err = imessage._resolve_for_send("+14697030528")
    assert err is None and person and person["chat_id"] == 11 and person["name"] == "tt"

    with mock.patch.object(imessage, "_find", return_value=[]):
        person2, err2 = imessage._resolve_for_send("+15555550199")
    assert err2 is None and person2 and person2["chat_id"] is None

    compact = imessage._compact_result({"body": "hi", "body_sha256": "abc", "empty": "", "nested": {"security_notice": "x", "id": 1}})
    assert compact == {"body": "hi", "nested": {"id": 1}}

    with mock.patch.object(confirm, "withdraw", side_effect=lambda k: k == "imessage"):
        res = imessage.imessage({"action": "cancel"})
    assert "cancelled=true" in res


def test_web_search_expands_near_me():
    from actions import web_search, weather_report

    with mock.patch.object(weather_report, "_remembered_city", return_value="Dallas, Texas"):
        assert web_search._expand_near_me("tailor shops near me") == "tailor shops in Dallas, Texas"
        assert web_search._expand_near_me("tailor shops in Austin") == "tailor shops in Austin"


def test_maps_builds_real_google_and_apple_urls():
    from actions import maps

    u1 = maps.build_search_url("Northwest Community Park, Frisco")
    assert u1.startswith("https://www.google.com/maps/search/?api=1&query=")
    assert "Northwest+Community+Park" in u1

    u2 = maps.build_directions_url("PGA Frisco", origin="Northwest Community Park, Frisco", travel_mode="walking")
    assert u2.startswith("https://www.google.com/maps/dir/?api=1")
    assert "travelmode=walking" in u2

    u3 = maps.build_directions_url("PGA Frisco", origin="Northwest Community Park, Frisco", travel_mode="walking", provider="apple")
    assert u3.startswith("https://maps.apple.com/?")
    assert "dirflg=w" in u3

    res = maps.maps_action({"action": "link", "places": ["Northwest Community Park, Frisco", "PGA Frisco"]})
    assert "status=done" in res
    assert "https://www.google.com/maps/search/?api=1&query=" in res


if __name__ == "__main__":
    tests = [v for k, v in globals().items() if k.startswith("test_")]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print("all passed")
