"""Hand a task to Claude Code or Antigravity, running headless on this Mac.

Each job starts only after the user's own yes (core/confirm.py). The agents run
in accept-edits mode: they may edit files in the project, and anything beyond
that follows their own permission settings. Never pass a skip-permissions flag.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from core import confirm, outcome

PROJECTS = Path.home() / "projects"
LOGS = Path(__file__).resolve().parent.parent / "memory" / "ai_jobs"
TIMEOUT = 45 * 60
_PATH = f"{Path.home()}/.local/bin:/opt/homebrew/bin:/usr/local/bin:{os.environ.get('PATH', '')}"
_NAMES = {"claude": "claude", "claude code": "claude", "antigravity": "antigravity",
          "anti-gravity": "antigravity", "agy": "antigravity", "gemini": "antigravity"}

# shortcut: jobs live in memory, so a restart forgets them (their output stays in
# LOGS); persist this list if jobs must survive a restart.
_jobs: list[dict] = []
_lock = threading.Lock()


def _key(name: str) -> str:
    return re.sub(r"[\W_]+", "", name.casefold())


def _folders(name: str) -> list[Path]:
    """Project folders whose name is `name`, however it was spoken."""
    root = PROJECTS.resolve()
    direct = (root / name).expanduser().resolve()
    if direct.is_dir() and root in direct.parents:
        return [direct]
    dirs = [d for pattern in ("*", "*/*") for d in root.glob(pattern)
            if d.is_dir() and not d.name.startswith(".")]
    return [d for d in dirs if _key(d.name) == _key(Path(name).name)]


def _command(agent: str, task: str, session: str) -> tuple[list[str], str]:
    """(argv, stdin). The task never becomes a separate argv item, so it cannot be read as a flag."""
    if agent == "claude":
        argv = ["claude", "-p", "--output-format", "json", "--permission-mode", "acceptEdits"]
        return argv + ([f"--resume={session}"] if session else []), task
    # Headless Antigravity CLI: `agy -p=<prompt>` (unlike claude, agy's -p takes
    # the prompt as its flag value, so `--output-format` must not immediately
    # follow a bare `-p`). Attaching with `-p=` keeps the prompt from ever being
    # parsed as a separate flag.
    argv = ["agy", "--output-format", "json", "--mode", "accept-edits"]
    if session:
        argv.append(f"--conversation={session}")
    argv.append(f"-p={task}")
    return argv, ""


def _parse(raw: str) -> dict:
    try:
        data = json.loads(raw)
    except ValueError:
        return {"text": raw.strip(), "session": "", "error": False}
    if not isinstance(data, dict):
        return {"text": raw.strip(), "session": "", "error": False}
    text = str(data.get("result") or data.get("response") or data.get("text") or "").strip()
    denied = data.get("denied_actions") or []
    is_err = bool(data.get("is_error"))
    if not text and denied:
        names = ", ".join(str(d.get("display_name") or d.get("action") or d) for d in denied if d)
        text = f"Blocked by headless permission policy ({names})."
        is_err = True
    return {"text": text or raw.strip(),
            "session": str(data.get("session_id") or data.get("conversation_id") or ""),
            "error": is_err}


def _git_summary(folder: str) -> str:
    try:
        res = subprocess.run(["git", "-C", folder, "status", "--short"],
                             capture_output=True, text=True, timeout=15)
        diff = subprocess.run(["git", "-C", folder, "diff", "--stat"],
                              capture_output=True, text=True, timeout=15)
        text = ((res.stdout or "") + "\n" + (diff.stdout or "")).strip()
        return ("Changed files:\n" + text[:1500]) if text else "No git changes detected."
    except Exception:
        return ""


def _pick_agent(spoken: str) -> str | None:
    if spoken:
        return _NAMES.get(spoken)
    if shutil.which("claude", path=_PATH):
        return "claude"
    if shutil.which("agy", path=_PATH):
        return "antigravity"
    return None


def _rate_limit(text: str) -> str:
    low = (text or "").lower()
    if not any(k in low for k in ("rate limit", "rate-limit", "5-hour", "5 hour", "usage limit", "hit your limit")):
        return ""
    reset = ""
    for line in (text or "").splitlines():
        if "reset" in line.lower() or "try again" in line.lower():
            reset = line.strip()[:180]
            break
    return reset or "Claude hit its rate limit. Try again after the limit resets."


def _fallback(job: dict, why: str) -> str:
    other = "antigravity" if shutil.which("agy", path=_PATH) else ""
    if other:
        try:
            argv, stdin = _command(other, job["task"], "")
            exe = shutil.which(argv[0], path=_PATH)
            if exe:
                res = subprocess.run([exe, *argv[1:]], input=stdin, cwd=job["folder"],
                                     capture_output=True, text=True, timeout=TIMEOUT,
                                     env={**os.environ, "PATH": _PATH})
                out = _parse(res.stdout)
                if res.returncode == 0 and out.get("text"):
                    return f"{why} Fell back to Antigravity.\n{out['text']}"
        except Exception as e:
            why = f"{why} Antigravity fallback failed: {e}"
    return (f"{why} Claude is rate-limited. Other paths: Antigravity if installed, "
            "or ask Mochi to edit the repo with code_agent.")


def _work(job: dict, player) -> None:
    try:
        argv, stdin = _command(job["agent"], job["task"], job["session"])
        exe = shutil.which(argv[0], path=_PATH)
        if not exe:
            raise RuntimeError(f"{argv[0]} is not installed")
        LOGS.mkdir(parents=True, exist_ok=True)
        res = subprocess.run([exe, *argv[1:]], input=stdin, cwd=job["folder"], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT,
                             env={**os.environ, "PATH": _PATH})
        (LOGS / f"{job['id']}.log").write_text(res.stdout + "\n--- stderr\n" + res.stderr, encoding="utf-8")
        blob = (res.stdout or "") + "\n" + (res.stderr or "")
        limited = _rate_limit(blob)
        if limited and job["agent"] == "claude":
            fallback = _fallback(job, limited)
            job["result"] = fallback
            job["status"] = "failed"
        else:
            out = _parse(res.stdout)
            job["session"] = out["session"] or job["session"]
            summary = out["text"] or res.stderr.strip()[-1500:]
            changed = _git_summary(job["folder"])
            job["result"] = (summary + ("\n\n" + changed if changed else "")).strip()
            job["status"] = "failed" if res.returncode or out["error"] else "done"
    except Exception as e:
        job["status"], job["result"] = "failed", f"{type(e).__name__}: {e}"
    if player:
        title = f"{job['agent']} · {Path(job['folder']).name} · {job['status']}"
        for call in (lambda: player.show_content(title, job["result"]),
                     lambda: player.request_say(
                         f"The {job['agent']} job in {Path(job['folder']).name} ended: {job['status']}. Tell the "
                         "user in one or two short sentences, in their language, what it reports, including "
                         "anything it could not do.\n" + outcome.untrusted("ai-agent", job["result"][:3000]))):
            try:
                call()
            except Exception as e:
                print(f"[AITeam] could not announce: {e}")


def _launch(agent: str, folder: Path, task: str, session: str, player) -> str:
    def run() -> str:
        with _lock:
            if any(j["status"] == "running" and j["folder"] == str(folder) for j in _jobs):
                return outcome.failed("ai_team", "an agent is already working in that folder")
            job = {"id": f"{time.strftime('%Y%m%d-%H%M%S')}-{len(_jobs)}", "agent": agent, "task": task,
                   "folder": str(folder), "session": session, "status": "running", "result": ""}
            folder.mkdir(exist_ok=True)
            _jobs.append(job)
        threading.Thread(target=_work, args=(job, player), daemon=True, name=f"ai-{agent}").start()
        return outcome.started("ai_team", agent=agent, folder=folder.name)

    return confirm.request(key="ai_team", title=f"Give {agent} a task in {folder.name}", detail=task, run=run)


def ai_team(parameters: dict, player=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or "").strip().lower()
    task = str(p.get("task") or "").strip()

    if action == "status":
        rows = [f"{j['agent']} in {Path(j['folder']).name}: {j['status']}\n{j['result'][:1500]}" for j in _jobs[-3:]]
        return outcome.untrusted("ai-agent", "\n\n".join(rows)) if rows else "No agent jobs since Mochi started."

    spoken = str(p.get("agent") or "").strip().lower()
    agent = _pick_agent(spoken) if action != "status" else _NAMES.get(spoken)
    if spoken and not _NAMES.get(spoken):
        return outcome.failed("ai_team", f"{spoken} has no command line here; use claude or antigravity")
    if not task:
        return outcome.failed("ai_team", "the task text is missing")

    if action == "reply":
        last = next((j for j in reversed(_jobs) if j["status"] != "running" and j["session"]
                     and agent in (None, j["agent"])), None)
        if last is None:
            return outcome.failed("ai_team", "there is no finished job to continue; use start")
        return _launch(last["agent"], Path(last["folder"]), task, last["session"], player)

    if action != "start":
        return outcome.failed("ai_team", f"unknown action '{action}'")
    if not agent:
        agent = _pick_agent("")
    if not agent:
        return outcome.ask("ai_team", "Claude Code or Antigravity? Neither CLI is installed.")
    name = str(p.get("project") or "").strip()
    if not _key(name):
        return outcome.ask("ai_team", "which project folder, or what should a new one be called?")
    found = _folders(name)
    if len(found) > 1:
        return outcome.ask("ai_team", "which folder is meant?",
                           matches=", ".join(str(f.relative_to(PROJECTS.resolve())) for f in found))
    if found:
        folder = found[0]
    elif p.get("new_project") is True:
        folder = PROJECTS.resolve() / re.sub(r"[\W_]+", "-", name.lower()).strip("-")
    else:
        return outcome.ask("ai_team", f"there is no project called {name}; should a new one be made?")
    return _launch(agent, folder, task, "", player)


TOOL = {
    "name": "ai_team",
    "behavior": "NON_BLOCKING",
    "scheduling": "WHEN_IDLE",
    "description": (
        "Your team of coding agents on this Mac: Claude Code and Antigravity (Gemini). Use it when the "
        "user wants something built, fixed or researched in a project, or says to give work to Claude or "
        "Antigravity. Runs headless: Claude Code (`claude -p`) or Antigravity CLI (`agy -p`). "
        "If the user does not name one, Claude Code is used when installed. "
        "When they ask which agent fits, recommend one with a reason first. start = a new "
        "job: write 'task' as a complete, self-contained English prompt with the goal, constraints and "
        "what done looks like. reply = continue the last finished job with the user's follow-up. status = "
        "how jobs are going. start and reply wait for the user's spoken yes: summarise the task aloud. "
        "The result is announced by itself. Grok and Muse cannot be reached."),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["start", "reply", "status"]},
            "agent": {"type": "STRING", "enum": ["claude", "antigravity"]},
            "project": {"type": "STRING", "description": "for start: project folder name under ~/projects"},
            "new_project": {"type": "BOOLEAN", "description": "true only when the user wants a new project"},
            "task": {"type": "STRING", "description": "for start and reply: the full prompt"},
        },
        "required": ["action"],
    },
    "handler": ai_team,
}
