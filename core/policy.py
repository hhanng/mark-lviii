"""Command policy for Mochi's own shell and file tools.

Only the owner's words authorize a risky action. Untrusted tool output cannot
widen this list.
"""
from __future__ import annotations

import re
import shlex

_META = re.compile(r"[;&|`$<>\n]|\$\(|\|\|")
_TEST = re.compile(
    r"^(python3? -m pytest\b|python3? tools/test_[\w]+\.py\b|npm test\b|pytest\b)",
    re.I,
)
_READ = re.compile(r"^(git (status|diff|log)\b|ls\b|pwd\b)", re.I)


def shell_blocked(command: str) -> str:
    text = (command or "").strip()
    if not text:
        return "empty command"
    if _META.search(text):
        return "shell metacharacters are not allowed"
    return ""


def is_safe_command(command: str) -> bool:
    if shell_blocked(command):
        return False
    return bool(_TEST.search(command.strip()) or _READ.search(command.strip()))


def argv(command: str) -> list[str]:
    why = shell_blocked(command)
    if why:
        raise ValueError(why)
    return shlex.split(command)
