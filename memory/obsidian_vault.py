"""Obsidian vault backend for Mochi's long-term memory.

Design principles:
- Vault markdown files are the source of truth for long-term facts.
- Atomic writes (0o600 temp file + os.replace) under a re-entrant lock.
- Mochi NEVER overwrites owner-authored text: Mochi only edits inside
  ``<!-- mochi:start --> ... <!-- mochi:end -->`` blocks (or appends one).
- Live mtime tracking: manual edits in Obsidian are automatically picked up.
- Trust boundary: owner-written profile notes (Về tôi, Người, Dự án, Học,
  Nhật ký, Mochi) are trusted; Inbox/ and pasted chat blocks are untrusted
  and taint the current turn via ``core.secguard``.
- Phone numbers are NEVER stored in ``Người/`` notes; contacts link by name
  and aliases to Apple Contacts / iMessage Hub.
"""
from __future__ import annotations

import json
import os
import re
import threading
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any

MOCHI_START = "<!-- mochi:start -->"
MOCHI_END = "<!-- mochi:end -->"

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
GUIDE_FILENAME = "_Hướng dẫn.md"

_FACT_META_RE = re.compile(
    r"<!--\s*k:(?P<key>[^\s]+)\s+c:(?P<cat>[a-z_]+)\s+u:(?P<upd>[^\s]+)\s*-->"
)
_BULLET_KV_RE = re.compile(r"^\s*[-*]\s+\*\*(?P<label>[^*]+)\*\*\s*:\s*(?P<val>.+?)\s*$")
_PLAIN_KV_RE = re.compile(r"^\s*[-*]\s+(?P<label>[^:]{1,48})\s*:\s*(?P<val>.+?)\s*$")
_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.DOTALL)

# Phone number detector: international (+1..., +84...), US (xxx) xxx-xxxx,
# VN 09x/03x/07x/08x, or dashed/spaced 9-15 digit phone sequences.
_PHONE_RE = re.compile(
    r"(?<!\w)(?:"
    r"\+\d{1,3}[\s.\-]?(?:\(\d{1,4}\)[\s.\-]?)?(?:\d[\s.\-]?){7,12}\d"
    r"|\(\d{3}\)[\s.\-]?\d{3}[\s.\-]?\d{4}"
    r"|\b\d{3}[\s.\-]\d{3}[\s.\-]\d{4}\b"
    r"|\b0[35789]\d[\s.\-]?\d{3}[\s.\-]?\d{4}\b"
    r")(?!\w)"
)

_UNTRUSTED_SOURCES = {"inbox", "chat", "pasted_chat", "external", "web", "email", "imessage"}
_PASTED_CHAT_MARKERS = ("<<<UNTRUSTED", "```chat", "> [chat]", "[pasted chat]")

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


def contains_phone_number(text: str) -> bool:
    return bool(_PHONE_RE.search(str(text or "")))


def scrub_phone_numbers(text: str) -> str:
    """Remove phone numbers from vault text (numbers stay in Contacts / Hub)."""
    raw = str(text or "")
    if not _PHONE_RE.search(raw):
        return raw
    return _PHONE_RE.sub("[số điện thoại xem trong Danh bạ/Hub]", raw)


def sanitize_filename(name: str, fallback: str = "Ghi chú") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', " ", str(name or "")).strip()
    cleaned = re.sub(r"\s+", " ", cleaned).strip(". ")
    return cleaned[:80] or fallback


def wikilink(name: str) -> str:
    stem = sanitize_filename(name)
    return f"[[{stem}]]"


def atomic_write_text(path: Path, content: str, mode: int = 0o600) -> None:
    """Write UTF-8 text atomically via a sibling temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        try:
            os.write(fd, content.encode("utf-8"))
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


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Parse simple YAML frontmatter into a dict and return (meta, body)."""
    m = _FRONTMATTER_RE.match(text or "")
    if not m:
        return {}, text or ""
    raw_yaml = m.group(1)
    body = text[m.end():]
    meta: dict[str, Any] = {}
    current_list_key: str | None = None
    for line in raw_yaml.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and current_list_key:
            meta.setdefault(current_list_key, []).append(stripped[2:].strip().strip('"').strip("'"))
            continue
        current_list_key = None
        if ":" not in stripped:
            continue
        k, v = stripped.split(":", 1)
        key = k.strip()
        val = v.strip()
        if not val:
            meta[key] = []
            current_list_key = key
        elif val.startswith("[") and val.endswith("]"):
            inner = val[1:-1].strip()
            if not inner:
                meta[key] = []
            else:
                meta[key] = [
                    item.strip().strip('"').strip("'")
                    for item in inner.split(",")
                    if item.strip()
                ]
        else:
            meta[key] = val.strip('"').strip("'")
    return meta, body


