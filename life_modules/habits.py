"""Habit tracking stored in ``Thói quen/<Habit>.md``.

Supports defining one or multiple habits ("track drinking water / gym / study English"),
daily check-ins by voice, current & best streak calculation, and weekly summaries.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from life_modules.storage import (
    DIR_HABITS,
    ensure_rewritable_note,
    valid_iso_date,
    MOCHI_END,
    MOCHI_START,
    clean_cell,
    fold_vi,
    parse_frontmatter,
    parse_md_table,
    read_note_safe,
    replace_mochi_block,
    resolve_vault_root,
    safe_rmw_note,
    sanitize_filename,
    split_mochi_block,
)


@dataclass
class HabitStatus:
    name: str
    rel_path: str
    checkins: list[tuple[str, str]]  # (YYYY-MM-DD, note)
    current_streak: int
    best_streak: int

    @property
    def total_checkins(self) -> int:
        return len(self.checkins)


def normalize_habit_name(raw: str) -> str:
    """Clean a habit name into a neat title-cased filename stem."""
    s = str(raw or "").strip()
    s = re.sub(r"^(?:track|habit|add habit|start tracking)\s+", "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"\s+", " ", s).strip(" .,;-/")
    if not s:
        raise ValueError("Habit name cannot be empty.")
    # Preserve capitalization of acronyms like English/SQL while title-casing lowercase words
    words = [w if any(c.isupper() for c in w[1:]) else w.capitalize() for w in s.split(" ")]
    return sanitize_filename(" ".join(words))


def split_habit_phrase(phrase: str) -> list[str]:
    """Split 'track drinking water / gym / study English' into ['Drinking Water', 'Gym', 'Study English']."""
    cleaned = re.sub(r"^(?:track|add habits?|start tracking)\s+", "", str(phrase or "").strip(), flags=re.IGNORECASE)
    parts = re.split(r"\s*(?:/|,|;|\band\b)\s*", cleaned, flags=re.IGNORECASE)
    out: list[str] = []
    seen: set[str] = set()
    for p in parts:
        p = p.strip(" .")
        if not p:
            continue
        name = normalize_habit_name(p)
        key = fold_vi(name)
        if key not in seen:
            seen.add(key)
            out.append(name)
    if not out:
        raise ValueError("Please provide at least one habit name.")
    return out


def compute_streaks(dates: list[str], ref_date: date | None = None) -> tuple[int, int]:
    """Return ``(current_streak, best_streak)`` from a list of YYYY-MM-DD check-in dates.

    A current streak stays alive if the latest check-in is today or yesterday.
    """
    unique: list[date] = sorted({date.fromisoformat(d) for d in dates if re.match(r"^\d{4}-\d{2}-\d{2}$", d)})
    if not unique:
        return 0, 0

    best = 1
    run = 1
    for i in range(1, len(unique)):
        if unique[i] == unique[i - 1] + timedelta(days=1):
            run += 1
            if run > best:
                best = run
        else:
            run = 1

    today = ref_date or datetime.now().date()
    date_set = set(unique)
    if today in date_set:
        cursor = today
    elif (today - timedelta(days=1)) in date_set:
        cursor = today - timedelta(days=1)
    else:
        return 0, best

    current = 0
    while cursor in date_set:
        current += 1
        cursor -= timedelta(days=1)
    return current, max(best, current)


def _habit_rel(name: str) -> str:
    return f"{DIR_HABITS}/{sanitize_filename(name)}.md"


def _habit_skeleton(name: str, today_str: str) -> str:
    return (
        f"---\n"
        f"category: habit\n"
        f"habit: {name}\n"
        f"created: {today_str}\n"
        f"updated: {today_str}\n"
        f"source: mochi\n"
        f"trust: trusted\n"
        f"---\n\n"
        f"# {name}\n\n"
        f"Notes & motivation (write freely here):\n\n"
        f"{MOCHI_START}\n"
        f"- Current streak: 0 days | Best streak: 0 days | Total check-ins: 0\n\n"
        f"| Date | Status | Note |\n"
        f"| --- | --- | --- |\n"
        f"{MOCHI_END}\n"
    )


def _parse_checkins_from_md(raw: str) -> list[tuple[str, str]]:
    _, inner, _ = split_mochi_block(raw)
    body = inner if inner is not None else raw
    by_date: dict[str, str] = {}
    for cols in parse_md_table(body, min_cols=3):
        d_str, status, note = cols
        if not valid_iso_date(d_str):
            continue
        if status.strip().lower() in ("skipped", "missed", "no"):
            continue
        by_date[d_str] = note
    return sorted(by_date.items())


def _render_habit_block(checkins: list[tuple[str, str]], ref_date: date | None = None) -> str:
    dates = [d for d, _ in checkins]
    cur_s, best_s = compute_streaks(dates, ref_date=ref_date)
    lines = [
        f"- Current streak: {cur_s} days | Best streak: {best_s} days | Total check-ins: {len(checkins)}",
        "",
        "| Date | Status | Note |",
        "| --- | --- | --- |",
    ]
    for d_str, note in sorted(checkins):
        lines.append(f"| {d_str} | Done | {clean_cell(note)} |")
    return "\n".join(lines)


def _find_existing_habit_rel(vault_root: Path, query: str, *, exact_only: bool = False) -> tuple[str, str] | None:
    """Match a habit name (exact or substring, accent-insensitive) in ``Thói quen/``."""
    habits_dir = vault_root / DIR_HABITS
    if not habits_dir.is_dir():
        return None
    want = fold_vi(query).strip()
    if not want:
        return None
    partial: list[tuple[str, str]] = []
    for p in sorted(habits_dir.glob("*.md")):
        name = unicodedata.normalize("NFC", p.stem)
        if name.startswith("_"):
            continue
        rel = f"{DIR_HABITS}/{name}.md"
        nf = fold_vi(name)
        if nf == want:
            return name, rel
        if want in nf or nf in want:
            partial.append((name, rel))
    if exact_only:
        return None
    return partial[0] if len(partial) == 1 else None


def define_habits(
    phrase_or_names: str | list[str],
    vault_root: Path | str | None = None,
) -> list[tuple[str, Path]]:
    """Create habit notes in ``Thói quen/`` (idempotent if already defined)."""
    root = resolve_vault_root(vault_root)
    names = (
        [normalize_habit_name(n) for n in phrase_or_names if str(n).strip()]
        if isinstance(phrase_or_names, list)
        else split_habit_phrase(phrase_or_names)
    )
    today_str = datetime.now().strftime("%Y-%m-%d")
    results: list[tuple[str, Path]] = []
    for name in names:
        existing = _find_existing_habit_rel(root, name, exact_only=True)
        if existing:
            ex_name, ex_rel = existing
            results.append((ex_name, root / ex_rel))
            continue
        rel = _habit_rel(name)
        path = safe_rmw_note(
            root,
            rel,
            lambda raw: raw,
            default_skeleton=_habit_skeleton(name, today_str),
        )
        results.append((name, path))
    return results


def check_in_habit(
    habit_name: str,
    check_date: str | None = None,
    note: str = "",
    vault_root: Path | str | None = None,
    ref_date: date | None = None,
) -> tuple[HabitStatus, Path]:
    """Record a check-in for a habit (auto-creating its note if not yet defined)."""
    root = resolve_vault_root(vault_root)
    d_str = date.fromisoformat(check_date or (ref_date or datetime.now().date()).isoformat()).isoformat()
    today_str = (ref_date or datetime.now().date()).isoformat()

    matched = _find_existing_habit_rel(root, habit_name)
    if matched:
        canonical_name, rel = matched
    else:
        canonical_name = normalize_habit_name(habit_name)
        rel = _habit_rel(canonical_name)

    updated_checkins: list[tuple[str, str]] = []

    def _transform(raw: str) -> str:
        skipped = ensure_rewritable_note(
            raw, ("Date", "Status", "Note"),
            lambda cols: cols[1].lower() in ("done", "skipped", "missed", "no"),
            habits=True,
        )
        existing = dict(_parse_checkins_from_md(raw))
        existing[d_str] = clean_cell(note) or existing.get(d_str, "")
        ordered = sorted(existing.items())
        updated_checkins[:] = ordered
        rendered = _render_habit_block(ordered, ref_date=ref_date or date.fromisoformat(d_str))
        retained = [row for row in skipped if row.strip("|").split("|")[0].strip() != d_str]
        if retained:
            rendered += "\n" + "\n".join(retained)
        return replace_mochi_block(
            raw,
            rendered,
            frontmatter_updates={"updated": today_str},
        )

    path = safe_rmw_note(
        root,
        rel,
        _transform,
        default_skeleton=_habit_skeleton(canonical_name, today_str),
    )
    cur_s, best_s = compute_streaks([d for d, _ in updated_checkins], ref_date=ref_date or date.fromisoformat(d_str))
    return HabitStatus(
        name=canonical_name,
        rel_path=rel,
        checkins=updated_checkins,
        current_streak=cur_s,
        best_streak=best_s,
    ), path


def list_habits(ref_date: date | None = None, vault_root: Path | str | None = None) -> list[HabitStatus]:
    """Return all habits in ``Thói quen/`` with their current & best streaks."""
    root = resolve_vault_root(vault_root)
    habits_dir = root / DIR_HABITS
    if not habits_dir.is_dir():
        return []
    out: list[HabitStatus] = []
    for p in sorted(habits_dir.glob("*.md")):
        name = unicodedata.normalize("NFC", p.stem)
        if name.startswith("_"):
            continue
        rel = f"{DIR_HABITS}/{name}.md"
        raw = read_note_safe(root, rel)
        meta, _ = parse_frontmatter(raw)
        display_name = str(meta.get("habit") or name).strip()
        checkins = _parse_checkins_from_md(raw)
        cur_s, best_s = compute_streaks([d for d, _ in checkins], ref_date=ref_date)
        out.append(HabitStatus(
            name=display_name,
            rel_path=rel,
            checkins=checkins,
            current_streak=cur_s,
            best_streak=best_s,
        ))
    return out


def weekly_habit_summary(
    week_start: date,
    week_end: date,
    vault_root: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Return per-habit check-in counts and streaks for an ISO week."""
    start_s, end_s = week_start.isoformat(), week_end.isoformat()
    out: list[dict[str, Any]] = []
    for h in list_habits(ref_date=week_end, vault_root=vault_root):
        in_week = [d for d, _ in h.checkins if start_s <= d <= end_s]
        out.append({
            "name": h.name,
            "days_done": len(in_week),
            "current_streak": h.current_streak,
            "best_streak": h.best_streak,
        })
    return out
