"""Shared Obsidian vault storage helpers for life_modules.

Reuses atomic writes (0o600 + fsync + os.replace), Mochi-block preservation,
and external-text sanitization from ``memory.obsidian_vault``, under a shared
RLock with optimistic ``mtime_ns`` conflict retries for concurrent safety.
"""
from __future__ import annotations

import os
import threading
import unicodedata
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

_storage_lock = threading.RLock()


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

    Retries up to 4 times if the file's ``mtime_ns`` changes concurrently on
    disk (e.g. edited in Obsidian at the same moment).
    """
    rel_norm = unicodedata.normalize("NFC", rel_path)
    path = Path(vault_root) / rel_norm
    with _storage_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(4):
            if path.exists():
                mtime_before = path.stat().st_mtime_ns
                raw = path.read_text(encoding="utf-8", errors="replace")
            else:
                mtime_before = None
                raw = default_skeleton

            new_text = transform(raw)
            if new_text is None:
                return path

            if path.exists():
                mtime_now = path.stat().st_mtime_ns
                if mtime_before is not None and mtime_now != mtime_before and attempt < 3:
                    continue
            elif mtime_before is not None and attempt < 3:
                continue

            atomic_write_text(path, new_text, mode=0o600)
            return path
    return path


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
