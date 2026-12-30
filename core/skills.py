"""Load SKILL.md files in the Claude Code / Antigravity layout, on demand.

Search roots (first hit wins for a given skill name):
    ./skills, ./.agents/skills, ~/.claude/skills, ~/.gemini/skills,
    plus any extra folders in config skills_dirs.
"""
from __future__ import annotations

import re
from pathlib import Path

_NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")


def _cfg_dirs() -> list[Path]:
    try:
        from memory.config_manager import load_api_keys
        extra = load_api_keys().get("skills_dirs") or []
    except Exception:
        extra = []
    if isinstance(extra, str):
        extra = [extra]
    return [Path(p).expanduser() for p in extra if str(p).strip()]


def roots(project: Path | None = None) -> list[Path]:
    base = Path(__file__).resolve().parent.parent
    found = [
        base / "skills",
        base / ".agents" / "skills",
        Path.home() / ".claude" / "skills",
        Path.home() / ".gemini" / "skills",
        Path.home() / ".agents" / "skills",
    ]
    if project:
        found = [project / "skills", project / ".agents" / "skills",
                 project / ".claude" / "skills"] + found
    found.extend(_cfg_dirs())
    out, seen = [], set()
    for p in found:
        key = str(p)
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _parse(text: str) -> tuple[dict, str]:
    meta, body = {}, text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            header = text[3:end]
            body = text[end + 4:].lstrip("\n")
            for line in header.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    return meta, body


def discover(project: Path | None = None) -> list[dict]:
    skills = []
    seen = set()
    for root in roots(project):
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("SKILL.md")):
            try:
                resolved = path.resolve()
                if path.is_symlink() or root.resolve() not in resolved.parents:
                    continue
            except OSError:
                continue
            name = path.parent.name
            if name in seen or not _NAME.match(name):
                continue
            try:
                meta, body = _parse(path.read_text(encoding="utf-8"))
            except OSError:
                continue
            seen.add(name)
            skills.append({
                "name": meta.get("name") or name,
                "description": meta.get("description") or body.splitlines()[0][:160] if body else "",
                "path": str(path),
            })
    return skills


def scan_skill(path: str) -> dict:
    """Optional NVIDIA SkillSpector static scan. Missing scanner is not a failure."""
    import shutil
    import subprocess
    exe = shutil.which("skillspector")
    if not exe:
        return {"scanned": False, "reason": "skillspector is not installed"}
    try:
        res = subprocess.run([exe, "scan", path, "--no-llm", "--format", "json"],
                             capture_output=True, text=True, timeout=40)
        return {"scanned": True, "ok": res.returncode == 0,
                "report": (res.stdout or res.stderr or "")[:2000]}
    except Exception as e:
        return {"scanned": False, "reason": str(e)}


def load(name: str, project: Path | None = None) -> dict | None:
    want = (name or "").strip()
    if not want:
        return None
    for skill in discover(project):
        if skill["name"].casefold() == want.casefold() or Path(skill["path"]).parent.name.casefold() == want.casefold():
            text = Path(skill["path"]).read_text(encoding="utf-8")
            meta, body = _parse(text)
            scan = scan_skill(skill["path"])
            if scan.get("scanned") and not scan.get("ok"):
                return {**skill, "body": "", "meta": meta, "blocked": True,
                        "scan": scan, "reason": "SkillSpector flagged this skill"}
            return {**skill, "body": body, "meta": meta, "scan": scan}
    return None
