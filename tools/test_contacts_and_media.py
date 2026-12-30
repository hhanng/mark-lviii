"""Name to phone lookup, and macOS media keys. Run: python3 tools/test_contacts_and_media.py"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions import call, imessage
from actions import computer_settings as cs
from core.recipient import decide


def test_thuy_matches_thuy_with_diacritics():
    def fake_rpc(action, params, timeout=30):
        if action == "imsg_list_chats":
            return {"chats": []}
        if action == "contacts_search":
            assert params["query"] == "Thuy"
            return {"readable": True, "contacts": [
                {"name": "Thùy", "handles": ["+15555550199"]},
            ]}
        return {}

    with mock.patch.object(imessage, "_rpc", side_effect=fake_rpc), \
         mock.patch.object(imessage, "_book", return_value={"people": [], "groups": []}):
        found = imessage._candidates("Thuy")
        assert found and found[0]["handle"] == "+15555550199", found
        assert found[0]["name"] == "Thùy"
        chosen, why = decide("Thuy", found, recent_handles={"+15555550199"})
        assert chosen and chosen["handle"] == "+15555550199", why


def test_ambiguous_name_asks_with_full_numbers():
    people = [
        {"name": "Thùy Nguyễn", "handle": "+15555550199", "chat_id": 1},
        {"name": "Thuy Tran", "handle": "+15555550188", "chat_id": 2},
    ]
    chosen, why = decide("Thuy", people)
    assert chosen is None
    assert "+15555550199" in why and "+15555550188" in why


def test_call_prefers_phone_and_falls_back_to_email():
    book = {
        "Dr Test": ["(214) 555-0100", "dr@example.com"],
        "Mail Test": ["m@example.com"],
    }

    def fake_rpc(action, params, timeout=30):
        if action == "imsg_list_chats":
            return {"chats": []}
        if action == "contacts_search":
            query = params.get("query")
            return {"readable": True, "contacts": [
                {"name": n, "handles": h} for n, h in book.items() if n == query]}
        return {}

    with mock.patch.object(imessage, "_rpc", side_effect=fake_rpc), \
         mock.patch.object(imessage, "_book", return_value={"people": [], "groups": []}):
        handle, name, err = call._handle("Dr Test")
        assert err is None and handle == "+12145550100", (handle, err)
        handle, name, err = call._handle("Mail Test")
        assert err is None and handle == "m@example.com", (handle, err)


def test_call_resolves_name_through_hub():
    def fake_rpc(action, params, timeout=30):
        if action == "contacts_search":
            return {"readable": True, "contacts": [{"name": "Thùy", "handles": ["+15555550199"]}]}
        if action == "imsg_list_chats":
            return {"chats": []}
        return {}

    with mock.patch.object(imessage, "_rpc", side_effect=fake_rpc), \
         mock.patch.object(imessage, "_book", return_value={"people": [], "groups": []}), \
         mock.patch("actions.call.platform.system", return_value="Darwin"), \
         mock.patch("actions.call.subprocess.run", return_value=mock.Mock(returncode=0)) as opened:
        out = call.call({"contact": "Thuy", "kind": "phone"})
    assert "+15555550199" in out or "Thùy" in out, out
    assert opened.called
    assert "tel://" in opened.call_args[0][0][1]


def test_macos_media_key_posts_nx_events_and_does_not_claim_done():
    posted = []

    def fake_post(key_type):
        posted.append(key_type)
        return True

    with mock.patch.object(cs, "_OS", "Darwin"), \
         mock.patch.object(cs, "_post_macos_media_key", side_effect=fake_post), \
         mock.patch.object(cs, "_mac_player_state", return_value=""), \
         mock.patch.object(cs, "_mac_player_command", return_value=False), \
         mock.patch.object(cs, "_mac_player_track", return_value=""), \
         mock.patch.object(cs.time, "sleep", return_value=None):
        out = cs.media_play_pause()
    assert posted == [16]
    assert "status=unverified" in out or "unverified" in out
    assert "status=done" not in out


def test_macos_media_confirms_when_player_state_changes():
    states = iter(["playing", "paused"])
    posted = []
    with mock.patch.object(cs, "_OS", "Darwin"), \
         mock.patch.object(cs, "_post_macos_media_key", side_effect=lambda k: posted.append(k) or True), \
         mock.patch.object(cs, "_mac_player_command", return_value=True) as script, \
         mock.patch.object(cs, "_mac_player_state", side_effect=lambda: next(states)), \
         mock.patch.object(cs, "_mac_player_track", return_value="Song"), \
         mock.patch.object(cs.time, "sleep", return_value=None):
        out = cs.media_play_pause()
    assert script.called
    assert posted == []
    assert "status=done" in out
    assert "paused" in out


if __name__ == "__main__":
    tests = [v for k, v in globals().items() if k.startswith("test_")]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print("all passed")
