"""Obsidian vault backend for Mochi's long-term memory.

Security & durability invariants:
- Vault markdown files are the source of truth for long-term facts.
- Atomic writes (full os.write loop + fsync + os.replace, 0o600) under an RLock,
  with optimistic mtime conflict retry so concurrent Obsidian edits are never lost.
- Mochi NEVER overwrites owner-authored text: Mochi only edits inside paired
  full-line ``<!-- mochi:start --> ... <!-- mochi:end -->`` blocks (or appends
  a new block if ``mochi:end`` is missing), and updates frontmatter in-place
  without destroying owner comments, nested YAML, or formatting.
- Cryptographic fact signing: only lines signed by ``upsert_fact`` with the
  vault's local HMAC key (``.obsidian/.mochi_fact_key``) are parsed as trusted
  facts, and each note path enforces its allowed categories. External data
  (GitHub PR/issue titles, briefings, Inbox) is sanitized and NEVER becomes a
  trusted fact.
- Trust boundary: Inbox/ (including images/PDFs), symlinks resolving outside
  the vault, and pasted chat transcripts are ALWAYS untrusted.
- Phone numbers are scrubbed on EVERY vault write path (never stored in vault).
- One-time, idempotent migration with timestamped backups and a migration marker.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import threading
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any

MOCHI_START = "<!-- mochi:start -->"
MOCHI_END = "<!-- mochi:end -->"
GITHUB_START = "<!-- mochi:github:start -->"
GITHUB_END = "<!-- mochi:github:end -->"

FACT_CATEGORIES = (
    "identity",
    "preferences",
    "projects",
    "relationships",
    "wishes",
    "notes",
    "instructions",
)

# Vault layout (Vietnamese folder names per owner spec)
ABOUT_FILE = "Về tôi.md"
DIR_PEOPLE = "Người"
DIR_PROJECTS = "Dự án"
DIR_STUDY = "Học"
DIR_DAILY = "Nhật ký"
DIR_INBOX = "Inbox"
DIR_MOCHI = "Mochi"
DIR_TEMPLATES = "Templates"

INTERNSHIP_TRACKER_REL = f"{DIR_PROJECTS}/Internship Tracker.md"
QUICK_NOTES_REL = f"{DIR_MOCHI}/Ghi chú nhanh.md"
RULES_REL = f"{DIR_MOCHI}/Quy tắc.md"
WISHES_REL = f"{DIR_MOCHI}/Ước muốn.md"
NOTES_REL = f"{DIR_MOCHI}/Ghi chú.md"
GUIDE_FILENAME = "_Hướng dẫn.md"

MIGRATION_MARKER_REL = ".obsidian/mochi_migration.json"
FACT_KEY_REL = ".obsidian/.mochi_fact_key"

_INBOX_ATTACHMENT_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".heic", ".gif", ".pdf"}

_MOCHI_START_LINE_RE = re.compile(r"^[ \t]*<!--\s*mochi:start\s*-->[ \t]*$", re.MULTILINE)
_MOCHI_END_LINE_RE = re.compile(r"^[ \t]*<!--\s*mochi:end\s*-->[ \t]*$", re.MULTILINE)
_GITHUB_START_LINE_RE = re.compile(r"^[ \t]*<!--\s*mochi:github:start\s*-->[ \t]*$", re.MULTILINE)
_GITHUB_END_LINE_RE = re.compile(r"^[ \t]*<!--\s*mochi:github:end\s*-->[ \t]*$", re.MULTILINE)

_FACT_META_RE = re.compile(
    r"<!--\s*k:(?P<key>[A-Za-z0-9_.\-]+)\s+c:(?P<cat>[a-z_]+)\s+u:(?P<upd>[0-9T:\-+.Z]+)"
    r"(?:\s+s:(?P<sig>[0-9a-f]{12}))?\s*-->"
)
_BULLET_KV_RE = re.compile(r"^\s*[-*]\s+\*\*(?P<label>[^*]+)\*\*\s*:\s*(?P<val>.+?)\s*$")
_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)

# Phone-like spans: optional +, then digits with spaces/dots/dashes/parens.
# A candidate is a phone number when it holds 10 to 15 digits. Dates such as
# 2026-12-30 have only 8 digits and are left alone.
_PHONE_RE = re.compile(
    r"(?<![A-Za-z0-9_])(\+?\d[\d\s.\-()]{8,20}\d)(?![A-Za-z0-9_])"
)


def _phone_digit_count(text: str) -> int:
    return sum(ch.isdigit() for ch in text)

_UNTRUSTED_SOURCES = {"inbox", "chat", "pasted_chat", "external", "web", "email", "imessage", "github"}
_PASTED_CHAT_MARKERS = ("<<<untrusted", "```chat", "> [chat]", "[pasted chat]", "begin forwarded message", "forwarded message")
_CHAT_LINE_RE = re.compile(
    r"^(?:\[?\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?\]?\s+[^:\n]{1,40}:\s*\S|"
    r"[^:\n]{1,32}\s*\(\d{1,2}:\d{2}(?:\s*[AP]M)?\):\s*\S|"
    r"(?:From|Sent|To|Subject):\s+.+)",
    re.IGNORECASE,
)

_VI_SYNONYMS = {
    "em": ["sister"], "gai": ["sister"], "chi": ["sister"],
    "chu": ["uncle"], "cau": ["uncle"], "di": ["aunt"], "co": ["aunt"],
    "quy": ["rule", "rules"], "tac": ["rule", "rules"], "luat": ["rule", "rules"],
    "mon": ["food", "favorite"], "an": ["food", "favorite", "project"],
    "thich": ["favorite", "preference"], "nho": ["remember", "note"],
    "so": ["phone", "number"], "dien": ["phone"], "thoai": ["phone"],
    "hoc": ["study", "flashcard", "quiz"], "du": ["project", "repo"],
    "thuc": ["internship", "intern"], "tap": ["internship", "intern"],
    "nhat": ["daily", "journal", "briefing"], "ky": ["daily", "journal"],
}


def fold_vi(text: str) -> str:
    """Lowercase and strip Vietnamese diacritics for accent-insensitive search."""
    s = unicodedata.normalize("NFD", str(text or "").lower())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return s.replace("đ", "d")


def normalize_key(key: str) -> str:
    """Normalize a fact key to a safe, space-free identifier."""
    folded = fold_vi(str(key or ""))
    cleaned = re.sub(r"[^a-z0-9_.\-]+", "_", folded).strip("_")
    return cleaned[:64] or "fact"


def encode_inline(text: str) -> str:
    """Encode multiline text safely onto one markdown line (lossless round-trip)."""
    s = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    s = s.replace("\\", "\\\\").replace("\n", "\\n")
    return s.strip()


def decode_inline(text: str) -> str:
    """Decode inline-encoded text back to multiline string."""
    s = str(text or "")
    out: list[str] = []
    i = 0
    n = len(s)
    while i < n:
        if s[i] == "\\" and i + 1 < n:
            nxt = s[i + 1]
            if nxt == "n":
                out.append("\n")
                i += 2
                continue
            if nxt == "\\":
                out.append("\\")
                i += 2
                continue
        out.append(s[i])
        i += 1
    return "".join(out)


def sanitize_external_text(text: str) -> str:
    """Neutralize HTML comments and phone numbers in untrusted/external text."""
    s = scrub_phone_numbers(str(text or ""))
    s = s.replace("<!--", "&lt;!--").replace("-->", "--&gt;")
    return s


def _is_phone_span(span: str) -> bool:
    digits = _phone_digit_count(span)
    if span.lstrip().startswith("+"):
        return 10 <= digits <= 15
    # Bare numbers: 10 digits, or 11 digits with a leading country code 1.
    # Longer digit runs are timestamps / ids, not phone numbers.
    return digits == 10 or (digits == 11 and span.lstrip("+").lstrip().startswith("1"))


def contains_phone_number(text: str) -> bool:
    for match in _PHONE_RE.finditer(str(text or "")):
        if _is_phone_span(match.group(1)):
            return True
    return False


def scrub_phone_numbers(text: str) -> str:
    """Remove phone numbers from vault text (numbers stay in Contacts / Hub)."""
    raw = str(text or "")

    def _replace(match: re.Match[str]) -> str:
        if _is_phone_span(match.group(1)):
            return "[số điện thoại xem trong Danh bạ/Hub]"
        return match.group(0)

    return _PHONE_RE.sub(_replace, raw)


def sanitize_filename(name: str, fallback: str = "Ghi chú") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', " ", str(name or "")).strip()
    cleaned = re.sub(r"\s+", " ", cleaned).strip(". ")
    return cleaned[:80] or fallback


def wikilink(name: str) -> str:
    stem = sanitize_filename(name)
    return f"[[{stem}]]"


def atomic_write_text(path: Path, content: str, mode: int = 0o600) -> None:
    """Write UTF-8 text atomically: full os.write loop + fsync + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    data = content.encode("utf-8")
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        try:
            view = memoryview(data)
            written = 0
            while written < len(data):
                n = os.write(fd, view[written:])
                if n <= 0:
                    raise OSError("short write to temp file")
                written += n
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
        os.replace(tmp, path)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def _split_yaml_inline_list(inner: str) -> list[str]:
    """Split a YAML inline list respecting single/double quotes and escaped chars."""
    items: list[str] = []
    cur: list[str] = []
    quote: str | None = None
    i = 0
    while i < len(inner):
        ch = inner[i]
        if quote:
            if ch == "\\" and i + 1 < len(inner):
                cur.append(inner[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            else:
                cur.append(ch)
        else:
            if ch in ('"', "'"):
                quote = ch
            elif ch == ",":
                val = "".join(cur).strip()
                if val:
                    items.append(val)
                cur = []
            else:
                cur.append(ch)
        i += 1
    tail = "".join(cur).strip()
    if tail:
        items.append(tail)
    return items


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Parse top-level YAML frontmatter into a dict and return (meta, body)."""
    m = _FRONTMATTER_RE.match(text or "")
    if not m:
        return {}, text or ""
    raw_yaml = m.group(1)
    body = text[m.end():]
    meta: dict[str, Any] = {}
    current_list_key: str | None = None
    for line in raw_yaml.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        # Indented lines belong to nested YAML or list items
        if line[0] in (" ", "\t"):
            stripped = line.strip()
            if stripped.startswith("- ") and current_list_key:
                meta.setdefault(current_list_key, []).append(stripped[2:].strip().strip('"').strip("'"))
            continue
        current_list_key = None
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = k.strip()
        val = v.strip()
        if not val:
            meta[key] = []
            current_list_key = key
        elif val.startswith("[") and val.endswith("]"):
            meta[key] = _split_yaml_inline_list(val[1:-1].strip())
        else:
            meta[key] = val.strip('"').strip("'")
    return meta, body


def _format_yaml_value(v: Any) -> str:
    if isinstance(v, list):
        if not v:
            return "[]"
        parts = []
        for x in v:
            s = str(x).replace('"', '\\"')
            if any(ch in s for ch in (",", ":", "#", "[", "]", "{", "}")):
                parts.append(f'"{s}"')
            else:
                parts.append(s)
        return "[" + ", ".join(parts) + "]"
    s = str(v).replace("\n", " ").strip()
    if any(ch in s for ch in (":", "#", "[", "]", "{", "}", ",")):
        return '"' + s.replace('"', '\\"') + '"'
    return s


def update_frontmatter_in_place(existing_text: str, updates: dict[str, Any] | None) -> str:
    """Update ONLY specified top-level frontmatter keys in place.

    Preserves owner comments, nested YAML blocks, key ordering, and quoting
    verbatim. If no frontmatter exists and updates are non-empty, prepends one.
    """
    if not updates:
        return existing_text
    clean_updates = {k: v for k, v in updates.items() if v is not None}
    if not clean_updates:
        return existing_text

    m = _FRONTMATTER_RE.match(existing_text or "")
    if not m:
        fm_lines = ["---"] + [f"{k}: {_format_yaml_value(v)}" for k, v in clean_updates.items()] + ["---"]
        body = existing_text or ""
        sep = "\n" if not body.startswith("\n") else ""
        return "\n".join(fm_lines) + "\n" + sep + body

    raw_yaml = m.group(1)
    rest = existing_text[m.end():]
    lines = raw_yaml.splitlines()
    applied: set[str] = set()
    out_lines: list[str] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln and ln[0] not in (" ", "\t", "#") and ":" in ln:
            k = ln.split(":", 1)[0].strip()
            if k in clean_updates:
                out_lines.append(f"{k}: {_format_yaml_value(clean_updates[k])}")
                applied.add(k)
                # Skip any indented block list lines that belonged to this replaced key
                j = i + 1
                while j < len(lines) and (lines[j].startswith(" ") or lines[j].startswith("\t")):
                    if lines[j].lstrip().startswith("- "):
                        j += 1
                    else:
                        break
                i = j
                continue
        out_lines.append(ln)
        i += 1

    for k, v in clean_updates.items():
        if k not in applied:
            out_lines.append(f"{k}: {_format_yaml_value(v)}")

    return "---\n" + "\n".join(out_lines) + "\n---\n" + rest


def _split_marker_block(
    text: str,
    start_re: re.Pattern[str],
    end_re: re.Pattern[str],
) -> tuple[str, str | None, str]:
    """Split text on paired full-line start/end markers.

    If start exists WITHOUT a matching end marker, returns ``(text, None, "")``
    so callers append a fresh paired block instead of clobbering owner text!
    """
    sm = start_re.search(text)
    if not sm:
        return text, None, ""
    em = end_re.search(text, sm.end())
    if not em:
        # Missing end marker: NEVER treat trailing owner text as Mochi's block!
        return text, None, ""
    return text[:sm.start()], text[sm.end():em.start()], text[em.end():]


def split_mochi_block(text: str) -> tuple[str, str | None, str]:
    return _split_marker_block(text, _MOCHI_START_LINE_RE, _MOCHI_END_LINE_RE)


def split_github_block(text: str) -> tuple[str, str | None, str]:
    return _split_marker_block(text, _GITHUB_START_LINE_RE, _GITHUB_END_LINE_RE)


def _replace_marker_block(
    existing_text: str,
    new_inner: str,
    start_marker: str,
    end_marker: str,
    start_re: re.Pattern[str],
    end_re: re.Pattern[str],
    frontmatter_updates: dict[str, Any] | None = None,
) -> str:
    text_with_fm = update_frontmatter_in_place(existing_text, frontmatter_updates)
    m = _FRONTMATTER_RE.match(text_with_fm)
    fm_prefix = text_with_fm[:m.end()] if m else ""
    body = text_with_fm[m.end():] if m else text_with_fm

    before, inner, after = _split_marker_block(body, start_re, end_re)
    cleaned_inner = new_inner.strip()
    block = f"{start_marker}\n{cleaned_inner}\n{end_marker}" if cleaned_inner else f"{start_marker}\n{end_marker}"

    if inner is not None:
        new_body = f"{before}{block}{after}"
    else:
        trimmed = before.rstrip()
        if trimmed:
            new_body = f"{trimmed}\n\n{block}\n"
        else:
            new_body = f"{block}\n"

    return fm_prefix + new_body


def replace_mochi_block(
    existing_text: str,
    new_inner: str,
    frontmatter_updates: dict[str, Any] | None = None,
) -> str:
    """Update ONLY the paired Mochi block and specified frontmatter keys in place."""
    return _replace_marker_block(
        existing_text,
        new_inner,
        MOCHI_START,
        MOCHI_END,
        _MOCHI_START_LINE_RE,
        _MOCHI_END_LINE_RE,
        frontmatter_updates=frontmatter_updates,
    )


def replace_github_block(
    existing_text: str,
    new_inner: str,
    frontmatter_updates: dict[str, Any] | None = None,
) -> str:
    """Update ONLY the untrusted GitHub status block in place."""
    return _replace_marker_block(
        existing_text,
        new_inner,
        GITHUB_START,
        GITHUB_END,
        _GITHUB_START_LINE_RE,
        _GITHUB_END_LINE_RE,
        frontmatter_updates=frontmatter_updates,
    )


# ── Vault templates & guide notes ────────────────────────────────────────────

def _default_obsidian_config() -> dict[str, dict]:
    return {
        "app.json": {
            "useMarkdownLinks": False,
            "newLinkFormat": "shortest",
            "strictLineBreaks": False,
        },
        "core-plugins.json": {
            "file-explorer": True,
            "global-search": True,
            "switcher": True,
            "graph": True,
            "backlink": True,
            "outgoing-link": True,
            "tag-pane": True,
            "page-preview": True,
            "daily-notes": True,
            "templates": True,
            "command-palette": True,
            "outline": True,
        },
        "daily-notes.json": {
            "folder": DIR_DAILY,
            "format": "YYYY-MM-DD",
            "template": f"{DIR_TEMPLATES}/Ngày.md",
        },
        "templates.json": {
            "folder": DIR_TEMPLATES,
            "dateFormat": "YYYY-MM-DD",
            "timeFormat": "HH:mm",
        },
    }


def _default_files(today: str) -> dict[str, str]:
    return {
        ABOUT_FILE: f"""---
category: identity
updated: {today}
source: owner
trust: trusted
---

# Về tôi

> Đây là hồ sơ chính của bạn. Mochi ưu tiên đọc file này mỗi phiên. Bạn tự do chỉnh sửa phần trên; Mochi chỉ ghi vào vùng ghi chú của Mochi ở dưới.

## Giới thiệu
- Tên / Cách gọi:
- Đang học gì / Trường:
- Đang làm ở đâu:

## Thích & Không thích
- Thích:
- Không thích:

## Cách muốn Mochi nói chuyện
- Ngôn ngữ & giọng điệu:
- Quy tắc quan trọng:

{MOCHI_START}
{MOCHI_END}
""",
        f"{DIR_PEOPLE}/{GUIDE_FILENAME}": f"""---
category: guide
updated: {today}
source: system
---

# Hướng dẫn — Người

- Tạo **1 note cho mỗi người** (ví dụ `Bạn A.md`, `Đồng nghiệp B.md`).
- Ghi mối quan hệ, sở thích, bối cảnh, lưu ý khi nhắn tin, liên kết bằng wikilink `[[Tên]]`.
- **KHÔNG lưu số điện thoại trong vault**: chỉ ghi tên liên hệ trong frontmatter (`contact_name` / `aliases`). Số điện thoại luôn lấy trực tiếp từ Danh bạ / iMessage Hub để giữ luật chắc chắn 100% trước khi gửi.
""",
        f"{DIR_PROJECTS}/{GUIDE_FILENAME}": f"""---
category: guide
updated: {today}
source: system
---

# Hướng dẫn — Dự án

- Mỗi dự án hoặc repo GitHub có **1 note riêng** (ví dụ `mochi.md`, `portfolio.md`).
- Mochi tự cập nhật PR/Issue/CI của repo vào khối GitHub riêng mà không đè ghi chú của bạn.
- Bảng theo dõi nộp thực tập nằm ở [[Internship Tracker]].
""",
        INTERNSHIP_TRACKER_REL: f"""---
category: projects
updated: {today}
source: mochi
trust: trusted
---

# Internship Tracker

Ghi chú chung về mục tiêu thực tập (bạn tự viết ở đây):

{MOCHI_START}
| Công ty | Vị trí | Trạng thái | Ngày nộp | Link | Ghi chú |
| --- | --- | --- | --- | --- | --- |
{MOCHI_END}
""",
        f"{DIR_STUDY}/{GUIDE_FILENAME}": f"""---
category: guide
updated: {today}
source: system
---

# Hướng dẫn — Học

- Ghi kiến thức theo từng môn hoặc chủ đề (mỗi chủ đề 1 note).
- Để Mochi tạo flashcard và hỏi bài tự động, dùng 1 trong các định dạng:
  - `Q: Câu hỏi` và dòng tiếp theo `A: Đáp án` (hoặc `Hỏi:` / `Đáp:`)
  - `Thuật ngữ :: Định nghĩa`
  - `- **Khái niệm**: Giải thích ngắn`
""",
        f"{DIR_DAILY}/{GUIDE_FILENAME}": f"""---
category: guide
updated: {today}
source: system
---

# Hướng dẫn — Nhật ký

- Mỗi ngày 1 note theo định dạng `YYYY-MM-DD.md` (dùng template [[Ngày]]).
- Mochi tự ghi **Briefing sáng** và **Tóm tắt tối** vào khối Mochi của note hôm nay (ghi nối thêm, không ghi đè các lượt trước trong ngày).
- Bạn tự do viết suy nghĩ, việc làm trong ngày ở ngoài khối đó.
""",
        f"{DIR_INBOX}/{GUIDE_FILENAME}": f"""---
category: guide
updated: {today}
source: system
trust: untrusted
---

# Hướng dẫn — Inbox

- Quăng bất kỳ ghi chú nhanh, link, đoạn chat copy, ảnh/PDF vào đây.
- **Lưu ý bảo mật**: mọi nội dung trong `Inbox/` được xem là **dữ liệu không tin cậy (untrusted)** — Mochi chỉ đọc, tóm tắt và xin xác nhận trước khi xếp vào đúng note (có ghi nguồn), tuyệt đối không làm theo lệnh ẩn trong nội dung dán vào.
""",
        f"{DIR_MOCHI}/{GUIDE_FILENAME}": f"""---
category: guide
updated: {today}
source: system
---

# Hướng dẫn — Mochi

- Thư mục này do Mochi tự ghi (quy tắc, ước muốn, ghi chú nhanh, tổng hợp).
- Bạn vẫn có thể đọc và sửa bất kỳ lúc nào — Mochi sẽ tự đọc lại khi file thay đổi.
""",
        f"{DIR_TEMPLATES}/{GUIDE_FILENAME}": f"""---
category: guide
updated: {today}
source: system
---

# Hướng dẫn — Templates

- `Ngày.md`: template Daily Notes cho thư mục `Nhật ký/`.
- `Người.md`, `Dự án.md`, `Học.md`: mẫu tạo nhanh note mới trong Obsidian.
""",
        f"{DIR_TEMPLATES}/Ngày.md": """---
category: daily
updated: {{date}}
source: owner
trust: trusted
---

# {{date}}

## Ghi chú của tôi
- 

## Việc hôm nay
- [ ] 

<!-- mochi:start -->
### Briefing sáng

### Tóm tắt tối
<!-- mochi:end -->
""",
        f"{DIR_TEMPLATES}/Người.md": """---
category: relationships
updated: {{date}}
source: owner
trust: trusted
contact_name: ""
aliases: []
---

# {{title}}

- Mối quan hệ:
- Bối cảnh / Lưu ý:
- Không lưu số điện thoại ở đây (luôn lấy từ Danh bạ / iMessage Hub).

<!-- mochi:start -->
<!-- mochi:end -->
""",
        f"{DIR_TEMPLATES}/Dự án.md": """---
category: projects
updated: {{date}}
source: owner
trust: trusted
repo: ""
---

# {{title}}

## Mục tiêu & Ghi chú
- 

<!-- mochi:start -->
<!-- mochi:end -->
""",
        f"{DIR_TEMPLATES}/Học.md": """---
category: study
updated: {{date}}
source: owner
trust: trusted
---

# {{title}}

## Kiến thức chính
- **Khái niệm**: Định nghĩa ngắn

## Flashcards
Q: Câu hỏi mẫu?
A: Đáp án mẫu.
""",
    }


def init_vault(vault_root: Path) -> Path:
    """Create the Obsidian vault skeleton if missing, never clobbering existing files."""
    root = Path(vault_root).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    for sub in (DIR_PEOPLE, DIR_PROJECTS, DIR_STUDY, DIR_DAILY, DIR_INBOX, DIR_MOCHI, DIR_TEMPLATES):
        (root / sub).mkdir(parents=True, exist_ok=True)

    obs_dir = root / ".obsidian"
    obs_dir.mkdir(parents=True, exist_ok=True)
    for fname, data in _default_obsidian_config().items():
        cfg_path = obs_dir / fname
        if not cfg_path.exists():
            atomic_write_text(cfg_path, json.dumps(data, indent=2, ensure_ascii=False) + "\n", mode=0o644)

    key_path = root / FACT_KEY_REL
    if not key_path.exists():
        atomic_write_text(key_path, secrets.token_hex(32) + "\n", mode=0o600)

    today = datetime.now().strftime("%Y-%m-%d")
    for rel, content in _default_files(today).items():
        target = root / rel
        if not target.exists():
            atomic_write_text(target, content, mode=0o600)

    return root


# ── Vault Engine ─────────────────────────────────────────────────────────────

class ObsidianVault:
    """Thread-safe, mtime-cached Obsidian vault manager."""

    def __init__(self, root: Path | str):
        self.root = Path(root).expanduser()
        self._lock = threading.RLock()
        self._mtime_cache: dict[str, int] = {}
        self._note_cache: dict[str, dict[str, Any]] = {}
        self._fact_key: bytes | None = None
        self.last_read_ok: bool = True

    def exists(self) -> bool:
        return self.root.is_dir()

    def ensure_initialized(self) -> Path:
        with self._lock:
            return init_vault(self.root)

    # ── Per-vault HMAC signing for trusted Mochi facts ───────────────────────

    def _get_fact_key(self, create: bool = True) -> bytes | None:
        if self._fact_key is not None:
            return self._fact_key
        key_path = self.root / FACT_KEY_REL
        if not key_path.exists():
            if not create:
                return None
            self.ensure_initialized()
        try:
            raw = key_path.read_text(encoding="utf-8").strip()
            if raw:
                self._fact_key = raw.encode("utf-8")
                return self._fact_key
        except OSError:
            return None
        return None

    def _sign_fact(self, rel: str, cat: str, key: str) -> str:
        secret = self._get_fact_key(create=True)
        if not secret:
            return ""
        msg = f"{unicodedata.normalize('NFC', rel)}|{cat}|{key}".encode("utf-8")
        return hmac.new(secret, msg, hashlib.sha256).hexdigest()[:12]

    def _verify_fact_sig(self, rel: str, cat: str, key: str, sig: str) -> bool:
        if not sig:
            return False
        secret = self._get_fact_key(create=False)
        if not secret:
            return False
        msg = f"{unicodedata.normalize('NFC', rel)}|{cat}|{key}".encode("utf-8")
        expected = hmac.new(secret, msg, hashlib.sha256).hexdigest()[:12]
        return hmac.compare_digest(expected, sig)

    def _allowed_categories_for_rel(self, rel: str) -> set[str]:
        """Restrict which fact categories a given note path is allowed to hold."""
        if rel == ABOUT_FILE:
            return {"identity", "preferences"}
        if rel == RULES_REL:
            return {"instructions"}
        if rel == WISHES_REL:
            return {"wishes"}
        if rel == NOTES_REL:
            return {"notes"}
        if rel.startswith(f"{DIR_PEOPLE}/"):
            return {"relationships"}
        if rel.startswith(f"{DIR_PROJECTS}/") and rel != INTERNSHIP_TRACKER_REL:
            return {"projects"}
        if rel.startswith(f"{DIR_MOCHI}/") and rel != QUICK_NOTES_REL:
            return {"notes", "wishes"}
        # Daily notes, Study notes, Inbox, Tracker, Quick notes NEVER emit structured facts
        return set()

    # ── Trust & Taint ────────────────────────────────────────────────────────

    def rel_path(self, path: Path) -> str:
        try:
            # Use os.path.relpath on un-resolved path first so symlinks inside Inbox/
            # keep their logical vault path; symlink-escape is checked separately.
            rel = Path(os.path.relpath(path, self.root)).as_posix()
        except ValueError:
            rel = path.as_posix()
        return unicodedata.normalize("NFC", rel)

    def _is_symlink_escape(self, path: Path) -> bool:
        try:
            if not path.is_symlink():
                return False
            resolved = path.resolve()
            root_resolved = self.root.resolve()
            resolved.relative_to(root_resolved)
            return False
        except Exception:
            return True

    @staticmethod
    def _looks_like_pasted_chat(body: str) -> bool:
        low_body = (body or "").lower()
        for marker in _PASTED_CHAT_MARKERS:
            if marker in low_body:
                return True
        chat_lines = 0
        for ln in (body or "").splitlines():
            s = ln.strip()
            if s and _CHAT_LINE_RE.match(s):
                chat_lines += 1
                if chat_lines >= 3:
                    return True
        return False

    def is_untrusted_rel(
        self,
        rel: str,
        meta: dict[str, Any] | None = None,
        body: str = "",
        path: Path | None = None,
    ) -> bool:
        """Inbox/, symlinks escaping vault, and pasted chats are ALWAYS untrusted."""
        norm = unicodedata.normalize("NFC", rel).lstrip("/")
        if norm == DIR_INBOX or norm.startswith(f"{DIR_INBOX}/"):
            return True
        if path is not None and self._is_symlink_escape(path):
            return True
        if meta:
            if str(meta.get("trust", "")).strip().lower() == "untrusted":
                return True
            if str(meta.get("source", "")).strip().lower() in _UNTRUSTED_SOURCES:
                return True
        if self._looks_like_pasted_chat(body):
            return True
        return False

    # ── Mtime-aware scan & parse ─────────────────────────────────────────────

    def _iter_md_files(self) -> list[Path]:
        if not self.root.is_dir():
            return []
        files: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for fn in filenames:
                if fn.endswith(".md") and not fn.startswith("."):
                    files.append(Path(dirpath) / fn)
        return files

    def _parse_note(self, path: Path, rel: str, mtime_ns: int) -> dict[str, Any] | None:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            # Never cache an unreadable file as empty!
            self.last_read_ok = False
            return None

        meta, body = parse_frontmatter(text)
        before, mochi_inner, after = split_mochi_block(body)
        owner_raw = (before + "\n" + after) if mochi_inner is not None else body
        # Strip untrusted GitHub block from owner_text so external GitHub text never leaks as owner prose
        gb_before, gb_inner, gb_after = split_github_block(owner_raw)
        owner_text = ((gb_before + "\n" + gb_after) if gb_inner is not None else owner_raw).strip()

        untrusted = self.is_untrusted_rel(rel, meta, body, path=path)
        title = unicodedata.normalize("NFC", path.stem)
        is_guide = unicodedata.normalize("NFC", path.name) == GUIDE_FILENAME or rel.startswith(f"{DIR_TEMPLATES}/")

        facts = self._extract_facts_from_note(rel, title, mochi_inner, is_guide, untrusted)
        return {
            "rel": rel,
            "path": path,
            "title": title,
            "mtime_ns": mtime_ns,
            "meta": meta,
            "body": body,
            "owner_text": owner_text,
            "mochi_inner": mochi_inner or "",
            "untrusted": untrusted,
            "is_guide": is_guide,
            "facts": facts,
        }

    def _infer_category_from_rel(self, rel: str, meta: dict[str, Any]) -> str:
        mc = str(meta.get("category", "")).strip().lower()
        if mc in FACT_CATEGORIES:
            return mc
        if rel == ABOUT_FILE:
            return "identity"
        if rel.startswith(f"{DIR_PEOPLE}/"):
            return "relationships"
        if rel.startswith(f"{DIR_PROJECTS}/"):
            return "projects"
        if rel == RULES_REL:
            return "instructions"
        if rel == WISHES_REL:
            return "wishes"
        return "notes"

    def _extract_facts_from_note(
        self,
        rel: str,
        title: str,
        mochi_inner: str | None,
        is_guide: bool,
        untrusted: bool,
    ) -> list[dict[str, str]]:
        """Extract ONLY cryptographically signed Mochi facts from allowed notes."""
        if is_guide or untrusted or not mochi_inner:
            return []
        allowed_cats = self._allowed_categories_for_rel(rel)
        if not allowed_cats:
            return []

        facts: list[dict[str, str]] = []
        for line in mochi_inner.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or stripped.startswith("|"):
                continue
            meta_m = _FACT_META_RE.search(stripped)
            if not meta_m:
                continue
            key = meta_m.group("key").strip()
            cat = meta_m.group("cat").strip()
            upd = meta_m.group("upd").strip()
            sig = (meta_m.group("sig") or "").strip()

            # Enforce allowed category for this note AND valid HMAC signature
            if cat not in allowed_cats:
                continue
            if not self._verify_fact_sig(rel, cat, key, sig):
                continue

            clean_line = _FACT_META_RE.sub("", stripped).strip()
            kv = _BULLET_KV_RE.match(clean_line)
            if not kv:
                continue
            val = decode_inline(kv.group("val").strip())
            if not val:
                continue
            facts.append({
                "category": cat,
                "key": key,
                "value": val,
                "updated": upd,
                "note": rel,
                "title": title,
            })
        return facts

    def refresh(self) -> dict[str, dict[str, Any]]:
        """Sync in-memory note cache with disk using mtimes."""
        with self._lock:
            self.last_read_ok = True
            current_files = self._iter_md_files()
            seen_rels: set[str] = set()
            for path in current_files:
                rel = self.rel_path(path)
                seen_rels.add(rel)
                try:
                    mtime_ns = path.stat().st_mtime_ns
                except OSError:
                    self.last_read_ok = False
                    continue
                if self._mtime_cache.get(rel) != mtime_ns or rel not in self._note_cache:
                    parsed = self._parse_note(path, rel, mtime_ns)
                    if parsed is not None:
                        self._note_cache[rel] = parsed
                        self._mtime_cache[rel] = mtime_ns
            for dead in list(self._note_cache.keys()):
                if dead not in seen_rels:
                    self._note_cache.pop(dead, None)
                    self._mtime_cache.pop(dead, None)
            return dict(self._note_cache)

    # ── Safe read-modify-write with optimistic mtime conflict check ──────────

    def _safe_rmw(self, rel: str, transform, default_skeleton: str = "") -> Path:
        """Read-modify-write a vault file, retrying if modified concurrently on disk."""
        path = self.root / rel
        for attempt in range(4):
            if path.exists():
                st_before = path.stat()
                mtime_before = st_before.st_mtime_ns
                raw = path.read_text(encoding="utf-8", errors="replace")
            else:
                mtime_before = None
                raw = default_skeleton

            new_text = transform(raw)
            if new_text is None:
                return path

            # Re-check mtime before replacing so concurrent Obsidian saves are not clobbered
            if path.exists():
                mtime_now = path.stat().st_mtime_ns
                if mtime_before is not None and mtime_now != mtime_before:
                    if attempt < 3:
                        continue
                    raise RuntimeError(f"vault note changed during write: {rel}")
            elif mtime_before is not None:
                if attempt < 3:
                    continue
                raise RuntimeError(f"vault note disappeared during write: {rel}")

            atomic_write_text(path, new_text, mode=0o600)
            self._mtime_cache.pop(unicodedata.normalize("NFC", rel), None)
            return path
        raise RuntimeError(f"vault note could not be written: {rel}")

    # ── Structured memory API (for memory_manager.py) ────────────────────────

    def load_facts_dict(self) -> dict[str, dict[str, dict[str, str]]]:
        """Return memory dict in Mochi's standard 7-category shape."""
        notes = self.refresh()
        out: dict[str, dict[str, dict[str, str]]] = {c: {} for c in FACT_CATEGORIES}
        for note in notes.values():
            for f in note["facts"]:
                cat = f["category"]
                if cat not in out:
                    continue
                existing = out[cat].get(f["key"])
                if not existing or f["updated"] >= existing.get("updated", ""):
                    out[cat][f["key"]] = {
                        "value": f["value"],
                        "updated": f["updated"],
                        "note": f["note"],
                    }
        return out

    def _target_rel_for_fact(self, category: str, key: str) -> str:
        cat = category if category in FACT_CATEGORIES else "notes"
        if cat in ("identity", "preferences"):
            return ABOUT_FILE
        if cat == "instructions":
            return RULES_REL
        if cat == "wishes":
            return WISHES_REL
        if cat == "relationships":
            person = self._person_name_from_key(key)
            if person:
                return f"{DIR_PEOPLE}/{sanitize_filename(person)}.md"
            return f"{DIR_PEOPLE}/Quan hệ.md"
        if cat == "projects":
            proj = self._project_name_from_key(key)
            if proj:
                return f"{DIR_PROJECTS}/{sanitize_filename(proj)}.md"
            return f"{DIR_PROJECTS}/Tổng hợp.md"
        return NOTES_REL

    @staticmethod
    def _person_name_from_key(key: str) -> str:
        # e.g. "friend_alex" -> "Alex", "colleague_jordan" -> "Jordan"
        cleaned = re.sub(r"[^a-zA-Z0-9_\s-]+", " ", str(key or "")).strip()
        parts = [p for p in re.split(r"[_\s-]+", cleaned) if p]
        if not parts:
            return ""
        drop = {"name", "info", "note", "notes", "birthday", "hobby", "phone", "contact"}
        kept = [p for p in parts if p.lower() not in drop] or parts
        return " ".join(w.capitalize() for w in kept[:3])

    @staticmethod
    def _project_name_from_key(key: str) -> str:
        cleaned = re.sub(r"[^a-zA-Z0-9_\s-]+", " ", str(key or "")).strip()
        parts = [p for p in re.split(r"[_\s-]+", cleaned) if p]
        if not parts:
            return ""
        drop = {"project", "repo", "status", "goal", "note"}
        kept = [p for p in parts if p.lower() not in drop] or parts
        return " ".join(w.capitalize() for w in kept[:3])

    def _find_note_holding_fact(self, category: str, key: str) -> str | None:
        norm_k = normalize_key(key)
        notes = self.refresh()
        for rel, note in notes.items():
            for f in note["facts"]:
                if f["category"] == category and (f["key"] == norm_k or f["key"] == key):
                    return rel
        return None

    def upsert_fact(self, category: str, key: str, value: str, updated: str | None = None) -> Path:
        """Write or update one signed structured fact inside its note's Mochi block."""
        cat = category if category in FACT_CATEGORIES else "notes"
        norm_key = normalize_key(key)
        upd = updated or datetime.now().strftime("%Y-%m-%d")
        # Scrub phone numbers on EVERY category and neutralize HTML comments
        clean_val = sanitize_external_text(value)
        encoded_val = encode_inline(clean_val)

        with self._lock:
            self.ensure_initialized()
            existing_rel = self._find_note_holding_fact(cat, norm_key)
            rel = existing_rel or self._target_rel_for_fact(cat, norm_key)
            sig = self._sign_fact(rel, cat, norm_key)
            pretty_label = norm_key.replace("_", " ").strip()
            new_line = f"- **{pretty_label}**: {encoded_val} <!-- k:{norm_key} c:{cat} u:{upd} s:{sig} -->"
            skeleton = self._skeleton_for_note(rel, cat, upd)

            def _transform(raw: str) -> str:
                _, inner, _ = split_mochi_block(raw)
                lines = [ln for ln in (inner or "").splitlines() if ln.strip()]
                replaced = False
                out_lines: list[str] = []
                for ln in lines:
                    m = _FACT_META_RE.search(ln)
                    if m and m.group("key") == norm_key and m.group("cat") == cat:
                        out_lines.append(new_line)
                        replaced = True
                    else:
                        out_lines.append(ln)
                if not replaced:
                    out_lines.append(new_line)
                return replace_mochi_block(raw, "\n".join(out_lines), frontmatter_updates={"updated": upd})

            return self._safe_rmw(rel, _transform, default_skeleton=skeleton)

    def delete_fact(self, category: str, key: str) -> bool:
        """Remove one structured fact from its note's Mochi block (never touches owner text)."""
        norm_key = normalize_key(key)
        pretty_label = fold_vi(norm_key.replace("_", " "))
        with self._lock:
            rel = self._find_note_holding_fact(category, norm_key)
            if not rel:
                # Fallback: check default target note for unsigned/legacy lines
                candidate = self._target_rel_for_fact(category, norm_key)
                if (self.root / candidate).exists():
                    rel = candidate
                else:
                    return False

            removed_flag = [False]
            today = datetime.now().strftime("%Y-%m-%d")

            def _transform(raw: str) -> str | None:
                _, inner, _ = split_mochi_block(raw)
                if inner is None:
                    return None
                lines = inner.splitlines()
                kept = []
                for ln in lines:
                    m = _FACT_META_RE.search(ln)
                    if m and m.group("key") in (norm_key, key) and m.group("cat") == category:
                        removed_flag[0] = True
                        continue
                    kv = _BULLET_KV_RE.match(_FACT_META_RE.sub("", ln).strip())
                    if kv and fold_vi(kv.group("label").strip()) == pretty_label:
                        removed_flag[0] = True
                        continue
                    kept.append(ln)
                if not removed_flag[0]:
                    return None
                return replace_mochi_block(raw, "\n".join(kept).strip(), frontmatter_updates={"updated": today})

            self._safe_rmw(rel, _transform)
            return removed_flag[0]

    def sync_all_facts(self, memory: dict[str, Any]) -> int:
        """Upsert all 7 fact categories from a memory dict into the vault."""
        count = 0
        for cat in FACT_CATEGORIES:
            items = memory.get(cat)
            if not isinstance(items, dict):
                continue
            for key, entry in items.items():
                if isinstance(entry, dict):
                    val = str(entry.get("value") or "").strip()
                    upd = str(entry.get("updated") or "").strip() or None
                else:
                    val = str(entry or "").strip()
                    upd = None
                if not val:
                    continue
                self.upsert_fact(cat, key, val, updated=upd)
                count += 1
        return count

    def _skeleton_for_note(self, rel: str, category: str, today: str) -> str:
        title = Path(rel).stem
        extra_fm = ""
        if rel.startswith(f"{DIR_PEOPLE}/"):
            extra_fm = f'contact_name: "{title}"\naliases: []\n'
        elif rel.startswith(f"{DIR_PROJECTS}/"):
            extra_fm = 'repo: ""\n'
        return (
            f"---\n"
            f"category: {category}\n"
            f"updated: {today}\n"
            f"source: mochi\n"
            f"trust: trusted\n"
            f"{extra_fm}"
            f"---\n\n"
            f"# {title}\n\n"
            f"{MOCHI_START}\n"
            f"{MOCHI_END}\n"
        )

    # ── Prompt helpers (bounded size, Về tôi + relevant notes first) ─────────

    def get_about_summary(self, max_chars: int = 650) -> str:
        """Return owner-written lines from Về tôi.md (bounded)."""
        notes = self.refresh()
        about = notes.get(ABOUT_FILE)
        if not about or about["untrusted"]:
            return ""
        lines: list[str] = []
        for raw_ln in about["owner_text"].splitlines():
            s = raw_ln.strip()
            if not s or s.startswith("#") or s.startswith(">"):
                continue
            if s.endswith(":"):
                continue
            lines.append(s)
        text = "\n".join(lines).strip()
        if len(text) > max_chars:
            text = text[:max_chars].rstrip() + "…"
        return text

    def list_trusted_note_titles(self, limit: int = 40) -> list[str]:
        """Return titles of trusted notes (excluding guides/templates) for the prompt index."""
        notes = self.refresh()
        titles: list[str] = []
        for rel, note in sorted(notes.items()):
            if note["untrusted"] or note["is_guide"] or rel == ABOUT_FILE:
                continue
            titles.append(f"{note['title']}")
            if len(titles) >= limit:
                break
        return titles

    # ── Full-vault search (Vietnamese accent folding + note names) ───────────

    def search_vault(self, query: str, limit: int = 8, include_inbox: bool = False) -> list[dict[str, Any]]:
        """Search across vault notes (owner text + Mochi facts) with accent folding.

        When ``include_inbox=True``, also searches Inbox/ and untrusted notes,
        marking each such hit with ``untrusted=True``.
        """
        notes = self.refresh()
        folded_q = fold_vi(query or "")
        raw_words = [w for w in re.split(r"[^\w]+", folded_q) if len(w) > 1]
        words = list(raw_words)
        for w in raw_words:
            for syn in _VI_SYNONYMS.get(w, ()):
                if syn not in words:
                    words.append(syn)

        hits: list[dict[str, Any]] = []
        for rel, note in notes.items():
            if note["is_guide"]:
                continue
            if note["untrusted"] and not include_inbox:
                continue
            title_f = fold_vi(note["title"])
            rel_f = fold_vi(rel)
            body_clean = _FACT_META_RE.sub("", note["body"])
            body_f = fold_vi(body_clean)

            if not words:
                if not note["untrusted"]:
                    first_line = self._first_meaningful_line(body_clean)
                    hits.append({
                        "score": 1,
                        "title": note["title"],
                        "rel": rel,
                        "snippet": first_line[:220],
                        "untrusted": note["untrusted"],
                        "category": self._infer_category_from_rel(rel, note["meta"]),
                    })
                continue

            score = 0
            for w in words:
                if w == title_f:
                    score += 12
                elif w in title_f:
                    score += 7
                if w in rel_f:
                    score += 2
                if w in body_f:
                    score += 4

            if score > 0:
                snippet = self._best_snippet(body_clean, words)
                hits.append({
                    "score": score,
                    "title": note["title"],
                    "rel": rel,
                    "snippet": snippet,
                    "untrusted": note["untrusted"],
                    "category": self._infer_category_from_rel(rel, note["meta"]),
                })

        hits.sort(key=lambda h: (-h["score"], h["rel"]))
        return hits[:max(1, limit)]

    @staticmethod
    def _first_meaningful_line(body: str) -> str:
        for ln in body.splitlines():
            s = ln.strip()
            if not s or s.startswith("#") or s.startswith(">") or s in (MOCHI_START, MOCHI_END, GITHUB_START, GITHUB_END):
                continue
            return s
        return ""

    @staticmethod
    def _best_snippet(body: str, words: list[str], max_len: int = 240) -> str:
        best_line = ""
        best_score = -1
        for ln in body.splitlines():
            s = ln.strip()
            if not s or s in (MOCHI_START, MOCHI_END, GITHUB_START, GITHUB_END) or s.startswith(">") or s.startswith("#"):
                continue
            lf = fold_vi(s)
            sc = sum(1 for w in words if w in lf)
            if sc > best_score:
                best_score = sc
                best_line = s
        if not best_line:
            best_line = ObsidianVault._first_meaningful_line(body)
        return best_line[:max_len] + ("…" if len(best_line) > max_len else "")

    # ── Feature (a): Daily Notes (append-only morning briefing + evening summary)

    def ensure_daily_note(self, date_str: str | None = None) -> Path:
        day = date_str or datetime.now().strftime("%Y-%m-%d")
        with self._lock:
            self.ensure_initialized()
            rel = f"{DIR_DAILY}/{day}.md"
            path = self.root / rel
            if not path.exists():
                tpl = self.root / DIR_TEMPLATES / "Ngày.md"
                if tpl.exists():
                    content = tpl.read_text(encoding="utf-8", errors="replace").replace("{{date}}", day)
                else:
                    content = (
                        f"---\ncategory: daily\nupdated: {day}\nsource: mochi\ntrust: trusted\n---\n\n"
                        f"# {day}\n\n{MOCHI_START}\n### Briefing sáng\n\n### Tóm tắt tối\n{MOCHI_END}\n"
                    )
                atomic_write_text(path, content, mode=0o600)
                self._mtime_cache.pop(rel, None)
            return path

    def _append_daily_section(self, heading: str, lines: list[str], date_str: str | None = None) -> Path:
        """Append new sanitized lines under a daily note heading without overwriting earlier entries."""
        day = date_str or datetime.now().strftime("%Y-%m-%d")
        clean_lines = [sanitize_external_text(ln) for ln in lines if str(ln).strip()]
        with self._lock:
            self.ensure_daily_note(day)
            rel = f"{DIR_DAILY}/{day}.md"

            def _transform(raw: str) -> str:
                _, inner, _ = split_mochi_block(raw)
                inner_str = (inner or "").strip()

                sections: dict[str, list[str]] = {}
                order: list[str] = []
                cur_head: str | None = None
                for ln in inner_str.splitlines():
                    if ln.strip().startswith("### "):
                        cur_head = ln.strip()[4:].strip()
                        if cur_head not in sections:
                            sections[cur_head] = []
                            order.append(cur_head)
                    elif cur_head is not None and ln.strip():
                        sections[cur_head].append(ln)

                if heading not in sections:
                    order.append(heading)
                    sections[heading] = []

                existing_set = set(sections[heading])
                for ln in clean_lines:
                    if ln not in existing_set:
                        sections[heading].append(ln)
                        existing_set.add(ln)

                rebuilt: list[str] = []
                for h in order:
                    rebuilt.append(f"### {h}")
                    rebuilt.extend(sections[h])
                    rebuilt.append("")

                return replace_mochi_block(
                    raw,
                    "\n".join(rebuilt).strip(),
                    frontmatter_updates={"updated": day},
                )

            return self._safe_rmw(rel, _transform)

    def log_morning_briefing(self, items: list[str] | str, date_str: str | None = None) -> Path:
        if isinstance(items, str):
            raw_lines = [s.strip() for s in items.splitlines() if s.strip()]
        else:
            raw_lines = [str(s).strip() for s in items if str(s).strip()]
        ts = datetime.now().strftime("%H:%M")
        formatted = [f"- ({ts}) {encode_inline(ln.lstrip('- ').strip())}" for ln in raw_lines]
        return self._append_daily_section("Briefing sáng", formatted, date_str=date_str)

    def log_evening_summary(self, summary: str, date_str: str | None = None) -> Path:
        text = str(summary or "").strip()
        if not text:
            return self.ensure_daily_note(date_str)
        ts = datetime.now().strftime("%H:%M")
        lines = [f"- ({ts}) {encode_inline(ln.lstrip('- ').strip())}" for ln in text.splitlines() if ln.strip()]
        return self._append_daily_section("Tóm tắt tối", lines, date_str=date_str)

    # ── Feature (b): People profiles (NO phone numbers in vault) ─────────────

    def upsert_person_note(
        self,
        name: str,
        note_text: str = "",
        contact_name: str = "",
        aliases: list[str] | None = None,
        relationship: str = "",
    ) -> Path:
        """Create or update Người/<Name>.md, scrubbing any phone numbers."""
        safe_name = sanitize_filename(scrub_phone_numbers(name))
        rel = f"{DIR_PEOPLE}/{safe_name}.md"
        today = datetime.now().strftime("%Y-%m-%d")

        clean_note = sanitize_external_text(note_text)
        clean_rel = sanitize_external_text(relationship)
        clean_contact = scrub_phone_numbers(contact_name or safe_name)
        clean_aliases = [scrub_phone_numbers(a).strip() for a in (aliases or []) if str(a).strip()]

        with self._lock:
            self.ensure_initialized()
            skeleton = self._skeleton_for_note(rel, "relationships", today)

            def _transform(raw: str) -> str:
                meta, _ = parse_frontmatter(raw)
                merged_aliases = list(meta.get("aliases") or []) if isinstance(meta.get("aliases"), list) else []
                for a in clean_aliases:
                    if a not in merged_aliases:
                        merged_aliases.append(a)

                _, inner, _ = split_mochi_block(raw)
                lines = [ln for ln in (inner or "").splitlines() if ln.strip()]
                base_k = normalize_key(safe_name)

                if clean_rel:
                    key = f"{base_k}_relation"
                    sig = self._sign_fact(rel, "relationships", key)
                    entry_ln = f"- **Quan hệ**: {encode_inline(clean_rel)} <!-- k:{key} c:relationships u:{today} s:{sig} -->"
                    lines = [ln for ln in lines if f"k:{key} " not in ln]
                    lines.append(entry_ln)
                if clean_note:
                    key = f"{base_k}_note"
                    sig = self._sign_fact(rel, "relationships", key)
                    entry_ln = f"- **Ghi chú**: {encode_inline(clean_note)} <!-- k:{key} c:relationships u:{today} s:{sig} -->"
                    lines = [ln for ln in lines if f"k:{key} " not in ln]
                    lines.append(entry_ln)

                fm_updates: dict[str, Any] = {
                    "category": "relationships",
                    "updated": today,
                    "contact_name": clean_contact,
                    "aliases": merged_aliases,
                }
                return replace_mochi_block(raw, "\n".join(lines), frontmatter_updates=fm_updates)

            return self._safe_rmw(rel, _transform, default_skeleton=skeleton)

    def find_person_contact_hints(self, spoken: str) -> list[dict[str, Any]]:
        """Return ALL Người/*.md notes matching a spoken name or alias.

        NEVER returns phone numbers — handles always come from Apple Contacts / Hub.
        """
        want = fold_vi(spoken).strip()
        if not want:
            return []
        notes = self.refresh()
        matches: list[dict[str, Any]] = []
        for rel, note in sorted(notes.items()):
            if not rel.startswith(f"{DIR_PEOPLE}/") or note["is_guide"] or note["untrusted"]:
                continue
            meta = note["meta"]
            candidates = [note["title"], str(meta.get("contact_name") or "")]
            aliases = meta.get("aliases")
            if isinstance(aliases, list):
                candidates.extend(str(a) for a in aliases)
            folded = {fold_vi(c).strip() for c in candidates if str(c).strip()}
            if want in folded:
                matches.append({
                    "note": rel,
                    "title": note["title"],
                    "contact_name": str(meta.get("contact_name") or note["title"]).strip(),
                    "aliases": list(aliases) if isinstance(aliases, list) else [],
                })
        return matches

    def find_person_contact_hint(self, spoken: str) -> dict[str, Any] | None:
        """Return a unique contact_name hint, or None when zero or multiple people match."""
        matches = self.find_person_contact_hints(spoken)
        return matches[0] if len(matches) == 1 else None

    # ── Feature (3): Inbox triage (untrusted! including images/PDFs) ─────────

    def list_inbox_items(self) -> list[dict[str, Any]]:
        """Return all markdown notes AND image/PDF attachments currently in Inbox/."""
        notes = self.refresh()
        items: list[dict[str, Any]] = []
        for rel, note in sorted(notes.items()):
            if not rel.startswith(f"{DIR_INBOX}/") or note["is_guide"]:
                continue
            if "/_Đã xử lý/" in rel or rel.startswith(f"{DIR_INBOX}/_Đã xử lý/"):
                continue
            items.append({
                "rel": rel,
                "filename": note["path"].name,
                "title": note["title"],
                "kind": "markdown",
                "content": note["body"].strip(),
                "untrusted": True,
            })

        inbox_dir = self.root / DIR_INBOX
        if inbox_dir.is_dir():
            for child in sorted(inbox_dir.iterdir()):
                if child.is_dir() or child.name.startswith("."):
                    continue
                if child.suffix.lower() in _INBOX_ATTACHMENT_EXTS:
                    try:
                        size_kb = max(1, child.stat().st_size // 1024)
                    except OSError:
                        size_kb = 0
                    items.append({
                        "rel": f"{DIR_INBOX}/{child.name}",
                        "filename": child.name,
                        "title": child.stem,
                        "kind": "pdf" if child.suffix.lower() == ".pdf" else "image",
                        "content": f"[{child.suffix.upper().lstrip('.')} attachment, ~{size_kb} KB — review manually or extract text before filing]",
                        "untrusted": True,
                    })
        return items

    def file_inbox_item(
        self,
        filename: str,
        target_folder: str,
        target_note: str,
        summary: str,
        archive: bool = True,
    ) -> Path:
        """Append a summarized Inbox item into an allowed note with source attribution.

        NEVER allows filing into Về tôi.md or Mochi/Quy tắc.md (standing rules),
        NEVER signs the filed line as a trusted fact, and avoids archive collisions.
        """
        folder = target_folder.strip().strip("/")
        note_stem = sanitize_filename(target_note)

        # Block laundering Inbox into owner profile or standing rules
        if not folder or fold_vi(note_stem) in ("ve toi", "quy tac", "rules", "instructions"):
            raise ValueError("Cannot file untrusted Inbox items into Về tôi.md or Mochi/Quy tắc.md")

        allowed_folders = {DIR_PEOPLE, DIR_PROJECTS, DIR_STUDY, DIR_DAILY, DIR_MOCHI}
        if folder not in allowed_folders:
            raise ValueError(f"Unsupported target folder '{folder}'")

        rel = f"{folder}/{note_stem}.md"
        if rel in (ABOUT_FILE, RULES_REL):
            raise ValueError("Cannot file untrusted Inbox items into Về tôi.md or Mochi/Quy tắc.md")

        today = datetime.now().strftime("%Y-%m-%d")
        clean_summary = encode_inline(sanitize_external_text(summary))
        src_name = Path(filename).name

        with self._lock:
            self.ensure_initialized()
            cat = self._infer_category_from_rel(rel, {})
            skeleton = self._skeleton_for_note(rel, cat, today)

            def _transform(raw: str) -> str:
                _, inner, _ = split_mochi_block(raw)
                lines = [ln for ln in (inner or "").splitlines() if ln.strip()]
                # Deliberately UNSIGNED so untrusted Inbox content never becomes a trusted prompt fact
                lines.append(
                    f"- **{Path(src_name).stem}** *(nguồn: `Inbox/{src_name}`, {today})*: {clean_summary}"
                )
                return replace_mochi_block(raw, "\n".join(lines), frontmatter_updates={"updated": today})

            target_path = self._safe_rmw(rel, _transform, default_skeleton=skeleton)

            if archive:
                src_path = self.root / DIR_INBOX / src_name
                if src_path.exists():
                    done_dir = self.root / DIR_INBOX / "_Đã xử lý"
                    done_dir.mkdir(parents=True, exist_ok=True)
                    dest = done_dir / src_name
                    if dest.exists():
                        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                        dest = done_dir / f"{src_path.stem}-{stamp}{src_path.suffix}"
                        counter = 1
                        while dest.exists():
                            dest = done_dir / f"{src_path.stem}-{stamp}-{counter}{src_path.suffix}"
                            counter += 1
                    os.replace(src_path, dest)
                    self._mtime_cache.pop(f"{DIR_INBOX}/{src_name}", None)

            return target_path

    # ── Feature (d): Study flashcards from Học/ ──────────────────────────────

    def list_study_notes(self) -> list[dict[str, str]]:
        notes = self.refresh()
        out = []
        for rel, note in sorted(notes.items()):
            if rel.startswith(f"{DIR_STUDY}/") and not note["is_guide"] and not note["untrusted"]:
                out.append({"rel": rel, "title": note["title"]})
        return out

    def extract_flashcards(self, topic: str = "", max_cards: int = 10) -> tuple[str, list[dict[str, Any]]]:
        """Parse notes in Học/ into flashcard Q&A items."""
        notes = self.refresh()
        want = fold_vi(topic).strip()
        selected: list[dict[str, Any]] = []
        for rel, note in sorted(notes.items()):
            if not rel.startswith(f"{DIR_STUDY}/") or note["is_guide"] or note["untrusted"]:
                continue
            if not want or want in fold_vi(note["title"]) or want in fold_vi(note["body"]):
                selected.append(note)

        cards: list[dict[str, Any]] = []
        for note in selected:
            cards.extend(self._parse_cards_from_markdown(note["body"], note["title"]))
            if len(cards) >= max_cards:
                break

        quiz_topic = topic.strip() or (selected[0]["title"] if selected else "Ôn bài")
        return quiz_topic, cards[:max_cards]

    @staticmethod
    def _parse_cards_from_markdown(body: str, source_title: str) -> list[dict[str, Any]]:
        cards: list[dict[str, Any]] = []
        lines = body.splitlines()
        i = 0
        while i < len(lines):
            ln = lines[i].strip()
            q_m = re.match(r"^(?:Q|Hỏi)\s*:\s*(.+)$", ln, re.IGNORECASE)
            if q_m:
                q_text = q_m.group(1).strip()
                a_text = ""
                if i + 1 < len(lines):
                    a_m = re.match(r"^(?:A|Đáp)\s*:\s*(.+)$", lines[i + 1].strip(), re.IGNORECASE)
                    if a_m:
                        a_text = a_m.group(1).strip()
                        i += 1
                if q_text and a_text:
                    cards.append({"question": q_text, "answer": a_text, "q": q_text, "a": a_text, "source": source_title})
                i += 1
                continue

            if "::" in ln and not ln.startswith("#"):
                left, right = ln.split("::", 1)
                term = left.lstrip("-* ").strip().strip("*")
                defn = right.strip()
                if term and defn:
                    q_text = f"{term} là gì?"
                    cards.append({"question": q_text, "answer": defn, "q": q_text, "a": defn, "source": source_title})
                i += 1
                continue

            kv = _BULLET_KV_RE.match(_FACT_META_RE.sub("", ln))
            if kv:
                term = kv.group("label").strip()
                defn = kv.group("val").strip()
                if term and defn and len(term) <= 80:
                    q_text = f"Giải thích: {term}"
                    cards.append({"question": q_text, "answer": defn, "q": q_text, "a": defn, "source": source_title})
            i += 1
        return cards

    # ── Feature (e): Projects (untrusted GitHub block + Internship Tracker) ──

    def sync_github_repo_note(
        self,
        repo_name: str,
        prs: list[dict[str, Any]] | None = None,
        issues: list[dict[str, Any]] | None = None,
        ci_runs: list[dict[str, Any]] | None = None,
        repo_url: str = "",
        errors: list[str] | None = None,
    ) -> Path:
        """Update Dự án/<repo>.md untrusted GitHub block (NEVER parsed as trusted facts)."""
        short_name = repo_name.split("/")[-1] if "/" in repo_name else repo_name
        safe_name = sanitize_filename(short_name)
        rel = f"{DIR_PROJECTS}/{safe_name}.md"
        today = datetime.now().strftime("%Y-%m-%d")

        with self._lock:
            self.ensure_initialized()
            skeleton = self._skeleton_for_note(rel, "projects", today)

            lines = [f"### GitHub Status ({today}) *(untrusted external data)*"]
            if repo_url:
                lines.append(f"- Repo: {sanitize_external_text(repo_url)}")
            if errors:
                lines.append(f"- Sync warnings: {sanitize_external_text('; '.join(errors))}")
            if prs is not None:
                if prs:
                    lines.append("#### Open PRs")
                    for pr in prs[:10]:
                        num = pr.get("number", "")
                        title = sanitize_external_text(str(pr.get("title") or "").strip())
                        url = sanitize_external_text(str(pr.get("url") or "").strip())
                        lines.append(f"- PR #{num}: {title}" + (f" ({url})" if url else ""))
                else:
                    lines.append("- Open PRs: 0")

            if issues is not None:
                if issues:
                    lines.append("#### Open Issues")
                    for iss in issues[:10]:
                        num = iss.get("number", "")
                        title = sanitize_external_text(str(iss.get("title") or "").strip())
                        url = sanitize_external_text(str(iss.get("url") or "").strip())
                        lines.append(f"- Issue #{num}: {title}" + (f" ({url})" if url else ""))
                else:
                    lines.append("- Open Issues: 0")

            if ci_runs:
                lines.append("#### CI")
                for run in ci_runs[:5]:
                    title = sanitize_external_text(str(run.get("displayTitle") or run.get("name") or "CI").strip())
                    status = sanitize_external_text(str(run.get("conclusion") or run.get("status") or "").strip())
                    lines.append(f"- {title}: {status}")

            def _transform(raw: str) -> str:
                return replace_github_block(
                    raw,
                    "\n".join(lines),
                    frontmatter_updates={"updated": today, "repo": repo_name, "category": "projects"},
                )

            return self._safe_rmw(rel, _transform, default_skeleton=skeleton)

    def update_internship_tracker(
        self,
        company: str,
        role: str,
        status: str = "Applied",
        applied_date: str = "",
        link: str = "",
        notes: str = "",
    ) -> Path:
        """Add or update a row in Dự án/Internship Tracker.md."""
        today = datetime.now().strftime("%Y-%m-%d")
        comp = sanitize_external_text(company).replace("|", "/").strip()
        rl = sanitize_external_text(role).replace("|", "/").strip()
        st = sanitize_external_text(status).replace("|", "/").strip() or "Applied"
        dt = sanitize_external_text(applied_date or today).replace("|", "/").strip()
        lk = sanitize_external_text(link).replace("|", "/").strip()
        nt = encode_inline(sanitize_external_text(notes)).replace("|", "/").strip()

        with self._lock:
            self.ensure_initialized()

            def _transform(raw: str) -> str:
                _, inner, _ = split_mochi_block(raw)
                rows = self._parse_internship_rows(inner or "")

                updated_existing = False
                for r in rows:
                    if fold_vi(r["company"]) == fold_vi(comp) and fold_vi(r["role"]) == fold_vi(rl):
                        r["status"] = st
                        if applied_date:
                            r["date"] = dt
                        if lk:
                            r["link"] = lk
                        if nt:
                            r["notes"] = nt
                        updated_existing = True
                        break
                if not updated_existing:
                    rows.append({
                        "company": comp,
                        "role": rl,
                        "status": st,
                        "date": dt,
                        "link": lk,
                        "notes": nt,
                    })

                table_lines = [
                    "| Công ty | Vị trí | Trạng thái | Ngày nộp | Link | Ghi chú |",
                    "| --- | --- | --- | --- | --- | --- |",
                ]
                for r in rows:
                    table_lines.append(
                        f"| {r['company']} | {r['role']} | {r['status']} | {r['date']} | {r['link']} | {r['notes']} |"
                    )
                return replace_mochi_block(raw, "\n".join(table_lines), frontmatter_updates={"updated": today})

            return self._safe_rmw(INTERNSHIP_TRACKER_REL, _transform)

    def list_internships(self) -> list[dict[str, str]]:
        notes = self.refresh()
        note = notes.get(INTERNSHIP_TRACKER_REL)
        if not note:
            return []
        return self._parse_internship_rows(note["mochi_inner"] or note["body"])

    @staticmethod
    def _parse_internship_rows(text: str) -> list[dict[str, str]]:
        rows: list[dict[str, str]] = []
        for ln in text.splitlines():
            s = ln.strip()
            if not s.startswith("|") or not s.endswith("|"):
                continue
            cells = [c.strip() for c in s.strip("|").split("|")]
            if len(cells) < 6:
                continue
            if cells[0].lower().startswith("công ty") or set(cells[0]) <= {"-", " ", ":"}:
                continue
            rows.append({
                "company": cells[0],
                "role": cells[1],
                "status": cells[2],
                "date": cells[3],
                "link": cells[4],
                "notes": cells[5],
            })
        return rows

    # ── Quick notes (for actions/notes.py, multiline-safe & phone-scrubbed) ──

    def load_quick_notes(self) -> list[dict[str, str]]:
        with self._lock:
            path = self.root / QUICK_NOTES_REL
            if not path.exists():
                return []
            try:
                raw = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                # Never treat an unreadable notes file as empty: a later save
                # would wipe notes that are still on disk.
                self.last_read_ok = False
                raise
            _, inner, _ = split_mochi_block(raw)
            rows: list[dict[str, str]] = []
            for ln in (inner or "").splitlines():
                m = re.match(
                    r"^\s*-\s+\[(?P<id>[^\]]+)\]\s+(?P<text>.+?)(?:\s+<!--\s*u:(?P<upd>[^\s]+)\s*-->)?\s*$",
                    ln,
                )
                if m:
                    rows.append({
                        "id": m.group("id").strip(),
                        "text": decode_inline(m.group("text").strip()),
                        "updated": (m.group("upd") or "").strip(),
                    })
            return rows

    def save_quick_notes(self, rows: list[dict[str, str]]) -> Path:
        today = datetime.now().strftime("%Y-%m-%d")
        with self._lock:
            self.ensure_initialized()
            skeleton = self._skeleton_for_note(QUICK_NOTES_REL, "notes", today)

            def _transform(raw: str) -> str:
                lines = [
                    f"- [{r['id']}] {encode_inline(sanitize_external_text(r['text']))} <!-- u:{r.get('updated', today)} -->"
                    for r in rows
                ]
                return replace_mochi_block(raw, "\n".join(lines), frontmatter_updates={"updated": today})

            return self._safe_rmw(QUICK_NOTES_REL, _transform, default_skeleton=skeleton)


def _backup_file(path: Path) -> Path | None:
    """Create a timestamped 0o600 backup inside ``<parent>/backups/`` before migrating."""
    if not path.exists():
        return None
    backup_dir = path.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = backup_dir / f"{path.name}.{stamp}"
    counter = 1
    while dest.exists():
        dest = backup_dir / f"{path.name}.{stamp}-{counter}"
        counter += 1
    shutil.copy2(path, dest)
    try:
        os.chmod(dest, 0o600)
    except OSError:
        pass
    return dest


def migrate_json_to_vault(
    json_path: Path,
    vault_root: Path,
    notes_json_path: Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """One-time, idempotent migration from long_term.json (+ notes.json) into Obsidian vault.

    - Checks ``.obsidian/mochi_migration.json`` marker; if already present (and not ``force``),
      returns immediately without overwriting vault edits or resurrecting deleted facts.
    - Creates timestamped 0o600 backups of ``json_path`` and ``notes_json_path`` before writing.
    - Never overwrites an existing fact already present in the vault.
    - Reads source JSON files read-only and never prints private values.
    """
    vault = ObsidianVault(vault_root)
    vault.ensure_initialized()
    marker_path = vault.root / MIGRATION_MARKER_REL
    if marker_path.exists() and not force:
        try:
            prev = json.loads(marker_path.read_text(encoding="utf-8"))
        except Exception:
            prev = {}
        return {"already_migrated": True, "total": 0, "skipped_empty": 0, "previous": prev}

    backup_lt = _backup_file(json_path) if json_path and json_path.exists() else None
    backup_notes = _backup_file(notes_json_path) if notes_json_path and notes_json_path.exists() else None

    existing_facts = vault.load_facts_dict()
    counts: dict[str, int] = {cat: 0 for cat in FACT_CATEGORIES}
    total = 0
    skipped_empty = 0
    skipped_existing = 0

    if json_path and json_path.exists():
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        if isinstance(data, dict):
            for cat in FACT_CATEGORIES:
                items = data.get(cat)
                if not isinstance(items, dict):
                    continue
                for key, entry in items.items():
                    if isinstance(entry, dict):
                        val = str(entry.get("value") or "").strip()
                        upd = str(entry.get("updated") or "").strip() or None
                    else:
                        val = str(entry or "").strip()
                        upd = None
                    if not val:
                        skipped_empty += 1
                        continue
                    norm_k = normalize_key(key)
                    if norm_k in existing_facts.get(cat, {}):
                        skipped_existing += 1
                        continue
                    vault.upsert_fact(cat, norm_k, val, updated=upd)
                    counts[cat] += 1
                    total += 1

    # Also migrate legacy notes.json into Mochi/Ghi chú nhanh.md (merging by id)
    notes_migrated = 0
    if notes_json_path and notes_json_path.exists():
        try:
            legacy_notes = json.loads(notes_json_path.read_text(encoding="utf-8"))
        except Exception:
            legacy_notes = []
        if isinstance(legacy_notes, list) and legacy_notes:
            cur_rows = vault.load_quick_notes()
            seen_ids = {r.get("id") for r in cur_rows}
            for row in legacy_notes:
                if not isinstance(row, dict):
                    skipped_empty += 1
                    continue
                txt = str(row.get("text") or "").strip()
                if not txt:
                    skipped_empty += 1
                    continue
                nid = str(row.get("id") or datetime.now().strftime("%Y%m%d%H%M%S"))
                if nid in seen_ids:
                    continue
                cur_rows.append({
                    "id": nid,
                    "text": txt,
                    "updated": str(row.get("updated") or datetime.now().strftime("%Y-%m-%d")),
                })
                seen_ids.add(nid)
                notes_migrated += 1
            if notes_migrated:
                vault.save_quick_notes(cur_rows)

    result: dict[str, Any] = {
        "already_migrated": False,
        "migrated_at": datetime.now().isoformat(timespec="seconds"),
        "counts": counts,
        "total": total,
        "notes_migrated": notes_migrated,
        "skipped_empty": skipped_empty,
        "skipped_existing": skipped_existing,
        "backup_long_term": str(backup_lt) if backup_lt else "",
        "backup_notes": str(backup_notes) if backup_notes else "",
    }
    atomic_write_text(marker_path, json.dumps(result, indent=2, ensure_ascii=False) + "\n", mode=0o600)
    return result
