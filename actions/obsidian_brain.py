"""Obsidian Brain tool: daily notes, people profiles, Inbox triage, study flashcards,
GitHub project notes, internship tracker, and full-vault search.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from typing import Any

from core import confirm, outcome, secguard
from memory.memory_manager import get_vault, search_memory
from memory.obsidian_vault import (
    DIR_MOCHI,
    contains_phone_number,
)


def _require_vault():
    vault = get_vault(create_if_missing=True)
    if vault is None:
        raise RuntimeError("Obsidian vault is disabled or unavailable")
    return vault


def _gh_json(args: list[str]) -> Any:
    exe = shutil.which("gh")
    if not exe:
        raise RuntimeError("gh CLI is not installed")
    res = subprocess.run([exe, *args], capture_output=True, text=True, timeout=30)
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or "gh failed")[:200])
    return json.loads(res.stdout or "[]")


def _sync_github(vault, repo: str = "") -> str:
    repos_to_sync: list[tuple[str, str]] = []
    if repo:
        repos_to_sync.append((repo, f"https://github.com/{repo}" if "/" in repo else ""))
    else:
        raw_repos = _gh_json(["repo", "list", "--limit", "8", "--json", "nameWithOwner,url"])
        for r in raw_repos or []:
            nwo = str(r.get("nameWithOwner") or "").strip()
            if nwo:
                repos_to_sync.append((nwo, str(r.get("url") or "")))

    if not repos_to_sync:
        return outcome.failed("obsidian_brain", "no GitHub repos found to sync")

    updated_notes: list[str] = []
    for nwo, url in repos_to_sync:
        try:
            prs = _gh_json(["pr", "list", "-R", nwo, "--limit", "10", "--json", "number,title,url"])
        except Exception:
            prs = []
        try:
            issues = _gh_json(["issue", "list", "-R", nwo, "--limit", "10", "--json", "number,title,url"])
        except Exception:
            issues = []
        try:
            runs = _gh_json(["run", "list", "-R", nwo, "--limit", "5", "--json", "name,displayTitle,status,conclusion"])
        except Exception:
            runs = []
        path = vault.sync_github_repo_note(nwo, prs=prs, issues=issues, ci_runs=runs, repo_url=url)
        updated_notes.append(path.name)

    return outcome.done("obsidian_brain", synced=len(updated_notes), notes=", ".join(updated_notes))


def _study_quiz(vault, topic: str, max_cards: int, player=None) -> str:
    quiz_topic, cards = vault.extract_flashcards(topic=topic, max_cards=max_cards)
    if not cards:
        avail = [n["title"] for n in vault.list_study_notes()]
        hint = f" Available study notes in Học/: {', '.join(avail)}" if avail else " No notes in Học/ yet."
        return outcome.failed("obsidian_brain", f"no flashcards found for '{topic or 'any'}'.{hint}")

    # Convert to player.show_quiz format: list of {q, a} (plus open-ended or choices)
    quiz_items = [{"q": c["q"], "a": c["a"]} for c in cards]
    shown = False
    if player is not None and hasattr(player, "show_quiz"):
        try:
            player.show_quiz(quiz_topic, quiz_items)
            shown = True
        except Exception:
            shown = False

    lines = [f"Flashcards for '{quiz_topic}' ({len(cards)} cards, hud_quiz={shown}):"]
    for idx, c in enumerate(cards, 1):
        lines.append(f"{idx}. Q: {c['q']} | A: {c['a']} (note: Học/{c['source']}.md)")
    return "\n".join(lines)


def obsidian_brain(parameters: dict, player=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or "search").strip().lower()
    try:
        vault = _require_vault()

        if action == "search":
            query = str(p.get("query") or "").strip()
            limit = int(p.get("limit") or 8)
            return search_memory(query, limit=limit)

        if action == "daily_briefing":
            text = str(p.get("text") or "").strip()
            if not text:
                return outcome.failed("obsidian_brain", "daily_briefing requires text")
            path = vault.log_morning_briefing(text, date_str=str(p.get("date") or "") or None)
            return outcome.done("obsidian_brain", note=vault.rel_path(path))

        if action == "evening_summary":
            text = str(p.get("text") or "").strip()
            if not text:
                return outcome.failed("obsidian_brain", "evening_summary requires text")
            path = vault.log_evening_summary(text, date_str=str(p.get("date") or "") or None)
            return outcome.done("obsidian_brain", note=vault.rel_path(path))

        if action == "person":
            if secguard.is_turn_tainted():
                return outcome.failed(
                    "obsidian_brain",
                    "cannot update person profile while turn is tainted by untrusted content; ask the owner directly",
                )
            name = str(p.get("name") or "").strip()
            if not name:
                return outcome.failed("obsidian_brain", "person requires name")
            raw_note = str(p.get("text") or "")
            had_phone = contains_phone_number(raw_note) or contains_phone_number(str(p.get("relationship") or ""))
            aliases = p.get("aliases")
            if isinstance(aliases, str):
                aliases = [a.strip() for a in aliases.split(",") if a.strip()]
            path = vault.upsert_person_note(
                name=name,
                note_text=raw_note,
                contact_name=str(p.get("contact_name") or name),
                aliases=aliases if isinstance(aliases, list) else None,
                relationship=str(p.get("relationship") or ""),
            )
            extra = " (phone number scrubbed; numbers always come from Contacts/Hub)" if had_phone else ""
            return outcome.done("obsidian_brain", note=vault.rel_path(path)) + extra

        if action == "inbox_list":
            items = vault.list_inbox_items()
            secguard.note_untrusted_result()
            if not items:
                return outcome.done("obsidian_brain", inbox="empty")
            parts = []
            for it in items[:15]:
                parts.append(f"### Inbox/{it['filename']}\n{it['content'][:800]}")
            return outcome.untrusted("obsidian_inbox", "\n\n".join(parts))

        if action == "inbox_file":
            filename = str(p.get("filename") or "").strip()
            target_folder = str(p.get("folder") or DIR_MOCHI).strip()
            target_note = str(p.get("note") or p.get("name") or "").strip()
            summary = str(p.get("text") or "").strip()
            if not filename or not target_note or not summary:
                return outcome.failed("obsidian_brain", "inbox_file requires filename, note, and text (summary)")

            def _do_file() -> str:
                path = vault.file_inbox_item(
                    filename=filename,
                    target_folder=target_folder,
                    target_note=target_note,
                    summary=summary,
                    archive=bool(p.get("archive", True)),
                )
                return outcome.done("obsidian_brain", filed_to=vault.rel_path(path), source=f"Inbox/{filename}")

            if secguard.is_turn_tainted():
                return confirm.request(
                    key="obsidian_inbox_file",
                    title=f"File Inbox/{filename} -> {target_folder}/{target_note}",
                    detail=f"Summary: {summary[:180]}",
                    run=_do_file,
                    same=f"inbox_file|{filename}|{target_folder}|{target_note}",
                )
            return _do_file()

        if action == "study_quiz":
            topic = str(p.get("topic") or p.get("query") or "").strip()
            max_cards = max(1, min(12, int(p.get("limit") or 8)))
            return _study_quiz(vault, topic, max_cards, player=player)

        if action == "sync_github":
            repo = str(p.get("repo") or "").strip()
            return _sync_github(vault, repo=repo)

        if action == "internship_update":
            if secguard.is_turn_tainted():
                return outcome.failed(
                    "obsidian_brain",
                    "cannot update Internship Tracker while turn is tainted; confirm with owner first",
                )
            company = str(p.get("company") or "").strip()
            role = str(p.get("role") or "Software Engineer Intern").strip()
            if not company:
                return outcome.failed("obsidian_brain", "internship_update requires company")
            path = vault.update_internship_tracker(
                company=company,
                role=role,
                status=str(p.get("status") or "Applied"),
                applied_date=str(p.get("date") or ""),
                link=str(p.get("link") or ""),
                notes=str(p.get("text") or ""),
            )
            return outcome.done("obsidian_brain", note=vault.rel_path(path), company=company, role=role)

        if action == "internship_list":
            rows = vault.list_internships()
            if not rows:
                return "Internship Tracker is currently empty."
            lines = [f"- {r['company']} — {r['role']} [{r['status']}] ({r['date']})" for r in rows]
            return "Internship Tracker (Dự án/Internship Tracker.md):\n" + "\n".join(lines)

        return outcome.failed("obsidian_brain", f"unknown action '{action}'")
    except Exception as e:
        return outcome.failed("obsidian_brain", f"{type(e).__name__}: {e}")


TOOL = {
    "name": "obsidian_brain",
    "description": (
        "Interact with Mochi's Obsidian Brain vault: search notes across the vault (with note names), "
        "log morning briefing or evening summary to today's Daily Note (Nhật ký/), "
        "update people profiles in Người/ (never storing phone numbers), "
        "read/triage untrusted Inbox/ notes into trusted notes with source attribution, "
        "run study flashcards/quizzes from Học/, sync GitHub PRs/issues to Dự án/, "
        "and update/list the Internship Tracker."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": [
                    "search",
                    "daily_briefing",
                    "evening_summary",
                    "person",
                    "inbox_list",
                    "inbox_file",
                    "study_quiz",
                    "sync_github",
                    "internship_update",
                    "internship_list",
                ],
            },
            "query": {"type": "STRING"},
            "topic": {"type": "STRING"},
            "text": {"type": "STRING"},
            "date": {"type": "STRING"},
            "name": {"type": "STRING"},
            "contact_name": {"type": "STRING"},
            "relationship": {"type": "STRING"},
            "aliases": {"type": "STRING", "description": "Comma-separated aliases for a person"},
            "filename": {"type": "STRING"},
            "folder": {"type": "STRING"},
            "note": {"type": "STRING"},
            "repo": {"type": "STRING"},
            "company": {"type": "STRING"},
            "role": {"type": "STRING"},
            "status": {"type": "STRING"},
            "link": {"type": "STRING"},
            "limit": {"type": "INTEGER"},
        },
        "required": ["action"],
    },
    "handler": obsidian_brain,
}
