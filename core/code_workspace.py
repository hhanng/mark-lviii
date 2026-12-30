"""Local repo workspace for Mochi's own coding-agent mode.

Reads, searches, diffs and edits stay inside the chosen project. Risky steps
(git push, deleting files, package installs) are flagged for confirmation.
"""
from __future__ import annotations

import difflib
import os
import re
import subprocess
from pathlib import Path

_SKIP_DIR = {".git", "node_modules", "venv", ".venv", "__pycache__", "dist", "build"}
_RISKY = re.compile(
    r"(^|[;&|]\s*)(git\s+push|rm\s|del\s|Remove-Item|pip\s+install|npm\s+install|"
    r"pnpm\s+install|yarn\s+add|brew\s+install|apt(-get)?\s+install)",
    re.I,
)


def project_root(path: str) -> Path:
    root = Path(path).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"not a folder: {root}")
    return root


def inside(root: Path, rel: str) -> Path:
    # Compare real paths. On macOS the temp dir is reached through /var, which
    # is a symlink to /private/var, so an unresolved root would look "outside".
    root = Path(root).resolve()
    target = (root / rel).resolve() if not Path(rel).is_absolute() else Path(rel).resolve()
    if target != root and root not in target.parents:
        raise PermissionError("path is outside the project")
    return target


def list_files(root: Path, glob: str = "**/*", limit: int = 200) -> list[str]:
    out = []
    for p in root.glob(glob):
        if any(part in _SKIP_DIR for part in p.parts):
            continue
        if p.is_file():
            out.append(str(p.relative_to(root)))
        if len(out) >= limit:
            break
    return out


def read_file(root: Path, rel: str, max_chars: int = 20000) -> str:
    path = inside(root, rel)
    text = path.read_text(encoding="utf-8", errors="replace")
    return text[:max_chars]


def search(root: Path, query: str, limit: int = 40) -> list[str]:
    hits = []
    q = query.lower()
    for rel in list_files(root, limit=800):
        path = root / rel
        try:
            if path.stat().st_size > 400_000:
                continue
            for i, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if q in line.lower():
                    hits.append(f"{rel}:{i}:{line.strip()[:160]}")
                    if len(hits) >= limit:
                        return hits
        except OSError:
            continue
    return hits


def write_file(root: Path, rel: str, content: str) -> str:
    path = inside(root, rel)
    old = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    diff = "".join(difflib.unified_diff(
        old.splitlines(True), content.splitlines(True),
        fromfile=f"a/{rel}", tofile=f"b/{rel}", n=2))
    return diff[:8000] or f"wrote {rel} (no textual diff)"


def apply_replace(root: Path, rel: str, old: str, new: str) -> str:
    path = inside(root, rel)
    text = path.read_text(encoding="utf-8")
    if old not in text:
        raise ValueError(f"could not find the old text in {rel}")
    if text.count(old) > 1:
        raise ValueError(f"old text is not unique in {rel}")
    return write_file(root, rel, text.replace(old, new, 1))


def unified_diff(root: Path) -> str:
    try:
        res = subprocess.run(["git", "-C", str(root), "diff", "--stat"],
                             capture_output=True, text=True, timeout=20)
        status = subprocess.run(["git", "-C", str(root), "status", "--short"],
                                capture_output=True, text=True, timeout=20)
        return ((status.stdout or "") + "\n" + (res.stdout or "")).strip() or "no changes"
    except Exception as e:
        return f"diff unavailable: {e}"


def is_risky(command: str) -> bool:
    return bool(_RISKY.search(command or ""))


def run_command(root: Path, command: str, timeout: int = 120) -> dict:
    from core.policy import argv
    command = (command or "").strip()
    if not command:
        raise ValueError("empty command")
    res = subprocess.run(argv(command), shell=False, cwd=str(root), capture_output=True,
                         text=True, timeout=timeout, env={**os.environ})
    return {"returncode": res.returncode, "stdout": (res.stdout or "")[-4000:],
            "stderr": (res.stderr or "")[-2000:]}


def detect_test_command(root: Path) -> str:
    if (root / "tools").is_dir() and list((root / "tools").glob("test_*.py")):
        return "python tools/test_voice_team.py"
    if (root / "pytest.ini").exists() or (root / "pyproject.toml").exists():
        return "python -m pytest -q"
    if (root / "package.json").exists():
        return "npm test --silent"
    return "python -m pytest -q"
