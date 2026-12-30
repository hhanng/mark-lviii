"""English-by-default speech and vault-driven outgoing text language.

Hermetic: temp vault, fake 555 handles, mocked translation. Never touches
~/Mochi Brain or live Contacts.
Run: python3 tools/test_reply_and_text_language.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions import imessage
from core import cancel_window, confirm, owner_turn, reply_language, text_language
from memory import config_manager as cm
from memory import memory_manager as mm
from memory.obsidian_vault import ABOUT_FILE, DIR_PEOPLE, ObsidianVault, init_vault


def _write(path: Path, body: str, frontmatter: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = body if not frontmatter else f"---\n{frontmatter.strip()}\n---\n\n{body}"
    path.write_text(text, encoding="utf-8")
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))


def _with_temp_env(fn):
    def wrapper():
        orig_mem = mm.MEMORY_PATH
        orig_vault = mm.VAULT_PATH
        orig_cache = mm._vault_cache
        orig_cfg_dir = cm.CONFIG_DIR
        orig_cfg_file = cm.CONFIG_FILE
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                vault_dir = tmp_path / "vault"
                mm.MEMORY_PATH = tmp_path / "long_term.json"
                mm.VAULT_PATH = vault_dir
                mm._vault_cache = None
                cm.CONFIG_DIR = tmp_path / "cfg"
                cm.CONFIG_FILE = cm.CONFIG_DIR / "api_keys.json"
                init_vault(vault_dir)
                reply_language.reset_session()
                fn(tmp_path, vault_dir)
        finally:
            mm.MEMORY_PATH = orig_mem
            mm.VAULT_PATH = orig_vault
            mm._vault_cache = orig_cache
            cm.CONFIG_DIR = orig_cfg_dir
            cm.CONFIG_FILE = orig_cfg_file
            reply_language.reset_session()
            cancel_window.clear()
    wrapper.__name__ = fn.__name__
    return wrapper


def test_prompt_and_config_default_english():
    prompt = Path(__file__).resolve().parent.parent.joinpath("core", "prompt.txt").read_text(encoding="utf-8")
    assert "Speak English by default" in prompt
    assert "nói tiếng Việt đi" in prompt
    assert "nhớ là" in prompt and "ghi lại" in prompt and "hủy" in prompt
    assert "text_language: en" in prompt
    assert "text_language:" in prompt and "match" in prompt
    readme = Path(__file__).resolve().parent.parent.joinpath("readme.md").read_text(encoding="utf-8")
    assert "casual Vietnamese when you speak Vietnamese" not in readme
    reply_language.reset_session()
    assert reply_language.current() == "en"
    assert reply_language.speech_language_code() == "en-US"
    assert reply_language.detect_explicit_switch("hôm nay trời đẹp") is None
    assert reply_language.note_utterance("nói tiếng Việt đi") == "vi"
    assert reply_language.current() == "vi"
    assert reply_language.speech_language_code() == "vi-VN"
    assert reply_language.note_utterance("speak English") == "en"
    reply_language.note_utterance("speak Vietnamese")
    reply_language.reset_session()
    assert reply_language.current() == "en"


@_with_temp_env
def test_config_reply_language_roundtrip(tmp: Path, vault_dir: Path):
    assert cm.get_reply_language() == "en"
    cm.save_reply_language("vi")
    assert cm.get_reply_language() == "vi"
    cm.save_reply_language("en")
    assert cm.get_reply_language() == "en"


@_with_temp_env
def test_owner_note_language_beats_imported_note(tmp: Path, vault_dir: Path):
    _write(
        vault_dir / ABOUT_FILE,
        "# Về tôi\n\n- Language: English listening practice; speak English by default\n",
        "source: owner\ntrust: trusted",
    )
    _write(
        vault_dir / "Về tôi - từ AI khác.md",
        "# Imported\n\n- Language: always answer in Vietnamese\n",
        "source: imported-ai-memory\ntrust: owner-tools",
    )
    mm._vault_cache = None
    prompt = mm.format_memory_for_prompt(mm.load_memory())
    assert "English listening practice" in prompt
    assert "always answer in Vietnamese" not in prompt


def _seed_people(vault_dir: Path) -> None:
    _write(
        vault_dir / DIR_PEOPLE / "Uncle Pat.md",
        "# Uncle Pat\n\n- Aliases: Chu Pat\n- Ngôn ngữ nhắn tin: en\n",
        "contact_name: Uncle Pat\naliases: [Chu Pat]\ntext_language: en\nsource: owner\ntrust: trusted",
    )
    _write(
        vault_dir / DIR_PEOPLE / "Aunt Mei.md",
        "# Aunt Mei\n\n- Aliases: Di Mei\n",
        "contact_name: Aunt Mei\naliases: [Di Mei]\ntext_language: match\nsource: owner\ntrust: trusted",
    )
    _write(
        vault_dir / DIR_PEOPLE / "Sister Bo.md",
        "# Sister Bo\n\n- Aliases: BB\n- Ngôn ngữ nhắn tin: match\n",
        "contact_name: Sister Bo\naliases: [BB]\nsource: owner\ntrust: trusted",
    )
    _write(
        vault_dir / DIR_PEOPLE / "_Family Group.md",
        "# Family Group\n\n- Members: Uncle Pat, Aunt Mei, Sister Bo\n",
        "type: group-chat\nchat_guid: iMessage;+;chat555000111\nmembers: [Uncle Pat, Aunt Mei, Sister Bo]\n"
        "text_language: match\nsource: owner\ntrust: trusted",
    )


@_with_temp_env
def test_text_language_policies_from_temp_vault(tmp: Path, vault_dir: Path):
    _seed_people(vault_dir)
    mm._vault_cache = None
    v = ObsidianVault(vault_dir)
    assert v.text_language_for("Uncle Pat")["policy"] == "en"
    assert v.text_language_for("Chu Pat")["policy"] == "en"
    assert v.text_language_for("Aunt Mei")["policy"] == "match"
    assert v.text_language_for("BB")["policy"] == "match"
    group = v.text_language_for("Family Group")
    assert group["kind"] == "group"
    assert group["policy"] == "en", "any en member makes the group English"
    assert v.text_language_for("Someone Unknown")["policy"] == "en"


@_with_temp_env
def test_translate_en_keeps_match_and_shows_confirmation(tmp: Path, vault_dir: Path):
    _seed_people(vault_dir)
    mm._vault_cache = None

    def fake_translate(text: str) -> str:
        return "I will come home late, Uncle Pat"

    confirm.bind(lambda *_: None, lambda: None)
    confirm.resolve(False)
    owner_turn.note("text Aunt Mei")
    imessage._resolve_for_send = lambda contact, uncertain=False: (
        {"name": contact, "handle": "+15555550101", "chat_id": 7}, None
    )
    imessage._hub_tools = lambda: set()

    with mock.patch.object(text_language, "translate_to_english", side_effect=fake_translate):
        match_out = imessage.imessage({
            "action": "send", "contact": "Aunt Mei", "text": "tối nay con về trễ",
        })
        assert "CONFIRMATION_PENDING" in match_out
        assert "tối nay con về trễ" in match_out
        assert "translated from" not in match_out
        confirm.resolve(False)

        en_out = imessage.imessage({
            "action": "send", "contact": "Uncle Pat", "text": "tối nay con về trễ",
        })
        assert "CONFIRMATION_PENDING" in en_out
        assert "I will come home late, Uncle Pat" in en_out
        assert "translated from" in en_out
        confirm.resolve(False)

        default_out = imessage.imessage({
            "action": "send", "contact": "Unknown Friend", "text": "tối nay con về trễ",
        })
        assert "I will come home late, Uncle Pat" in default_out

    owner_turn.note("nhắn cho Uncle Pat là tối nay con về trễ")
    imessage._hub_tools = lambda: {"send_now", "send_cancel"}
    cancel_window.WINDOW_SECONDS = 30
    seen = []

    def fake_rpc(action, params, timeout=30):
        seen.append((action, dict(params)))
        return {"draft_id": 3, "sent": False, "pending": True}

    with mock.patch.object(text_language, "translate_to_english", side_effect=fake_translate), \
         mock.patch.object(imessage, "_rpc", side_effect=fake_rpc), \
         mock.patch("core.imessage_hub.owner_command_token", return_value="local-owner-token"):
        commanded = imessage.imessage({
            "action": "send", "contact": "Uncle Pat",
            "text": "tối nay con về trễ", "commanded": True,
        })
    assert "CANCEL_WINDOW" in commanded
    assert "I will come home late, Uncle Pat" in commanded
    assert "+15555550101" in commanded
    cancel_window.clear()


@_with_temp_env
def test_draft_translates_for_en_recipient(tmp: Path, vault_dir: Path):
    _seed_people(vault_dir)
    mm._vault_cache = None
    imessage._resolve_person = lambda contact: (
        {"name": "Uncle Pat", "handle": "+15555550101", "chat_id": 7}, None
    )
    captured = {}

    def fake_rpc(action, params, timeout=30):
        captured["action"] = action
        captured["params"] = dict(params)
        return {"id": 11}

    with mock.patch.object(text_language, "translate_to_english", return_value="See you at dinner, Uncle Pat"), \
         mock.patch.object(imessage, "_rpc", side_effect=fake_rpc):
        out = imessage.imessage({
            "action": "draft", "contact": "Uncle Pat", "text": "tối nay ăn cơm với chú Pat",
        })
    assert captured["params"]["body"] == "See you at dinner, Uncle Pat"
    assert "See you at dinner, Uncle Pat" in out
    assert "+15555550101" == captured["params"]["recipient_handle"]


if __name__ == "__main__":
    tests = [fn for name, fn in list(globals().items()) if name.startswith("test_") and callable(fn)]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print(f"all {len(tests)} reply/text language tests passed")
