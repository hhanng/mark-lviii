"""Append-only Mochi.log with timestamps, rotation, and secret redaction.

The Mac app launcher used to truncate ~/Library/Logs/Mochi.log on every
start. This module owns the file instead: it appends, rotates at a size
cap, and prefixes every line with an ISO timestamp.
"""
from __future__ import annotations

import os
import sys
import threading
from datetime import datetime
from pathlib import Path

_MAX_BYTES = 5 * 1024 * 1024
_BACKUPS = 2
_NEEDLES = ("token", "api_key", "password", "secret", "bearer ", "authorization:")
_lock = threading.Lock()
_installed = False
_log_path: Path | None = None


def default_log_path() -> Path:
    override = (os.environ.get("MOCHI_LOG_PATH") or "").strip()
    if override:
        return Path(override).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Logs" / "Mochi.log"
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "Mochi.log"
    return Path(__file__).resolve().parent.parent / "Mochi.log"


def redact(text: str) -> str:
    low = text.lower()
    for needle in _NEEDLES:
        if needle in low:
            return "[redacted]\n" if text.endswith("\n") else "[redacted]"
    return text


def stamp_line(text: str, when: datetime | None = None) -> str:
    body = text.rstrip("\n")
    if not body:
        return "\n" if text.endswith("\n") else ""
    ts = (when or datetime.now()).isoformat(timespec="seconds")
    if body.startswith("[") and len(body) > 20 and body[5] == "-" and "T" in body[:20]:
        return body + ("\n" if text.endswith("\n") else "")
    return f"[{ts}] {redact(body)}" + ("\n" if text.endswith("\n") else "")


def rotate_if_needed(path: Path, max_bytes: int = _MAX_BYTES, backups: int = _BACKUPS) -> None:
    try:
        if not path.exists() or path.stat().st_size < max_bytes:
            return
    except OSError:
        return
    try:
        oldest = path.with_name(path.name + f".{backups}")
        if oldest.exists():
            oldest.unlink()
        for i in range(backups - 1, 0, -1):
            src = path.with_name(path.name + f".{i}")
            dst = path.with_name(path.name + f".{i + 1}")
            if src.exists():
                src.replace(dst)
        path.replace(path.with_name(path.name + ".1"))
    except OSError:
        pass


def _chmod(path: Path) -> None:
    try:
        if path.exists():
            os.chmod(path, 0o600)
    except OSError:
        pass


class _LogWriter:
    def __init__(self, path: Path, console, max_bytes: int = _MAX_BYTES):
        self.path = path
        self.console = console
        self.max_bytes = max_bytes
        self._buf = ""
        self._fh = None
        self._open()

    def _open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        rotate_if_needed(self.path, self.max_bytes)
        self._fh = open(self.path, "a", encoding="utf-8", errors="replace")
        _chmod(self.path)

    def write(self, data) -> int:
        text = data if isinstance(data, str) else str(data)
        if self.console is not None:
            try:
                self.console.write(text)
            except Exception:
                pass
        with _lock:
            self._buf += text
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                self._emit(line + "\n")
        return len(text)

    def _emit(self, line: str) -> None:
        try:
            if self._fh is None or self._fh.closed:
                self._open()
            if self.path.exists() and self.path.stat().st_size >= self.max_bytes:
                try:
                    self._fh.close()
                except Exception:
                    pass
                rotate_if_needed(self.path, self.max_bytes)
                self._open()
            self._fh.write(stamp_line(line))
            self._fh.flush()
        except Exception:
            pass

    def flush(self) -> None:
        if self.console is not None:
            try:
                self.console.flush()
            except Exception:
                pass
        with _lock:
            if self._buf:
                self._emit(self._buf)
                self._buf = ""
            try:
                if self._fh:
                    self._fh.flush()
            except Exception:
                pass

    def isatty(self) -> bool:
        try:
            return bool(self.console and self.console.isatty())
        except Exception:
            return False

    def fileno(self) -> int:
        if self.console is not None:
            return self.console.fileno()
        raise OSError("log writer has no console fileno")

    @property
    def encoding(self):
        return "utf-8"

    def reconfigure(self, **_kw) -> None:
        return None


def _same_file(stream, path: Path) -> bool:
    try:
        fd = stream.fileno()
        return os.path.samefile(f"/dev/fd/{fd}", path)
    except Exception:
        try:
            return Path(os.readlink(f"/proc/self/fd/{stream.fileno()}")).resolve() == path.resolve()
        except Exception:
            return False


def install(path: Path | None = None, max_bytes: int = _MAX_BYTES) -> Path:
    """Tee stdout and stderr into the log file. Safe to call twice."""
    global _installed, _log_path
    target = Path(path) if path is not None else default_log_path()
    if _installed and _log_path == target:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        target.write_text("", encoding="utf-8")
    _chmod(target)
    rotate_if_needed(target, max_bytes)

    stdout = sys.stdout
    stderr = sys.stderr
    # If a launcher already pointed stdout at this file with '>', writing
    # again through the original stream would duplicate every line. Keep a
    # console copy only when stdout is a terminal or a different file.
    console_out = None if _same_file(stdout, target) else stdout
    console_err = None if _same_file(stderr, target) else stderr
    sys.stdout = _LogWriter(target, console_out, max_bytes)
    sys.stderr = _LogWriter(target, console_err, max_bytes)
    _installed = True
    _log_path = target
    print(f"[Log] writing to {target}")
    return target
