"""Mochi working on a local repo: read, search, edit, test, summarise.

Risky commands (git push, delete, installs) wait for the owner's yes.
"""
from __future__ import annotations

from pathlib import Path

from core import confirm, outcome
from core import activity, code_workspace as cw
from core.skills import load as load_skill

_STATE = {"root": None}


def _root(p: dict) -> Path:
    raw = str(p.get("project") or p.get("path") or _STATE["root"] or "").strip()
    if not raw:
        guess = Path.home() / "projects"
        raise FileNotFoundError("which project folder?")
    root = cw.project_root(raw) if Path(raw).expanduser().exists() else None
    if root is None:
        # Allow a folder name under ~/projects
        cand = Path.home() / "projects" / raw
        root = cw.project_root(str(cand))
    _STATE["root"] = str(root)
    return root


def code_agent(parameters: dict, player=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or "status").strip().lower()
    try:
        if action == "open":
            root = _root(p)
            activity.record("code_agent", f"opened {root}")
            files = cw.list_files(root, limit=40)
            return outcome.done("code_agent", project=str(root), files=", ".join(files[:20]))

        if action == "skill":
            name = str(p.get("name") or p.get("skill") or "").strip()
            root = Path(_STATE["root"]) if _STATE["root"] else None
            skill = load_skill(name, root)
            if not skill:
                return outcome.failed("code_agent", f"no skill named {name}")
            if skill.get("blocked"):
                return outcome.failed("code_agent", skill.get("reason") or "skill blocked")
            return outcome.untrusted("skill", (skill.get("body") or "")[:6000])

        root = _root(p) if (p.get("project") or _STATE["root"]) else _root(p)

        if action == "list":
            return "\n".join(cw.list_files(root, p.get("glob") or "**/*"))
        if action == "read":
            return cw.read_file(root, str(p.get("file") or ""))
        if action == "search":
            hits = cw.search(root, str(p.get("query") or ""))
            return "\n".join(hits) if hits else "No matches."
        if action == "diff":
            return cw.unified_diff(root)
        if action == "edit":
            rel = str(p.get("file") or "")
            if p.get("content") is not None and not p.get("old"):
                diff = cw.write_file(root, rel, str(p.get("content")))
            else:
                diff = cw.apply_replace(root, rel, str(p.get("old") or ""), str(p.get("new") or ""))
            activity.record("code_agent", f"edited {rel}")
            if player:
                try:
                    player.show_content(f"Diff {rel}", diff[:6000])
                except Exception:
                    pass
            return outcome.done("code_agent", file=rel, diff=diff[:1500])
        if action in ("run", "test"):
            cmd = str(p.get("command") or "").strip()
            if action == "test" and not cmd:
                cmd = cw.detect_test_command(root)
            from core.policy import is_safe_command, shell_blocked
            blocked = shell_blocked(cmd)
            if blocked:
                return outcome.failed("code_agent", blocked)
            if cw.is_risky(cmd) or not is_safe_command(cmd):
                def run() -> str:
                    result = cw.run_command(root, cmd, timeout=int(p.get("timeout") or 180))
                    activity.record("code_agent", f"ran risky: {cmd}", code=result["returncode"])
                    return outcome.done("code_agent", command=cmd, code=result["returncode"],
                                        stdout=result["stdout"][-800:], stderr=result["stderr"][-400:])
                return confirm.request(key="code_agent_risky", title=f"Run: {cmd}",
                                       detail=str(root), run=run, same=f"run|{root}|{cmd}")
            result = cw.run_command(root, cmd, timeout=int(p.get("timeout") or 180))
            activity.record("code_agent", f"ran {cmd}", code=result["returncode"])
            status = outcome.done if result["returncode"] == 0 else outcome.failed
            if result["returncode"] == 0:
                return outcome.done("code_agent", command=cmd, stdout=result["stdout"][-1200:])
            return outcome.failed("code_agent", f"exit {result['returncode']}",
                                  command=cmd, stderr=(result["stderr"] or result["stdout"])[-800:])
        if action == "summarize":
            diff = cw.unified_diff(root)
            activity.record("code_agent", f"summarized {root}")
            return outcome.done("code_agent", project=str(root), changes=diff[:2000])
        return outcome.failed("code_agent", f"unknown action '{action}'")
    except FileNotFoundError as e:
        return outcome.ask("code_agent", str(e))
    except Exception as e:
        activity.record("code_agent", f"failed: {e}")
        return outcome.failed("code_agent", f"{type(e).__name__}: {e}")


TOOL = {
    "name": "code_agent",
    "description": (
        "Work on a local repo yourself, like a coding agent. open = choose the project. "
        "list/read/search = look around. edit = change a file (old+new, or full content) and get a diff. "
        "test = run the project's tests. run = a command; git push, deletes and installs wait for yes. "
        "diff/summarize = what changed. skill = load a SKILL.md by name. "
        "Iterate: if tests fail, read the error, edit, test again. Then summarize."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING",
                       "enum": ["open", "list", "read", "search", "edit", "run", "test",
                                "diff", "summarize", "skill", "status"]},
            "project": {"type": "STRING"},
            "path": {"type": "STRING"},
            "file": {"type": "STRING"},
            "query": {"type": "STRING"},
            "glob": {"type": "STRING"},
            "old": {"type": "STRING"},
            "new": {"type": "STRING"},
            "content": {"type": "STRING"},
            "command": {"type": "STRING"},
            "name": {"type": "STRING"},
            "skill": {"type": "STRING"},
            "timeout": {"type": "INTEGER"},
        },
        "required": ["action"],
    },
    "handler": code_agent,
}