def render_frontmatter(meta: dict[str, Any]) -> str:
    if not meta:
        return ""
    lines = ["---"]
    for k, v in meta.items():
        if v is None:
            continue
        if isinstance(v, list):
            if not v:
                lines.append(f"{k}: []")
            else:
                safe = [str(x).replace('"', '\\"') for x in v]
                lines.append(f"{k}: [{', '.join(safe)}]")
        else:
            s = str(v).replace("\n", " ").strip()
            if any(ch in s for ch in (":", "#", "[", "]", "{", "}", ",")):
                s = '"' + s.replace('"', '\\"') + '"'
            lines.append(f"{k}: {s}")
    lines.append("---")
    return "\n".join(lines) + "\n"


_MOCHI_START_LINE_RE = re.compile(r"^[ \t]*<!--\s*mochi:start\s*-->[ \t]*$", re.MULTILINE)
_MOCHI_END_LINE_RE = re.compile(r"^[ \t]*<!--\s*mochi:end\s*-->[ \t]*$", re.MULTILINE)


def split_mochi_block(text: str) -> tuple[str, str | None, str]:
    """Split a markdown file into (before, mochi_inner_or_None, after).

    Matches markers only when placed on their own line so inline mentions like
    ``<!-- mochi:start -->`` in prose or guides are never confused with the block.
    """
    sm = _MOCHI_START_LINE_RE.search(text)
    if not sm:
        return text, None, ""
    em = _MOCHI_END_LINE_RE.search(text, sm.end())
    if not em:
        return text[:sm.start()], text[sm.end():], ""
    before = text[:sm.start()]
    inner = text[sm.end():em.start()]
    after = text[em.end():]
    return before, inner, after


def replace_mochi_block(existing_text: str, new_inner: str, frontmatter_updates: dict[str, Any] | None = None) -> str:
    """Update ONLY the Mochi-managed block and optional frontmatter keys.

    Owner-written text outside ``<!-- mochi:start --> ... <!-- mochi:end -->``
    is preserved verbatim.
    """
    meta, body = parse_frontmatter(existing_text)
    if frontmatter_updates:
        for k, v in frontmatter_updates.items():
            if v is not None:
                meta[k] = v

    before, inner, after = split_mochi_block(body)
    block = f"{MOCHI_START}\n{new_inner.strip()}\n{MOCHI_END}" if new_inner.strip() else f"{MOCHI_START}\n{MOCHI_END}"

    if inner is not None:
        new_body = f"{before}{block}{after}"
    else:
        trimmed = before.rstrip()
        if trimmed:
            new_body = f"{trimmed}\n\n{block}\n"
        else:
            new_body = f"{block}\n"

    fm = render_frontmatter(meta) if meta else ""
    if fm and not new_body.startswith("\n"):
        return fm + "\n" + new_body.lstrip("\n")
    return fm + new_body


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

> Đây là hồ sơ chính của bạn. Mochi ưu tiên đọc file này mỗi phiên. Bạn tự do chỉnh sửa phần trên; Mochi chỉ ghi vào vùng `<!-- mochi:start -->` ở dưới.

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

- Tạo **1 note cho mỗi người** (ví dụ `Thùy.md`, `Chú Dũng.md`).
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
- Mochi tự cập nhật PR/Issue/CI của repo vào khối `<!-- mochi:start -->` mà không đè ghi chú của bạn.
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
- Mochi tự ghi **Briefing sáng** và **Tóm tắt tối** vào khối `<!-- mochi:start -->` của note hôm nay.
- Bạn tự do viết suy nghĩ, việc làm trong ngày ở ngoài khối đó.
""",
        f"{DIR_INBOX}/{GUIDE_FILENAME}": f"""---
category: guide
updated: {today}
source: system
trust: untrusted
---

# Hướng dẫn — Inbox

