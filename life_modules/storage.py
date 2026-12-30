"""Shared Obsidian vault storage helpers for life_modules.

Reuses atomic writes (0o600 + fsync + os.replace), Mochi-block preservation,
and external-text sanitization from ``memory.obsidian_vault``, under a shared
RLock with optimistic ``mtime_ns`` conflict retries for concurrent safety.
"""
from __future__ import annotations

import os
import re
import threading
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

from memory.obsidian_vault import (
    MOCHI_END,
    MOCHI_START,
    atomic_write_text,
    fold_vi,
    parse_frontmatter,
    replace_mochi_block,
    sanitize_external_text,
    sanitize_filename,
    split_github_block,
    split_mochi_block,
)

# Vault folder/file constants for life modules
DIR_WORK = "Công việc"
SHIFTS_REL = f"{DIR_WORK}/Modish ca làm.md"
DIR_EXPENSES = "Chi tiêu"
DIR_HABITS = "Thói quen"
DIR_DAILY = "Nhật ký"
DIR_PROJECTS = "Dự án"

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

_storage_lock = threading.RLock()
_held_locks = threading.local()


@contextmanager
def _process_lock(directory: Path):
    """Serialize writes between processes without adding lock files to the vault."""
    if fcntl is None:
        yield
        return
    key = str(directory.resolve())
    held = getattr(_held_locks, "keys", None)
    if held is None:
        held = _held_locks.keys = set()
    if key in held:
        yield
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        held.add(key)
        try:
            yield
        finally:
            held.discard(key)
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _snapshot(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def valid_iso_date(value: str) -> bool:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return False
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False



def resolve_vault_root(vault_root: Path | str | None = None) -> Path:
    """Resolve the Obsidian vault directory.

    Priority:
      1. Explicit ``vault_root`` argument (tests / callers).
      2. ``MOCHI_OBSIDIAN_VAULT`` environment variable.
      3. ``obsidian_vault_path`` from ``memory.config_manager`` (default ``~/Mochi Brain``).
    """
    if vault_root is not None and str(vault_root).strip():
        return Path(str(vault_root)).expanduser()
    env_val = os.environ.get("MOCHI_OBSIDIAN_VAULT", "").strip()
    if env_val:
        return Path(env_val).expanduser()
    try:
        from memory.config_manager import get_obsidian_vault_path
        return get_obsidian_vault_path()
    except Exception:
        return Path.home() / "Mochi Brain"


def safe_rmw_note(
    vault_root: Path,
    rel_path: str,
    transform: Callable[[str], str | None],
    default_skeleton: str = "",
) -> Path:
    """Thread-safe, atomic read-modify-write for a vault Markdown note (0o600).

    Retries up to 4 times if the file changes concurrently on disk. If the
    conflict persists, leave the note unchanged and raise an error.
    """
    rel_norm = unicodedata.normalize("NFC", rel_path)
    path = Path(vault_root) / rel_norm
    with _storage_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        with _process_lock(path.parent):
            for _attempt in range(4):
                before = _snapshot(path)
                if before is None:
                    raw = default_skeleton
                else:
                    try:
                        raw = before.decode("utf-8")
                    except UnicodeDecodeError as exc:
                        raise ValueError(
                            "The note is not valid UTF-8. Nothing was changed; fix the note in Obsidian and try again."
                        ) from exc
                    raw = raw.replace("\r\n", "\n").replace("\r", "\n")

                new_text = transform(raw)
                if new_text is None:
                    return path

                if _snapshot(path) != before:
                    continue
                atomic_write_text(path, new_text, mode=0o600)
                return path
    raise ValueError("The note kept changing while saving. Nothing was overwritten; please try again.")


def ensure_rewritable_note(
    raw: str,
    header: tuple[str, ...],
    validate: Callable[[list[str]], bool],
    *,
    habits: bool = False,
) -> list[str]:
    """Refuse to rewrite a block containing content the parser would discard.

    Returns manually recorded skipped habit rows so they can be preserved.
    """
    starts = re.findall(r"^[ \t]*<!--\s*mochi:start\s*-->[ \t]*$", raw, re.MULTILINE)
    ends = re.findall(r"^[ \t]*<!--\s*mochi:end\s*-->[ \t]*$", raw, re.MULTILINE)
    before, inner, after = split_mochi_block(raw)
    error = ValueError(
        "This note contains manually edited or unrecognized content in Mochi's section. "
        "Nothing was changed. Fix that section or move personal notes outside the Mochi markers, then try again."
    )
    if starts or ends:
        if len(starts) != 1 or len(ends) != 1 or inner is None:
            raise error
    if inner is None:
        # An existing unmarked note is preserved outside a newly appended block.
        return []

    seen_header = False
    seen_separator = False
    preserved: list[str] = []
    habit_dates: set[str] = set()
    for ln in inner.splitlines():
        s = ln.strip()
        if not s:
            continue
        if habits and not seen_header and re.fullmatch(
            r"- Current streak: -?\d+ days \| Best streak: -?\d+ days \| Total check-ins: \d+", s
        ):
            continue
        if not (s.startswith("|") and s.endswith("|")):
            raise error
        cells = [c.strip() for c in s.strip("|").split("|")]
        if not seen_header:
            if [c.lower() for c in cells] != [c.lower() for c in header]:
                raise error
            seen_header = True
            continue
        if not seen_separator:
            if len(cells) != len(header) or not all(set(c) <= {"-", ":", " "} and "-" in c for c in cells):
                raise error
            seen_separator = True
            continue
        if len(cells) != len(header) or not valid_iso_date(cells[0]) or not validate(cells):
            raise error
        if habits:
            if cells[0] in habit_dates:
                raise error
            habit_dates.add(cells[0])
            if cells[1].lower() in ("skipped", "missed", "no"):
                preserved.append(s)
    if seen_header and not seen_separator:
        raise error
    return preserved


def read_note_safe(vault_root: Path, rel_path: str) -> str:
    """Read a vault note if it exists, returning empty string otherwise."""
    path = Path(vault_root) / unicodedata.normalize("NFC", rel_path)
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def parse_md_table(text: str, min_cols: int) -> list[list[str]]:
    """Parse Markdown pipe-table data rows (skipping header & separator rows)."""
    rows: list[list[str]] = []
    header_seen = False
    for ln in (text or "").splitlines():
        s = ln.strip()
        if not s.startswith("|") or not s.endswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len(cells) < min_cols:
            continue
        # Separator row like | --- | --- |
        if all(set(c) <= {"-", ":", " "} and "-" in c for c in cells[:min_cols]):
            header_seen = True
            continue
        if not header_seen:
            # First pipe line before separator is the header row
            header_seen = True
            continue
        rows.append(cells[:min_cols])
    return rows


def clean_cell(text: str) -> str:
    """Sanitize a Markdown table cell (strip pipes, newlines, comments, phones)."""
    s = sanitize_external_text(str(text or ""))
    s = s.replace("\r\n", " ").replace("\n", " ").replace("|", "/")
    return " ".join(s.split())


def today_iso(ref_date: date | None = None) -> str:
    return (ref_date or datetime.now().date()).strftime("%Y-%m-%d")


__all__ = [
    "DIR_WORK",
    "SHIFTS_REL",
    "DIR_EXPENSES",
    "DIR_HABITS",
    "DIR_DAILY",
    "DIR_PROJECTS",
    "MOCHI_START",
    "MOCHI_END",
    "resolve_vault_root",
    "safe_rmw_note",
    "read_note_safe",
    "parse_md_table",
    "clean_cell",
    "today_iso",
    "fold_vi",
    "parse_frontmatter",
    "replace_mochi_block",
    "sanitize_external_text",
    "sanitize_filename",
    "split_github_block",
    "split_mochi_block",
]
