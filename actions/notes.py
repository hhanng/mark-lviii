"""Local notes the assistant can keep for the user."""
from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

from core import outcome

_DEFAULT_PATH = Path(__file__).resolve().parent.parent / "memory" / "notes.json"
_PATH = _DEFAULT_PATH
_lock = threading.Lock()


def _vault_if_active():
    if _PATH != _DEFAULT_PATH:
        return None
    try:
        from memory.memory_manager import get_vault
        return get_vault(create_if_missing=False)
    except Exception:
        return None


def _load() -> list[dict]:
    vault = _vault_if_active()
    if vault is not None:
        try:
            return vault.load_quick_notes()
        except OSError as exc:
            raise RuntimeError(f"quick notes unreadable: {exc}") from exc
    if not _PATH.exists():
        return []
    try:
        data = json.loads(_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save(rows: list[dict]) -> None:
    vault = _vault_if_active()
    if vault is not None:
        vault.save_quick_notes(rows)
        return
    _PATH.parent.mkdir(parents=True, exist_ok=True)
    _PATH.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")


def notes(parameters: dict, player=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or "list").strip().lower()
    text = str(p.get("text") or "").strip()
    query = str(p.get("query") or text).strip()
    note_id = str(p.get("id") or "").strip()
    with _lock:
        try:
            rows = _load()
        except Exception as exc:
            return outcome.failed("notes", f"notes could not be read: {exc}")
        if action == "add":
            if not text:
                return outcome.failed("notes", "add needs the note text")
            nid = datetime.now().strftime("%Y%m%d%H%M%S")
            rows.append({"id": nid, "text": text[:2000], "updated": datetime.now().isoformat(timespec="seconds")})
            _save(rows)
            return outcome.done("notes", id=nid, saved=text[:80])
        if action == "list":
            if not rows:
                return "No notes yet."
            return "\n".join(f"{r['id']}: {r['text'][:200]}" for r in rows[-30:])
        if action == "search":
            hits = [r for r in rows if query.casefold() in r.get("text", "").casefold()]
            if not hits:
                return f"No notes match '{query}'."
            return "\n".join(f"{r['id']}: {r['text'][:200]}" for r in hits[-20:])
        if action == "delete":
            keep = [r for r in rows if r.get("id") != note_id and note_id not in r.get("text", "")]
            if len(keep) == len(rows):
                return outcome.failed("notes", "no note matched that id")
            _save(keep)
            return outcome.done("notes", deleted=note_id)
        return outcome.failed("notes", f"unknown action '{action}'")


TOOL = {
    "name": "notes",
    "description": "Local notes: add, list, search, delete. Use for 'note that', 'what did I note', shopping lists, follow-up reminders written down.",
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["add", "list", "search", "delete"]},
            "text": {"type": "STRING"},
            "query": {"type": "STRING"},
            "id": {"type": "STRING"},
        },
        "required": ["action"],
    },
    "handler": notes,
}
