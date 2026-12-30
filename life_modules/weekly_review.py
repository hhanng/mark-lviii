"""Weekly review generator stored in ``Nhật ký/Tuần YYYY-Www.md``.

Aggregates the ISO week from:
- Daily notes (``Nhật ký/YYYY-MM-DD.md``)
- Modish Nail Bar work shifts (``Công việc/Modish ca làm.md``)
- Expenses (``Chi tiêu/YYYY-MM.md``)
- Habits (``Thói quen/*.md``)
- Project notes updated during the week (``Dự án/*.md``, skipping untrusted GitHub blocks)

Idempotent: re-running updates only ``<!-- mochi:start --> ... <!-- mochi:end -->``
without duplicating entries or overwriting owner reflections outside the block.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from life_modules.expenses import summarize_expenses
from life_modules.habits import weekly_habit_summary
from life_modules.shifts import WORKPLACE, get_week_shifts
from life_modules.storage import (
    DIR_DAILY,
    DIR_PROJECTS,
    MOCHI_END,
    MOCHI_START,
    parse_frontmatter,
    read_note_safe,
    replace_mochi_block,
    resolve_vault_root,
    safe_rmw_note,
    sanitize_external_text,
    split_github_block,
    split_mochi_block,
)


def iso_week_bounds(ref_date: date | None = None, week_str: str = "") -> tuple[str, date, date]:
    """Return ``('YYYY-Www', monday_date, sunday_date)``."""
    if week_str and re.match(r"^\d{4}-W\d{2}$", week_str.strip(), re.IGNORECASE):
        yr_s, wk_s = week_str.strip().upper().split("-W")
        mon = date.fromisocalendar(int(yr_s), int(wk_s), 1)
        sun = mon + timedelta(days=6)
        return f"{int(yr_s):04d}-W{int(wk_s):02d}", mon, sun

    ref = ref_date or datetime.now().date()
    iso = ref.isocalendar()
    mon = date.fromisocalendar(iso.year, iso.week, 1)
    sun = mon + timedelta(days=6)
    return f"{iso.year:04d}-W{iso.week:02d}", mon, sun


def _collect_daily_highlights(vault_root: Path, week_start: date, week_end: date) -> list[str]:
    highlights: list[str] = []
    cur = week_start
    while cur <= week_end:
        d_str = cur.isoformat()
        raw = read_note_safe(vault_root, f"{DIR_DAILY}/{d_str}.md")
        if raw:
            meta, body = parse_frontmatter(raw)
            if str(meta.get("trust", "")).lower() != "untrusted":
                day_lines: list[str] = []
                for ln in body.splitlines():
                    s = ln.strip()
                    if not s or s.startswith("#") or s.startswith(">") or s in (MOCHI_START, MOCHI_END):
                        continue
                    if s in ("-", "- [ ]", "*"):
                        continue
                    day_lines.append(sanitize_external_text(s.lstrip("-* ").strip()))
                    if len(day_lines) >= 3:
                        break
                if day_lines:
                    highlights.append(f"- [[{d_str}]]: " + " ; ".join(day_lines))
        cur += timedelta(days=1)
    return highlights


def _collect_project_updates(vault_root: Path, week_start: date, week_end: date) -> list[str]:
    proj_dir = vault_root / DIR_PROJECTS
    if not proj_dir.is_dir():
        return []
    start_s, end_s = week_start.isoformat(), week_end.isoformat()
    updates: list[str] = []
    for p in sorted(proj_dir.glob("*.md")):
        name = unicodedata.normalize("NFC", p.stem)
        if name.startswith("_"):
            continue
        raw = read_note_safe(vault_root, f"{DIR_PROJECTS}/{name}.md")
        if not raw:
            continue
        meta, body = parse_frontmatter(raw)
        if str(meta.get("trust", "")).lower() == "untrusted":
            continue
        upd = str(meta.get("updated") or "").strip()[:10]
        if not (start_s <= upd <= end_s):
            continue
        # Strip untrusted GitHub block so external PR/issue text never leaks into review summary
        gb_before, gb_inner, gb_after = split_github_block(body)
        clean_body = (gb_before + "\n" + gb_after) if gb_inner is not None else body
        before_m, _, _ = split_mochi_block(clean_body)
        snippet = ""
        for ln in before_m.splitlines():
            s = ln.strip()
            if s and not s.startswith("#") and not s.startswith(">") and s != "-":
                snippet = sanitize_external_text(s.lstrip("-* ").strip())[:120]
                break
        updates.append(f"- [[{name}]] (updated {upd})" + (f": {snippet}" if snippet else ""))
    return updates


def _review_skeleton(week_id: str, week_start: date, week_end: date, today_str: str) -> str:
    return (
        f"---\n"
        f"category: weekly_review\n"
        f"week: {week_id}\n"
        f"range: {week_start.isoformat()} to {week_end.isoformat()}\n"
        f"updated: {today_str}\n"
        f"source: mochi\n"
        f"trust: trusted\n"
        f"---\n\n"
        f"# Tuần {week_id}\n\n"
        f"## My Reflections\n"
        f"- Wins:\n"
        f"- Next week focus:\n\n"
        f"{MOCHI_START}\n"
        f"{MOCHI_END}\n"
    )


def generate_weekly_review(
    ref_date: date | None = None,
    week_str: str = "",
    vault_root: Path | str | None = None,
) -> dict[str, Any]:
    """Generate or idempotently update ``Nhật ký/Tuần YYYY-Www.md``."""
    root = resolve_vault_root(vault_root)
    week_id, week_start, week_end = iso_week_bounds(ref_date=ref_date, week_str=week_str)
    rel = f"{DIR_DAILY}/Tuần {week_id}.md"
    today_str = (ref_date or datetime.now().date()).isoformat()

    daily_highlights = _collect_daily_highlights(root, week_start, week_end)
    _, _, shifts, total_hours = get_week_shifts(ref_date=week_start, vault_root=root)
    exp_summary = summarize_expenses(period="week", ref_date=week_start, vault_root=root)
    habit_rows = weekly_habit_summary(week_start, week_end, vault_root=root)
    proj_updates = _collect_project_updates(root, week_start, week_end)

    lines: list[str] = [
        f"### Week Overview ({week_start.isoformat()} to {week_end.isoformat()})",
        "",
        f"### Work Shifts ({WORKPLACE})",
    ]
    if shifts:
        lines.append(f"- Total: **{total_hours:g} hours** across {len(shifts)} shift(s)")
        for s in shifts:
            lines.append(f"  - {s.date} ({s.day_name}): {s.start}–{s.end} ({s.hours:g}h)")
    else:
        lines.append("- No shifts logged this week.")

    lines.extend(["", "### Expenses (USD)"])
    if exp_summary["count"]:
        lines.append(f"- Total spent: **${exp_summary['total']:.2f}** ({exp_summary['count']} entries)")
        for cat, amt in exp_summary["by_category"]:
            lines.append(f"  - {cat}: ${amt:.2f}")
    else:
        lines.append("- No expenses logged this week.")

    lines.extend(["", "### Habits"])
    if habit_rows:
        for h in habit_rows:
            lines.append(
                f"- [[{h['name']}]]: {h['days_done']}/7 days "
                f"(current streak: {h['current_streak']}d, best: {h['best_streak']}d)"
            )
    else:
        lines.append("- No habits tracked yet.")

    lines.extend(["", "### Daily Notes"])
    lines.extend(daily_highlights or ["- No daily notes found for this week."])

    lines.extend(["", "### Projects"])
    lines.extend(proj_updates or ["- No project notes updated this week."])

    block_text = "\n".join(lines)

    def _transform(raw: str) -> str:
        return replace_mochi_block(raw, block_text, frontmatter_updates={"updated": today_str})

    path = safe_rmw_note(
        root,
        rel,
        _transform,
        default_skeleton=_review_skeleton(week_id, week_start, week_end, today_str),
    )

    return {
        "week": week_id,
        "rel_path": rel,
        "path": path,
        "shift_count": len(shifts),
        "total_hours": total_hours,
        "expense_total": exp_summary["total"],
        "expense_count": exp_summary["count"],
        "habit_count": len(habit_rows),
        "daily_count": len(daily_highlights),
        "project_count": len(proj_updates),
    }
