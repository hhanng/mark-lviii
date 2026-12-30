"""Short 'what I did' log the owner can ask about."""
from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

_PATH = Path(__file__).resolve().parent.parent / "memory" / "activity.jsonl"
_lock = threading.Lock()
_MAX = 400


def record(kind: str, detail: str, **extra) -> None:
    detail = str(detail)[:500]
    for needle in ("token", "api_key", "password", "secret", "Bearer "):
        if needle.lower() in detail.lower():
            detail = "[redacted]"
            break
    row = {"at": datetime.now().isoformat(timespec="seconds"), "kind": kind,
           "detail": detail, **{k: v for k, v in extra.items() if v is not None}}
    with _lock:
        _PATH.parent.mkdir(parents=True, exist_ok=True)
        with _PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        try:
            import os
            os.chmod(_PATH, 0o600)
        except OSError:
            pass
        try:
            lines = _PATH.read_text(encoding="utf-8").splitlines()
            if len(lines) > _MAX:
                _PATH.write_text("\n".join(lines[-_MAX:]) + "\n", encoding="utf-8")
        except OSError:
            pass


def recent(limit: int = 20, query: str = "") -> list[dict]:
    if not _PATH.exists():
        return []
    rows = []
    q = (query or "").casefold()
    for line in _PATH.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        blob = json.dumps(row, ensure_ascii=False).casefold()
        if q and q not in blob:
            continue
        rows.append(row)
    return rows[-max(1, limit):]


def format_recent(limit: int = 20, query: str = "") -> str:
    rows = recent(limit, query)
    if not rows:
        return "Nothing logged yet."
    return "\n".join(f"{r.get('at', '')} {r.get('kind', '')}: {r.get('detail', '')}" for r in rows)
