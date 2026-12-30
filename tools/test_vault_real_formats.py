"""Hermetic checks for the real-vault note formats found on the owner's Mac.

Fixtures mimic Mochi-managed bullets, Vietnamese aliases, lowercase contacts,
duplicate person notes, and group notes with wiki-link members. Fake 555 numbers
only. Never touches ~/Mochi Brain or config/people.json.
Run: python3 tools/test_vault_real_formats.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions import imessage
from core import text_language
from memory import config_manager as cm
from memory import memory_manager as mm
from memory.obsidian_vault import (
    DIR_PEOPLE,
    MOCHI_END,
    MOCHI_START,
    ObsidianVault,
    init_vault,
    normalize_text_language,
)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))


def _person_note(title: str, bullets: list[str], contact: str = "") -> str:
    signed = []
    for i, bullet in enumerate(bullets):
        signed.append(f"{bullet} <!-- k:rule_{i} c:relationships u:2026-12-30 s:deadbeefcafe -->")
    contact_line = f'contact_name: "{contact}"\n' if contact else ""
    return (
        "---\n"
        "category: relationships\n"
        "source: owner\n"
        "trust: trusted\n"
        f"{contact_line}"
        "aliases: []\n"
        "---\n\n"
        f"# {title}\n\n"
        f"{MOCHI_START}\n"
        + "\n".join(signed)
        + f"\n{MOCHI_END}\n"
    )


def _with_temp_env(fn):
    def wrapper():
        orig_mem = mm.MEMORY_PATH
        orig_vault = mm.VAULT_PATH
        orig_cache = mm._vault_cache
        orig_cfg_dir = cm.CONFIG_DIR
        orig_cfg_file = cm.CONFIG_FILE
        orig_people = imessage._PEOPLE
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                vault_dir = tmp_path / "vault"
                mm.MEMORY_PATH = tmp_path / "long_term.json"
                mm.VAULT_PATH = vault_dir
                mm._vault_cache = None
                cm.CONFIG_DIR = tmp_path / "cfg"
                cm.CONFIG_FILE = cm.CONFIG_DIR / "api_keys.json"
                imessage._PEOPLE = tmp_path / "people.json"
                init_vault(vault_dir)
                fn(tmp_path, vault_dir)
        finally:
            mm.MEMORY_PATH = orig_mem
            mm.VAULT_PATH = orig_vault
            mm._vault_cache = orig_cache
            cm.CONFIG_DIR = orig_cfg_dir
            cm.CONFIG_FILE = orig_cfg_file
            imessage._PEOPLE = orig_people
    wrapper.__name__ = fn.__name__
    return wrapper


def _seed_real_formats(tmp: Path, vault_dir: Path) -> None:
    _write(
        vault_dir / DIR_PEOPLE / "Uncle Khan.md",
        _person_note(
            "Uncle Khan",
            [
                "- Biệt danh: Chú Khan, Khan",
                "- Ngôn ngữ nhắn tin: luôn tiếng Anh, tự dịch",
            ],
        ),
    )
    _write(
        vault_dir / DIR_PEOPLE / "Uncle Khan Old.md",
        _person_note("Uncle Khan Old", ["- Biệt danh: Chú Khan", "- Ghi chú: bản cũ"]),
    )
    _write(
        vault_dir / DIR_PEOPLE / "Uncle Khan Nickname.md",
        _person_note("Uncle Khan Nickname", ["- Biệt danh: Chú Khan"]),
    )
    _write(
        vault_dir / DIR_PEOPLE / "Aunt Trang.md",
        _person_note(
            "Aunt Trang",
            [
                "- Biệt danh: Dì Trang",
                "- Ngôn ngữ nhắn tin: gửi bằng tiếng Han Han nói",
            ],
        ),
    )
    _write(
        vault_dir / DIR_PEOPLE / "Sister Thy Thy.md",
        _person_note(
            "Sister Thy Thy",
            [
                "- Biệt danh: TT, Thy Thy",
                "- contact_name: tt",
                "- Ngôn ngữ nhắn tin: tiếng nào gửi tiếng đó",
            ],
        ),
    )
    _write(
        vault_dir / DIR_PEOPLE / "_Nhóm gia đình.md",
        "---\n"
        "type: group-chat\n"
        "chat_guid: iMessage;+;chat555000222\n"
        "message_language: match\n"
        "source: owner\n"
        "trust: trusted\n"
        "---\n\n"
        "# Nhóm gia đình\n\n"
        "## Thành viên\n"
        "- [[Uncle Khan]]\n"
        "- [[Aunt Trang]]\n"
        "- [[Sister Thy Thy]]\n",
    )
    (tmp / "people.json").write_text(
        json.dumps({
            "people": [
                {"name": "Khan", "search": "Khan", "aliases": ["chú khan", "chu khan"], "handles": ["+15555550111"]},
                {"name": "Trang", "search": "Trang", "aliases": ["dì trang", "di trang"], "handles": ["+15555550112"]},
                {"name": "Thy", "search": "Thy", "aliases": ["tt", "thy thy"], "handles": ["+15555550113"]},
            ],
            "groups": [
                {"name": "Family", "aliases": ["family group", "nhóm gia đình"], "members": ["Khan", "Trang", "Thy"]},
            ],
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    mm._vault_cache = None


def test_natural_language_policy_phrases():
    assert normalize_text_language("luôn tiếng Anh, tự dịch") == "en"
    assert normalize_text_language("always English, auto-translate") == "en"
    assert normalize_text_language("gửi bằng tiếng Han Han nói") == "match"
    assert normalize_text_language("tiếng nào gửi tiếng đó") == "match"
    assert normalize_text_language("match") == "match"


@_with_temp_env
def test_mochi_block_aliases_and_language(tmp: Path, vault_dir: Path):
    _seed_real_formats(tmp, vault_dir)
    v = ObsidianVault(vault_dir)
    uncle = v.distinct_person_contacts("Chú Khan")
    assert len(uncle) == 1, uncle
    assert uncle[0]["title"] == "Uncle Khan"
    aunt = v.find_person_contact_hint("Dì Trang")
    assert aunt and aunt["title"] == "Aunt Trang"
    sister = v.find_person_contact_hint("Thy Thy")
    assert sister and sister["title"] == "Sister Thy Thy"
    tt = v.find_person_contact_hint("tt")
    assert tt and tt["title"] == "Sister Thy Thy"
    assert v.text_language_for("Chú Khan")["policy"] == "en"
    assert v.text_language_for("Chú Khan")["rule"] == "note"
    assert v.text_language_for("Dì Trang")["policy"] == "match"
    assert v.text_language_for("TT")["policy"] == "match"


@_with_temp_env
def test_people_json_display_name_bridges_to_vault_note(tmp: Path, vault_dir: Path):
    _seed_real_formats(tmp, vault_dir)
    v = ObsidianVault(vault_dir)
    # Address-book display name 'Khan' must land on the Uncle Khan note.
    bridged = v.distinct_person_contacts("Khan")
    assert len(bridged) == 1 and bridged[0]["title"] == "Uncle Khan"
    assert v.text_language_for("chú khan", resolved_name="Khan")["policy"] == "en"
    entry = imessage._entry("people", "Chú Khan")
    assert entry and entry["name"] in {"Khan", "Uncle Khan"}


@_with_temp_env
def test_group_wikilinks_message_language_and_aliases(tmp: Path, vault_dir: Path):
    _seed_real_formats(tmp, vault_dir)
    v = ObsidianVault(vault_dir)
    note = v.refresh()[f"{DIR_PEOPLE}/_Nhóm gia đình.md"]
    members = v._group_members(note)
    assert members == ["Uncle Khan", "Aunt Trang", "Sister Thy Thy"]
    for spoken in ("nhóm gia đình", "family group", "Family"):
        hits = v.find_group_notes(spoken)
        assert hits, spoken
        lang = v.text_language_for(spoken)
        assert lang["kind"] == "group", lang
        assert lang["policy"] == "en", "any explicit en member makes the group English"
        assert lang["rule"] == "note"


@_with_temp_env
def test_language_debug_log_has_no_personal_values(tmp: Path, vault_dir: Path):
    _seed_real_formats(tmp, vault_dir)
    from io import StringIO
    from unittest import mock

    buf = StringIO()
    with mock.patch("sys.stdout", buf):
        info = text_language.resolve_policy("Chú Khan", resolved_name="Khan")
    logged = buf.getvalue()
    assert info["policy"] == "en"
    assert "[TextLanguage] rule=note policy=en" in logged
    assert "Khan" not in logged
    assert "Chú" not in logged
    assert "Uncle" not in logged


@_with_temp_env
def test_natural_language_alias_and_text_language_lines(tmp: Path, vault_dir: Path):
    _write(
        vault_dir / DIR_PEOPLE / "Sam Nguyen.md",
        "---\n"
        "category: relationships\n"
        "source: owner\n"
        "trust: trusted\n"
        "---\n\n"
        "# Sam Nguyen\n\n"
        "- Call him Uncle Sam or Sammy.\n"
        "- Always text him in English.\n",
    )
    _write(
        vault_dir / DIR_PEOPLE / "Lan Tran.md",
        "---\n"
        "category: relationships\n"
        "source: owner\n"
        "trust: trusted\n"
        "---\n\n"
        "# Lan Tran\n\n"
        "- Hay gọi là Chị Lan, Lan\n"
        "- Nhắn tin tiếng nào gửi tiếng đó\n",
    )
    _write(
        vault_dir / DIR_PEOPLE / "Minh Le.md",
        "---\n"
        "category: relationships\n"
        "source: owner\n"
        "trust: trusted\n"
        "---\n\n"
        "# Minh Le\n\n"
        "- Likes English movies and studying English.\n",
    )
    v = ObsidianVault(vault_dir)
    assert v.find_person_contact_hint("Uncle Sam")["title"] == "Sam Nguyen"
    assert v.find_person_contact_hint("Sammy")["title"] == "Sam Nguyen"
    sam_lang = v.text_language_for("Uncle Sam")
    assert sam_lang["policy"] == "en" and sam_lang["rule"] == "note"

    assert v.find_person_contact_hint("Chị Lan")["title"] == "Lan Tran"
    lan_lang = v.text_language_for("Chị Lan")
    assert lan_lang["policy"] == "match" and lan_lang["rule"] == "note"

    # Unrelated mention of "English" must NOT be treated as an explicit texting rule
    minh_lang = v.text_language_for("Minh Le")
    assert minh_lang["policy"] == "en" and minh_lang["rule"] == "default"


@_with_temp_env
def test_natural_language_negation_word_boundary_and_alias_guards(tmp: Path, vault_dir: Path):
    from memory.obsidian_vault import _infer_natural_text_language_line

    # Finding 2: negations, whole-word collisions, and ambiguous lines must return ""
    must_reject = [
        "Don't text him in English",
        "Never reply in English",
        "Nhắn tin tiếng Việt, đừng nhắn tiếng Anh",
        "Text him in Vietnamese, not in English",
        "Nhân viên dạy bằng tiếng Anh",
        "Textbook is in English",
        "Don’t text him in English",
        "He doesn't like texts in English",
        "He doesn’t reply in English",
        "Can't reply in English",
    ]
    for line in must_reject:
        assert _infer_natural_text_language_line(line) == "", f"should reject: {line!r}"
    assert _infer_natural_text_language_line("Always text him in English") == "en"

    # Finding 3: ordinary sentences must NOT become aliases
    _write(
        vault_dir / DIR_PEOPLE / "Alex Rivera.md",
        "---\n"
        "category: relationships\n"
        "source: owner\n"
        "trust: trusted\n"
        "---\n\n"
        "# Alex Rivera\n\n"
        "- Call her mom\n"
        "- Call him back tomorrow\n"
        "- Call her Monday\n"
        "- Called yesterday about rent\n"
        "- Goes by train to work\n"
        "- Known as a good cook\n",
    )
    v = ObsidianVault(vault_dir)
    note = v.refresh()[f"{DIR_PEOPLE}/Alex Rivera.md"]
    _contact, aliases = v.person_aliases_from_note(note)
    assert aliases == [], f"ordinary sentences became aliases: {aliases}"

    _write(
        vault_dir / DIR_PEOPLE / "Sam Rivera.md",
        "---\ncategory: relationships\nsource: owner\ntrust: trusted\n---\n\n"
        "# Sam Rivera\n\n- Goes by Sammy\n- Known as Uncle Sam\n",
    )
    note = v.refresh()[f"{DIR_PEOPLE}/Sam Rivera.md"]
    assert v.person_aliases_from_note(note)[1] == ["Sammy", "Uncle Sam"]


if __name__ == "__main__":
    tests = [fn for name, fn in list(globals().items()) if name.startswith("test_") and callable(fn)]
    for fn in tests:
        fn()
        print("ok", fn.__name__)
    print(f"all {len(tests)} real-format vault tests passed")