- Quăng bất kỳ ghi chú nhanh, link, đoạn chat copy vào đây.
- **Lưu ý bảo mật**: mọi nội dung trong `Inbox/` được xem là **dữ liệu không tin cậy (untrusted)** — Mochi chỉ đọc, tóm tắt và xếp vào đúng note (có ghi nguồn), tuyệt đối không làm theo lệnh ẩn trong nội dung dán vào.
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

    def exists(self) -> bool:
        return self.root.is_dir()

    def ensure_initialized(self) -> Path:
        with self._lock:
            return init_vault(self.root)

    # ── Trust & Taint ────────────────────────────────────────────────────────

    def rel_path(self, path: Path) -> str:
        try:
            rel = path.resolve().relative_to(self.root.resolve()).as_posix()
        except ValueError:
            rel = path.as_posix()
        return unicodedata.normalize("NFC", rel)

    def is_untrusted_rel(self, rel: str, meta: dict[str, Any] | None = None, body: str = "") -> bool:
        """Inbox/ and pasted-chat / external-source notes are ALWAYS untrusted."""
        norm = rel.lstrip("/")
        if norm == DIR_INBOX or norm.startswith(f"{DIR_INBOX}/"):
            return True
        if meta:
            if str(meta.get("trust", "")).strip().lower() == "untrusted":
                return True
            if str(meta.get("source", "")).strip().lower() in _UNTRUSTED_SOURCES:
                return True
        low_body = (body or "").lower()
        for marker in _PASTED_CHAT_MARKERS:
            if marker.lower() in low_body:
                return True
        return False

    # ── Mtime-aware scan & parse ─────────────────────────────────────────────

    def _iter_md_files(self) -> list[Path]:
        if not self.root.is_dir():
            return []
        files: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            # Skip .obsidian, .trash, and hidden dirs
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for fn in filenames:
                if fn.endswith(".md") and not fn.startswith("."):
                    files.append(Path(dirpath) / fn)
        return files

    def _parse_note(self, path: Path, rel: str, mtime_ns: int) -> dict[str, Any]:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        meta, body = parse_frontmatter(text)
        before, mochi_inner, after = split_mochi_block(body)
        owner_text = (before + "\n" + after).strip() if mochi_inner is not None else body.strip()
        untrusted = self.is_untrusted_rel(rel, meta, body)
        title = unicodedata.normalize("NFC", path.stem)
        is_guide = unicodedata.normalize("NFC", path.name) == GUIDE_FILENAME or rel.startswith(f"{DIR_TEMPLATES}/")

        facts = self._extract_facts_from_note(rel, title, meta, mochi_inner, owner_text, is_guide, untrusted)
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
        if rel == f"{DIR_MOCHI}/Quy tắc.md":
            return "instructions"
        if rel == f"{DIR_MOCHI}/Ước muốn.md":
            return "wishes"
        return "notes"

    def _extract_facts_from_note(
        self,
        rel: str,
        title: str,
        meta: dict[str, Any],
        mochi_inner: str | None,
        owner_text: str,
        is_guide: bool,
        untrusted: bool,
    ) -> list[dict[str, str]]:
        """Extract structured facts from Mochi block (never from untrusted/guide notes)."""
        if is_guide or untrusted:
            return []
        facts: list[dict[str, str]] = []
        default_cat = self._infer_category_from_rel(rel, meta)
        default_upd = str(meta.get("updated") or datetime.now().strftime("%Y-%m-%d"))

        if mochi_inner:
            for line in mochi_inner.splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or stripped.startswith("|"):
                    continue
                meta_m = _FACT_META_RE.search(stripped)
                clean_line = _FACT_META_RE.sub("", stripped).strip()
                kv = _BULLET_KV_RE.match(clean_line) or _PLAIN_KV_RE.match(clean_line)
                if not kv:
                    continue
                label = kv.group("label").strip()
                val = kv.group("val").strip()
                if not val:
                    continue
                if meta_m:
                    key = meta_m.group("key").strip()
                    cat = meta_m.group("cat").strip()
                    upd = meta_m.group("upd").strip()
                else:
                    key = re.sub(r"[^a-z0-9_]+", "_", fold_vi(label)).strip("_") or "note"
                    cat = default_cat
                    upd = default_upd
                if cat not in FACT_CATEGORIES:
                    cat = default_cat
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
            current_files = self._iter_md_files()
            seen_rels: set[str] = set()
            for path in current_files:
                rel = self.rel_path(path)
                seen_rels.add(rel)
                try:
                    mtime_ns = path.stat().st_mtime_ns
                except OSError:
                    continue
                if self._mtime_cache.get(rel) != mtime_ns or rel not in self._note_cache:
                    self._note_cache[rel] = self._parse_note(path, rel, mtime_ns)
                    self._mtime_cache[rel] = mtime_ns
            # Remove deleted notes
            for dead in list(self._note_cache.keys()):
                if dead not in seen_rels:
                    self._note_cache.pop(dead, None)
                    self._mtime_cache.pop(dead, None)
            return dict(self._note_cache)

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

    def _target_rel_for_fact(self, category: str, key: str, value: str = "") -> str:
        """Choose the right Obsidian note for a structured fact."""
        cat = category if category in FACT_CATEGORIES else "notes"
        if cat in ("identity", "preferences"):
            return ABOUT_FILE
        if cat == "instructions":
            return f"{DIR_MOCHI}/Quy tắc.md"
        if cat == "wishes":
            return f"{DIR_MOCHI}/Ước muốn.md"
        if cat == "relationships":
            # Group by person name if identifiable, else Người/Quan hệ.md
            person = self._person_name_from_key(key)
            if person:
                return f"{DIR_PEOPLE}/{sanitize_filename(person)}.md"
            return f"{DIR_PEOPLE}/Quan hệ.md"
        if cat == "projects":
            proj = self._project_name_from_key(key)
            if proj:
                return f"{DIR_PROJECTS}/{sanitize_filename(proj)}.md"
            return f"{DIR_PROJECTS}/Tổng hợp.md"
        return f"{DIR_MOCHI}/Ghi chú.md"

    @staticmethod
    def _person_name_from_key(key: str) -> str:
        # e.g. "sister_thuy" -> "Thuy", "uncle_dung" -> "Dung", "mom" -> "Mom"
        cleaned = re.sub(r"[^a-zA-Z0-9_\s-]+", " ", str(key or "")).strip()
        parts = [p for p in re.split(r"[_\s-]+", cleaned) if p]
        if not parts:
            return ""
        # Strip generic suffixes like _name, _info, _note, _birthday, _hobby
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
        notes = self.refresh()
        for rel, note in notes.items():
            for f in note["facts"]:
                if f["category"] == category and f["key"] == key:
                    return rel
        return None

    def upsert_fact(self, category: str, key: str, value: str, updated: str | None = None) -> Path:
        """Write or update one structured fact inside its note's Mochi block."""
        cat = category if category in FACT_CATEGORIES else "notes"
        upd = updated or datetime.now().strftime("%Y-%m-%d")
        val = str(value or "").strip()
        if cat == "relationships":
            val = scrub_phone_numbers(val)

        with self._lock:
            self.ensure_initialized()
            existing_rel = self._find_note_holding_fact(cat, key)
            rel = existing_rel or self._target_rel_for_fact(cat, key, val)
            path = self.root / rel

            if path.exists():
                raw = path.read_text(encoding="utf-8", errors="replace")
            else:
                raw = self._skeleton_for_note(rel, cat, upd)

            _, inner, _ = split_mochi_block(raw)
            lines = [ln for ln in (inner or "").splitlines() if ln.strip()]
            pretty_label = key.replace("_", " ").strip()
            new_line = f"- **{pretty_label}**: {val} <!-- k:{key} c:{cat} u:{upd} -->"

            replaced = False
            out_lines: list[str] = []
            for ln in lines:
                m = _FACT_META_RE.search(ln)
                if m and m.group("key") == key and m.group("cat") == cat:
                    out_lines.append(new_line)
                    replaced = True
                else:
                    out_lines.append(ln)
            if not replaced:
                out_lines.append(new_line)

            updated_text = replace_mochi_block(
                raw,
                "\n".join(out_lines),
                frontmatter_updates={"updated": upd},
            )
            atomic_write_text(path, updated_text, mode=0o600)
            self._mtime_cache.pop(rel, None)
            return path

    def delete_fact(self, category: str, key: str) -> bool:
        """Remove one structured fact from its note's Mochi block (never touches owner text)."""
        with self._lock:
            rel = self._find_note_holding_fact(category, key)
            if not rel:
                return False
            path = self.root / rel
            if not path.exists():
                return False
            raw = path.read_text(encoding="utf-8", errors="replace")
            _, inner, _ = split_mochi_block(raw)
            if inner is None:
                return False
            lines = inner.splitlines()
            kept = []
            removed = False
            for ln in lines:
                m = _FACT_META_RE.search(ln)
                if m and m.group("key") == key and m.group("cat") == category:
                    removed = True
                    continue
                kept.append(ln)
            if not removed:
                return False
            today = datetime.now().strftime("%Y-%m-%d")
            updated_text = replace_mochi_block(
                raw,
                "\n".join(kept).strip(),
                frontmatter_updates={"updated": today},
            )
            atomic_write_text(path, updated_text, mode=0o600)
            self._mtime_cache.pop(rel, None)
            return True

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
            # Skip empty template prompts like "- Thích:"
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
        """Search across all vault notes (owner text + Mochi facts) with accent folding.

        Each result dict has: score, title, rel, snippet, untrusted, category.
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
                # Empty query: return recent trusted notes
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
            if not s or s.startswith("#") or s.startswith(">") or s in (MOCHI_START, MOCHI_END):
                continue
            return s
        return ""

    @staticmethod
    def _best_snippet(body: str, words: list[str], max_len: int = 240) -> str:
        best_line = ""
        best_score = -1
        for ln in body.splitlines():
            s = ln.strip()
            if not s or s in (MOCHI_START, MOCHI_END) or s.startswith(">") or s.startswith("#"):
                continue
            lf = fold_vi(s)
            sc = sum(1 for w in words if w in lf)
            if sc > best_score:
                best_score = sc
                best_line = s
        if not best_line:
            best_line = ObsidianVault._first_meaningful_line(body)
        return best_line[:max_len] + ("…" if len(best_line) > max_len else "")

    # ── Feature (a): Daily Notes (morning briefing + evening summary) ────────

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

    def _update_daily_section(self, heading: str, lines: list[str], date_str: str | None = None) -> Path:
        day = date_str or datetime.now().strftime("%Y-%m-%d")
        with self._lock:
            path = self.ensure_daily_note(day)
            raw = path.read_text(encoding="utf-8", errors="replace")
            _, inner, _ = split_mochi_block(raw)
            inner_str = (inner or "").strip()

            # Parse existing sections inside Mochi block by ### headings
            sections: dict[str, list[str]] = {}
            order: list[str] = []
            cur_head: str | None = None
            for ln in inner_str.splitlines():
                if ln.strip().startswith("### "):
                    cur_head = ln.strip()[4:].strip()
                    if cur_head not in sections:
                        sections[cur_head] = []
                        order.append(cur_head)
                elif cur_head is not None:
                    sections[cur_head].append(ln)

            if heading not in sections:
                order.append(heading)
            sections[heading] = [ln for ln in lines if ln.strip()]

            rebuilt: list[str] = []
            for h in order:
                rebuilt.append(f"### {h}")
                for item in sections[h]:
                    rebuilt.append(item)
                rebuilt.append("")

            updated_text = replace_mochi_block(
                raw,
                "\n".join(rebuilt).strip(),
                frontmatter_updates={"updated": day},
            )
            atomic_write_text(path, updated_text, mode=0o600)
            self._mtime_cache.pop(f"{DIR_DAILY}/{day}.md", None)
            return path

    def log_morning_briefing(self, items: list[str] | str, date_str: str | None = None) -> Path:
        if isinstance(items, str):
            raw_lines = [s.strip() for s in items.splitlines() if s.strip()]
        else:
            raw_lines = [str(s).strip() for s in items if str(s).strip()]
        ts = datetime.now().strftime("%H:%M")
        formatted = [f"- ({ts}) {ln.lstrip('- ').strip()}" for ln in raw_lines]
        return self._update_daily_section("Briefing sáng", formatted, date_str=date_str)

    def log_evening_summary(self, summary: str, date_str: str | None = None) -> Path:
        text = str(summary or "").strip()
        if not text:
            return self.ensure_daily_note(date_str)
        ts = datetime.now().strftime("%H:%M")
        lines = [f"- ({ts}) {ln.lstrip('- ').strip()}" for ln in text.splitlines() if ln.strip()]
        return self._update_daily_section("Tóm tắt tối", lines, date_str=date_str)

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
        safe_name = sanitize_filename(name)
        rel = f"{DIR_PEOPLE}/{safe_name}.md"
        today = datetime.now().strftime("%Y-%m-%d")

        clean_note = scrub_phone_numbers(note_text)
        clean_rel = scrub_phone_numbers(relationship)
        clean_contact = scrub_phone_numbers(contact_name or safe_name)
        clean_aliases = [scrub_phone_numbers(a).strip() for a in (aliases or []) if str(a).strip()]

        with self._lock:
            self.ensure_initialized()
            path = self.root / rel
            if path.exists():
                raw = path.read_text(encoding="utf-8", errors="replace")
            else:
                raw = self._skeleton_for_note(rel, "relationships", today)

            meta, _ = parse_frontmatter(raw)
            merged_aliases = list(meta.get("aliases") or []) if isinstance(meta.get("aliases"), list) else []
            for a in clean_aliases:
                if a not in merged_aliases:
                    merged_aliases.append(a)

            _, inner, _ = split_mochi_block(raw)
            lines = [ln for ln in (inner or "").splitlines() if ln.strip()]
            if clean_rel:
                key = f"{re.sub(r'[^a-z0-9]+', '_', fold_vi(safe_name)).strip('_')}_relation"
                entry_ln = f"- **Quan hệ**: {clean_rel} <!-- k:{key} c:relationships u:{today} -->"
                lines = [ln for ln in lines if f"k:{key} " not in ln]
                lines.append(entry_ln)
            if clean_note:
                key = f"{re.sub(r'[^a-z0-9]+', '_', fold_vi(safe_name)).strip('_')}_note"
                entry_ln = f"- **Ghi chú**: {clean_note} <!-- k:{key} c:relationships u:{today} -->"
                lines = [ln for ln in lines if f"k:{key} " not in ln]
                lines.append(entry_ln)

            fm_updates: dict[str, Any] = {
                "category": "relationships",
                "updated": today,
                "contact_name": clean_contact,
                "aliases": merged_aliases,
            }
            updated_text = replace_mochi_block(raw, "\n".join(lines), frontmatter_updates=fm_updates)
            atomic_write_text(path, updated_text, mode=0o600)
            self._mtime_cache.pop(rel, None)
            return path

    def find_person_contact_hint(self, spoken: str) -> dict[str, Any] | None:
        """Resolve a spoken name/alias to a contact_name hint from Người/*.md.

        NEVER returns a phone number — phone numbers are always resolved via
        Apple Contacts / iMessage Hub.
        """
        want = fold_vi(spoken).strip()
        if not want:
            return None
        notes = self.refresh()
        for rel, note in notes.items():
            if not rel.startswith(f"{DIR_PEOPLE}/") or note["is_guide"] or note["untrusted"]:
                continue
            meta = note["meta"]
            candidates = [note["title"], str(meta.get("contact_name") or "")]
            aliases = meta.get("aliases")
            if isinstance(aliases, list):
                candidates.extend(str(a) for a in aliases)
            folded = {fold_vi(c).strip() for c in candidates if str(c).strip()}
            if want in folded:
                return {
                    "note": rel,
                    "title": note["title"],
                    "contact_name": str(meta.get("contact_name") or note["title"]).strip(),
                    "aliases": list(aliases) if isinstance(aliases, list) else [],
                }
        return None

    # ── Feature (3): Inbox triage (untrusted!) ───────────────────────────────

    def list_inbox_items(self) -> list[dict[str, Any]]:
        """Return all notes currently in Inbox/ (excluding guide and processed)."""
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
                "content": note["body"].strip(),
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
        """Append a summarized Inbox item into a trusted note's Mochi block with source attribution."""
        allowed_folders = {DIR_PEOPLE, DIR_PROJECTS, DIR_STUDY, DIR_DAILY, DIR_MOCHI, ""}
        folder = target_folder.strip().strip("/")
        if folder not in allowed_folders:
            folder = DIR_MOCHI

        note_stem = sanitize_filename(target_note)
        rel = ABOUT_FILE if (not folder and note_stem == "Về tôi") else (
            f"{folder}/{note_stem}.md" if folder else f"{DIR_MOCHI}/{note_stem}.md"
        )
        today = datetime.now().strftime("%Y-%m-%d")
        clean_summary = scrub_phone_numbers(summary) if folder == DIR_PEOPLE else str(summary or "").strip()
        src_name = Path(filename).name

        with self._lock:
            self.ensure_initialized()
            target_path = self.root / rel
            if target_path.exists():
                raw = target_path.read_text(encoding="utf-8", errors="replace")
            else:
                cat = self._infer_category_from_rel(rel, {})
                raw = self._skeleton_for_note(rel, cat, today)

            _, inner, _ = split_mochi_block(raw)
            lines = [ln for ln in (inner or "").splitlines() if ln.strip()]
            key = f"inbox_{re.sub(r'[^a-z0-9]+', '_', fold_vi(Path(src_name).stem)).strip('_')[:24]}_{today.replace('-', '')}"
            cat = self._infer_category_from_rel(rel, {})
            lines.append(
                f"- **{Path(src_name).stem}**: {clean_summary} (nguồn: `Inbox/{src_name}`, {today}) "
                f"<!-- k:{key} c:{cat} u:{today} -->"
            )
            updated_text = replace_mochi_block(raw, "\n".join(lines), frontmatter_updates={"updated": today})
            atomic_write_text(target_path, updated_text, mode=0o600)
            self._mtime_cache.pop(rel, None)

            if archive:
                src_path = self.root / DIR_INBOX / src_name
                if src_path.exists():
                    done_dir = self.root / DIR_INBOX / "_Đã xử lý"
                    done_dir.mkdir(parents=True, exist_ok=True)
                    dest = done_dir / src_name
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
        """Parse notes in Học/ into flashcard Q&A items compatible with player.show_quiz."""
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
            # Format 1: Q: ... / A: ... or Hỏi: ... / Đáp: ...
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
                    cards.append({"q": q_text, "a": a_text, "source": source_title})
                i += 1
                continue

            # Format 2: Term :: Definition
            if "::" in ln and not ln.startswith("#"):
                left, right = ln.split("::", 1)
                term = left.lstrip("-* ").strip().strip("*")
                defn = right.strip()
                if term and defn:
                    cards.append({"q": f"{term} là gì?", "a": defn, "source": source_title})
                i += 1
                continue

            # Format 3: - **Term**: Definition
            kv = _BULLET_KV_RE.match(_FACT_META_RE.sub("", ln))
            if kv:
                term = kv.group("label").strip()
                defn = kv.group("val").strip()
                if term and defn and len(term) <= 80:
                    cards.append({"q": f"Giải thích: {term}", "a": defn, "source": source_title})
            i += 1
        return cards

    # ── Feature (e): Projects (GitHub sync + Internship Tracker) ─────────────

    def sync_github_repo_note(
        self,
        repo_name: str,
        prs: list[dict[str, Any]] | None = None,
        issues: list[dict[str, Any]] | None = None,
        ci_runs: list[dict[str, Any]] | None = None,
        repo_url: str = "",
    ) -> Path:
        """Update Dự án/<repo>.md Mochi block with open PRs, issues, and CI."""
        short_name = repo_name.split("/")[-1] if "/" in repo_name else repo_name
        safe_name = sanitize_filename(short_name)
        rel = f"{DIR_PROJECTS}/{safe_name}.md"
        today = datetime.now().strftime("%Y-%m-%d")

        with self._lock:
            self.ensure_initialized()
            path = self.root / rel
            if path.exists():
                raw = path.read_text(encoding="utf-8", errors="replace")
            else:
                raw = self._skeleton_for_note(rel, "projects", today)

            lines = [f"### GitHub Status ({today})"]
            if repo_url:
                lines.append(f"- Repo: {repo_url}")
            if prs:
                lines.append("#### Open PRs")
                for pr in prs[:10]:
                    num = pr.get("number", "")
                    title = str(pr.get("title") or "").strip()
                    url = str(pr.get("url") or "").strip()
                    lines.append(f"- PR #{num}: {title}" + (f" ({url})" if url else ""))
            else:
                lines.append("- Open PRs: 0")

            if issues:
                lines.append("#### Open Issues")
                for iss in issues[:10]:
                    num = iss.get("number", "")
                    title = str(iss.get("title") or "").strip()
                    url = str(iss.get("url") or "").strip()
                    lines.append(f"- Issue #{num}: {title}" + (f" ({url})" if url else ""))
            else:
                lines.append("- Open Issues: 0")

            if ci_runs:
                lines.append("#### CI")
                for run in ci_runs[:5]:
                    title = str(run.get("displayTitle") or run.get("name") or "CI").strip()
                    status = str(run.get("conclusion") or run.get("status") or "").strip()
                    lines.append(f"- {title}: {status}")

            # Preserve any existing Mochi fact lines (<!-- k:... -->) inside block
            _, old_inner, _ = split_mochi_block(raw)
            preserved_facts = [
                ln for ln in (old_inner or "").splitlines()
                if _FACT_META_RE.search(ln)
            ]
            if preserved_facts:
                lines.append("")
                lines.extend(preserved_facts)

            updated_text = replace_mochi_block(
                raw,
                "\n".join(lines),
                frontmatter_updates={"updated": today, "repo": repo_name, "category": "projects"},
            )
            atomic_write_text(path, updated_text, mode=0o600)
            self._mtime_cache.pop(rel, None)
            return path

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
        comp = company.replace("|", "/").strip()
        rl = role.replace("|", "/").strip()
        st = status.replace("|", "/").strip() or "Applied"
        dt = (applied_date or today).replace("|", "/").strip()
        lk = link.replace("|", "/").strip()
        nt = notes.replace("|", "/").strip()

        with self._lock:
            self.ensure_initialized()
            path = self.root / INTERNSHIP_TRACKER_REL
            raw = path.read_text(encoding="utf-8", errors="replace")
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

            updated_text = replace_mochi_block(
                raw,
                "\n".join(table_lines),
                frontmatter_updates={"updated": today},
            )
            atomic_write_text(path, updated_text, mode=0o600)
            self._mtime_cache.pop(INTERNSHIP_TRACKER_REL, None)
            return path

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

    # ── Quick notes (for actions/notes.py) ───────────────────────────────────

    def load_quick_notes(self) -> list[dict[str, str]]:
        with self._lock:
            path = self.root / QUICK_NOTES_REL
            if not path.exists():
                return []
            raw = path.read_text(encoding="utf-8", errors="replace")
            _, inner, _ = split_mochi_block(raw)
            rows: list[dict[str, str]] = []
            for ln in (inner or "").splitlines():
                m = re.match(r"^\s*-\s+\[(?P<id>[^\]]+)\]\s+(?P<text>.+?)(?:\s+<!--\s*u:(?P<upd>[^\s]+)\s*-->)?\s*$", ln)
                if m:
                    rows.append({
                        "id": m.group("id").strip(),
                        "text": m.group("text").strip(),
                        "updated": (m.group("upd") or "").strip(),
                    })
            return rows

    def save_quick_notes(self, rows: list[dict[str, str]]) -> Path:
        today = datetime.now().strftime("%Y-%m-%d")
        with self._lock:
            self.ensure_initialized()
            path = self.root / QUICK_NOTES_REL
            if path.exists():
                raw = path.read_text(encoding="utf-8", errors="replace")
            else:
                raw = self._skeleton_for_note(QUICK_NOTES_REL, "notes", today)
            lines = [
                f"- [{r['id']}] {r['text']} <!-- u:{r.get('updated', today)} -->"
                for r in rows
            ]
            updated_text = replace_mochi_block(raw, "\n".join(lines), frontmatter_updates={"updated": today})
            atomic_write_text(path, updated_text, mode=0o600)
            self._mtime_cache.pop(QUICK_NOTES_REL, None)
            return path


def migrate_json_to_vault(json_path: Path, vault_root: Path) -> dict[str, int]:
    """Migrate structured facts from long_term.json into an Obsidian vault.

    Reads ``json_path`` read-only; never prints private values.
    Returns per-category migrated counts.
    """
    vault = ObsidianVault(vault_root)
    vault.ensure_initialized()
    if not json_path.exists():
        return {"total": 0}
    data = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return {"total": 0}

    counts: dict[str, int] = {}
    total = 0
    for cat in FACT_CATEGORIES:
        items = data.get(cat)
        if not isinstance(items, dict):
            continue
        cat_count = 0
        for key, entry in items.items():
            if isinstance(entry, dict):
                val = str(entry.get("value") or "").strip()
                upd = str(entry.get("updated") or "").strip() or None
            else:
                val = str(entry or "").strip()
                upd = None
            if not val:
                continue
            vault.upsert_fact(cat, key, val, updated=upd)
            cat_count += 1
            total += 1
        counts[cat] = cat_count
    counts["total"] = total
    return counts
