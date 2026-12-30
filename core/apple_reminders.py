"""Apple Reminders without an extra install.

Uses `remindctl` when it is on PATH. Otherwise talks to Reminders with
osascript. User text is passed as JSON in argv, never interpolated into the
script. Reminder titles that come back are untrusted data.
"""
from __future__ import annotations

import json
import platform
import shutil
import subprocess
from datetime import datetime

_TIMEOUT = 30

# Constant script. The only input is argv[0], a JSON object.
_JXA = r"""
function run(argv) {
  const input = JSON.parse(argv[0]);
  const app = Application("Reminders");
  app.includeStandardAdditions = true;
  const lists = app.lists();
  function listNamed(name) {
    if (!name) return app.defaultList();
    const hits = lists.filter(l => l.name() === name);
    if (!hits.length) throw new Error("no reminder list named " + name);
    return hits[0];
  }
  if (input.op === "lists") {
    return JSON.stringify(lists.map(l => l.name()));
  }
  if (input.op === "list") {
    const chosen = input.list ? [listNamed(input.list)] : lists;
    const out = [];
    chosen.forEach(list => {
      list.reminders().forEach(r => {
        if (r.completed()) return;
        let due = "";
        try {
          const d = r.dueDate();
          if (d) due = d.toISOString();
        } catch (e) {}
        if (input.due && due && due.slice(0, 10) !== input.due) return;
        if (input.due && !due) return;
        out.push({id: r.id(), title: r.name(), list: list.name(), due: due,
                  notes: (r.body() || ""), completed: false});
      });
    });
    return JSON.stringify(out);
  }
  if (input.op === "add") {
    const list = listNamed(input.list || "");
    const props = {name: input.title};
    if (input.notes) props.body = input.notes;
    if (input.due) props.dueDate = new Date(input.due);
    const made = app.Reminder(props);
    list.reminders.push(made);
    return JSON.stringify({ok: true, title: input.title, list: list.name()});
  }
  if (input.op === "complete") {
    const chosen = input.list ? [listNamed(input.list)] : lists;
    let found = null;
    chosen.forEach(list => {
      list.reminders().forEach(r => {
        if (found || r.completed()) return;
        if ((input.id && r.id() === input.id) || (!input.id && r.name() === input.title)) found = r;
      });
    });
    if (!found) throw new Error("no incomplete reminder matched");
    found.completed = true;
    return JSON.stringify({ok: true, title: found.name()});
  }
  throw new Error("unknown reminders op");
}
"""

FDA_VI = (
    "Mochi chưa được phép dùng Reminders. Mở System Settings > Privacy & Security > "
    "Automation, cho phép Mochi điều khiển Reminders, rồi thử lại."
)


class RemindersError(RuntimeError):
    pass


def _denied(text: str) -> bool:
    blob = (text or "").lower()
    return "-1743" in blob or "not authorized" in blob or "not authorised" in blob or "erraeeventnotpermitted" in blob.replace(" ", "")


def _run(argv: list[str], timeout: int = _TIMEOUT) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


def _osascript(payload: dict) -> object:
    if platform.system() != "Darwin" and not getattr(_osascript, "allow_non_darwin", False):
        raise RemindersError("Apple Reminders chỉ có trên macOS.")
    run = _run(["osascript", "-l", "JavaScript", "-e", _JXA, json.dumps(payload, ensure_ascii=False)])
    err = (run.stderr or "") + "\n" + (run.stdout or "")
    if run.returncode != 0:
        if _denied(err):
            raise RemindersError(FDA_VI)
        raise RemindersError((run.stderr or run.stdout or "Reminders failed")[:240])
    text = (run.stdout or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return text


def _remindctl(args: list[str]) -> str | None:
    exe = shutil.which("remindctl")
    if not exe:
        return None
    try:
        run = _run([exe, *args])
    except Exception:
        return None
    if run.returncode != 0:
        err = (run.stderr or "") + (run.stdout or "")
        if _denied(err):
            raise RemindersError(FDA_VI)
        return None
    return run.stdout or ""


def backend() -> str:
    return "remindctl" if shutil.which("remindctl") else "osascript"


def list_lists() -> list[str]:
    raw = _remindctl(["lists"])
    if raw is not None:
        names = [line.strip() for line in raw.splitlines() if line.strip()]
        if names:
            return names
    data = _osascript({"op": "lists"})
    return list(data or [])


def list_incomplete(list_name: str = "", due: str = "") -> list[dict]:
    # remindctl's plain listing has no due dates, so a date or list filter uses osascript.
    if not list_name and not due:
        raw = _remindctl(["list", "--incomplete"])
        if raw is not None:
            rows = []
            for line in raw.splitlines():
                title = line.strip()
                if title:
                    rows.append({"title": title, "list": "", "due": "", "notes": "", "completed": False})
            return rows
    data = _osascript({"op": "list", "list": list_name, "due": due})
    return list(data or [])


def add(title: str, due: str = "", notes: str = "", list_name: str = "") -> dict:
    title = (title or "").strip()
    if not title:
        raise RemindersError("Cần tên lời nhắc.")
    if _remindctl(["add", title]) is not None and not due and not notes and not list_name:
        return {"ok": True, "title": title, "backend": "remindctl"}
    data = _osascript({"op": "add", "title": title, "due": due, "notes": notes, "list": list_name})
    if isinstance(data, dict):
        data["backend"] = "osascript"
        return data
    return {"ok": True, "title": title, "backend": "osascript"}


def complete(title: str = "", reminder_id: str = "", list_name: str = "") -> dict:
    if not title and not reminder_id:
        raise RemindersError("Cần tên hoặc id của lời nhắc.")
    if title and _remindctl(["complete", title]) is not None:
        return {"ok": True, "title": title, "backend": "remindctl"}
    data = _osascript({"op": "complete", "title": title, "id": reminder_id, "list": list_name})
    if isinstance(data, dict):
        data["backend"] = "osascript"
        return data
    return {"ok": True, "title": title, "backend": "osascript"}


def due_today() -> list[dict]:
    today = datetime.now().astimezone().date().isoformat()
    rows = list_incomplete(due=today)
    # osascript filters by due date. remindctl text output has no dates, so keep
    # those rows only when the backend could not filter.
    return rows
