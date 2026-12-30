"""Owner-only files: logs, memory, and local databases."""
from __future__ import annotations

import os
from pathlib import Path

_PRIVATE_SUFFIXES = {".log", ".json", ".jsonl", ".md", ".db", ".sqlite"}


def chmod_private(path: Path) -> None:
    try:
        if path.exists() and path.is_file():
            os.chmod(path, 0o600)
    except OSError:
        pass


def write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    chmod_private(path)


def secure_runtime_files(base: Path) -> None:
    """Create Mochi.log as 0600 and tighten existing logs, memory, and DBs."""
    logs = [base / "Mochi.log"]
    try:
        from core.runtime_log import default_log_path
        extra = default_log_path()
        if extra not in logs:
            logs.append(extra)
    except Exception:
        pass
    for log in logs:
        try:
            log.parent.mkdir(parents=True, exist_ok=True)
            if not log.exists():
                log.write_text("", encoding="utf-8")
            chmod_private(log)
            for i in (1, 2):
                rotated = log.with_name(log.name + f".{i}")
                if rotated.exists():
                    chmod_private(rotated)
        except OSError:
            pass
    for folder in (base / "memory", base / "logs", base / "config"):
        if not folder.is_dir():
            continue
        for path in folder.rglob("*"):
            if path.is_file() and path.suffix.lower() in _PRIVATE_SUFFIXES:
                chmod_private(path)
