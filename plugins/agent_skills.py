"""Load and use installed Claude Code & Antigravity SKILL.md skills inside Mochi."""
from __future__ import annotations

import re
from pathlib import Path

_SKILL_ROOTS = [
    Path(__file__).resolve().parent.parent / "skills",
    Path.home() / ".claude" / "skills",
    Path.home() / ".agents" / "skills",
    Path.home() / ".gemini" / "config" / "skills",
    Path.home() / ".gemini" / "config" / "plugins" / "migrated-settings" / "skills",
]

PLUGIN = {
    "name": "agent_skills",
    "description": (
        "Discover and load Han Han's installed Claude Code & Antigravity skills (SKILL.md). "
        "action='list' (optional 'query'): list available skills and what each does (e.g. "
        "ffmpeg-skill, hyperframes, openmotion, gstack, cmo-advisor, graphify, imessage-hub-workflow). "
        "action='read' (with 'name'): load a skill's instructions so you can follow its exact workflow "
        "(or delegate execution to ai_team / ask_claude if it needs shell or MCP tools)."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["list", "read"],
                "description": "'list' to browse/search installed skills; 'read' to load a skill's SKILL.md",
            },
            "name": {
                "type": "STRING",
                "description": "Skill name for action='read' (e.g. 'gstack', 'ffmpeg-skill', 'cmo-advisor')",
            },
            "query": {
                "type": "STRING",
                "description": "Optional keyword filter for action='list'",
            },
        },
        "required": ["action"],
    },
}


def _parse_frontmatter(text: str) -> tuple[str, str]:
    """Return (name, description) from YAML frontmatter if present."""
    name, desc = "", ""
    m = re.match(r"^---\s*\n(.*?)\n---", text, re.DOTALL)
    if not m:
        return name, desc
    fm = m.group(1)
    nm = re.search(r"^name:\s*(.+)$", fm, re.MULTILINE)
    dm = re.search(r"^description:\s*(.+)$", fm, re.MULTILINE)
    if nm:
        name = nm.group(1).strip().strip("\"'")
    if dm:
        desc = dm.group(1).strip().strip("\"'")
    return name, desc


def _discover_skills() -> dict[str, dict]:
    """Map skill name -> {'path': Path, 'description': str}. Earlier roots win."""
    found: dict[str, dict] = {}
    for root in _SKILL_ROOTS:
        if not root.is_dir():
            continue
        for skill_md in sorted(root.glob("*/SKILL.md")):
            try:
                head = skill_md.read_text(encoding="utf-8", errors="replace")[:2000]
            except OSError:
                continue
            fm_name, fm_desc = _parse_frontmatter(head)
            key = (fm_name or skill_md.parent.name).strip()
            low = key.lower()
            if low in found:
                continue
            found[low] = {
                "name": key,
                "path": skill_md,
                "description": fm_desc[:180] or f"Skill at {skill_md.parent.name}",
            }
    return found


def run(parameters: dict, player=None, session_memory=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or "list").strip().lower()
    skills = _discover_skills()

    if action == "list":
        q = str(p.get("query") or "").strip().lower()
        items = list(skills.values())
        if q:
            items = [s for s in items if q in s["name"].lower() or q in s["description"].lower()]
        if not items:
            return f"No installed skills matched '{q}'." if q else "No installed skills found."
        lines = [f"- {s['name']}: {s['description']}" for s in items[:30]]
        more = f"\n(+{len(items) - 30} more)" if len(items) > 30 else ""
        return f"Installed skills ({len(items)}):\n" + "\n".join(lines) + more

    if action == "read":
        want = str(p.get("name") or "").strip().lower()
        if not want:
            return "Specify a skill name (call action='list' first)."
        hit = skills.get(want)
        if not hit:
            # Partial match fallback
            matches = [s for k, s in skills.items() if want in k]
            if len(matches) == 1:
                hit = matches[0]
            elif matches:
                return "Multiple skills match: " + ", ".join(s["name"] for s in matches[:8])
            else:
                return f"Skill '{want}' not found. Available: " + ", ".join(s["name"] for s in list(skills.values())[:25])
        try:
            content = hit["path"].read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            return f"Could not read skill '{hit['name']}': {e}"
        if len(content) > 6000:
            content = content[:6000] + "\n...[truncated]..."
        return f"[SKILL: {hit['name']}]\n{content}"

    return f"Unknown action '{action}'. Use 'list' or 'read'."
