"""Modish Nail Bar work shift tracking stored in ``Công việc/Modish ca làm.md``.

Supports natural-language shift phrases ("I work Saturday 10 to 6"), adding,
editing, removing, listing shifts, querying the next upcoming shift, weekly
hour totals, and optional evening-before reminders via ``actions/reminder.py``.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import replace
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from life_modules.storage import (
    MOCHI_END,
    ensure_rewritable_note,
    valid_iso_date,
    MOCHI_START,
    SHIFTS_REL,
    _storage_lock,
    atomic_write_text,
    clean_cell,
    parse_md_table,
    read_note_safe,
    replace_mochi_block,
    resolve_vault_root,
    safe_rmw_note,
    split_mochi_block,
)

WORKPLACE = "Modish Nail Bar"
ROLE = "Receptionist"
_REMINDERS_STATE_FILE = ".mochi_shift_reminders.json"

_WEEKDAYS = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

_TIME_RANGE_RE = re.compile(
    r"(?P<sh>\d{1,2})(?::(?P<sm>\d{2}))?\s*(?P<sap>am|pm)?\s*"
    r"(?:to|-|–|—|until|til)\s*"
    r"(?P<eh>\d{1,2})(?::(?P<em>\d{2}))?\s*(?P<eap>am|pm)?\b",
    re.IGNORECASE,
)


@dataclass
class Shift:
    date: str        # YYYY-MM-DD
    start: str       # HH:MM (24h)
    end: str         # HH:MM (24h)
    hours: float
    note: str = ""

    @property
    def day_name(self) -> str:
        return date.fromisoformat(self.date).strftime("%a")

    def start_dt(self) -> datetime:
        d = date.fromisoformat(self.date)
        hh, mm = map(int, self.start.split(":"))
        return datetime.combine(d, time(hh, mm))

    def end_dt(self) -> datetime:
        d = date.fromisoformat(self.date)
        hh, mm = map(int, self.end.split(":"))
        return datetime.combine(d, time(hh, mm))


def _to_24h(hour: int, minute: int, ampm: str | None) -> tuple[int, int]:
    if not (0 <= minute <= 59):
        raise ValueError(f"Invalid minute: {minute}")
    if ampm:
        ap = ampm.lower()
        if not (1 <= hour <= 12):
            raise ValueError(f"Invalid 12-hour clock value: {hour}")
        if ap == "am":
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12
    else:
        if not (0 <= hour <= 23):
            raise ValueError(f"Invalid hour: {hour}")
    return hour, minute


def parse_time_range(text: str) -> tuple[str, str, float]:
    """Parse a shift time range like '10 to 6', '9:30am - 5:30pm', '10:00-18:00'."""
    m = _TIME_RANGE_RE.search(str(text or ""))
    if not m:
        raise ValueError("Could not find a shift time range (e.g. '10 to 6' or '09:30-17:30').")

    sh, sm = int(m.group("sh")), int(m.group("sm") or 0)
    eh, em = int(m.group("eh")), int(m.group("em") or 0)
    sap = m.group("sap")
    eap = m.group("eap")

    sh24, sm24 = _to_24h(sh, sm, sap)
    eh24, em24 = _to_24h(eh, em, eap)

    # Smart PM inference for typical daytime/evening salon shifts when AM/PM is omitted
    # and input uses 12-hour style hours (<= 12):
    # e.g. "10 to 6" -> 10:00 to 18:00; "11 to 7" -> 11:00 to 19:00; "1 to 7" -> 13:00 to 19:00
    # Explicit 24-hour start hours (>= 13) are never shifted so "18:00 to 10:00" is rejected.
    if not sap and not eap and sh24 <= 12:
        if 1 <= sh24 <= 7 and 1 <= eh24 <= 11 and sh24 < eh24:
            sh24 += 12
            eh24 += 12
        elif eh24 <= sh24 and eh24 <= 11:
            eh24 += 12
    elif sap and not eap:
        if eh24 <= sh24 and eh24 <= 11:
            eh24 += 12
    elif eap and not sap:
        if sh24 > eh24 and sh24 <= 11 and eap.lower() == "pm":
            pass
        elif sh24 < 7 and eap.lower() == "pm" and (sh24 + 12) < eh24:
            sh24 += 12

    start_mins = sh24 * 60 + sm24
    end_mins = eh24 * 60 + em24
    if end_mins <= start_mins:
        raise ValueError(f"Shift end ({eh24:02d}:{em24:02d}) must be after start ({sh24:02d}:{sm24:02d}).")

    hours = round((end_mins - start_mins) / 60.0, 2)
    if hours > 18:
        raise ValueError(f"Shift duration ({hours}h) looks unrealistically long.")
    return f"{sh24:02d}:{sm24:02d}", f"{eh24:02d}:{em24:02d}", hours


def parse_shift_date(text: str, ref_date: date | None = None) -> str:
    """Parse a date expression ('today', 'tomorrow', 'Saturday', '2026-12-31', 'Dec 31')."""
    base = ref_date or datetime.now().date()
    s = str(text or "").strip()
    low = s.lower()

    # 1. Explicit ISO YYYY-MM-DD
    iso_m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", s)
    if iso_m:
        d = date(int(iso_m.group(1)), int(iso_m.group(2)), int(iso_m.group(3)))
        return d.isoformat()

    # 2. MM/DD or MM/DD/YYYY
    slash_m = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", s)
    if slash_m:
        mo, dy = int(slash_m.group(1)), int(slash_m.group(2))
        yr_raw = slash_m.group(3)
        yr = base.year if not yr_raw else (2000 + int(yr_raw) if len(yr_raw) == 2 else int(yr_raw))
        d = date(yr, mo, dy)
        if not yr_raw and d < base - timedelta(days=30):
            d = date(yr + 1, mo, dy)
        return d.isoformat()

    # 3. Month name + day (e.g. "Dec 31", "January 4")
    mon_m = re.search(
        r"\b(" + "|".join(_MONTHS.keys()) + r")\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?\b",
        low,
    )
    if mon_m:
        mo = _MONTHS[mon_m.group(1)]
        dy = int(mon_m.group(2))
        yr = int(mon_m.group(3)) if mon_m.group(3) else base.year
        d = date(yr, mo, dy)
        if not mon_m.group(3) and d < base - timedelta(days=30):
            d = date(yr + 1, mo, dy)
        return d.isoformat()

    # 4. Relative keywords
    if re.search(r"\btoday\b", low):
        return base.isoformat()
    if re.search(r"\btomorrow\b", low):
        return (base + timedelta(days=1)).isoformat()
    if re.search(r"\byesterday\b", low):
        return (base - timedelta(days=1)).isoformat()

    # 5. Weekday ("Saturday", "next Monday", "this Friday")
    wd_m = re.search(r"\b(?:(next|this)\s+)?(" + "|".join(_WEEKDAYS.keys()) + r")\b", low)
    if wd_m:
        qual = (wd_m.group(1) or "").lower()
        target_wd = _WEEKDAYS[wd_m.group(2)]
        delta = (target_wd - base.weekday()) % 7
        if qual == "next" and delta == 0:
            delta = 7
        return (base + timedelta(days=delta)).isoformat()

    raise ValueError("Could not determine shift date (try a weekday like 'Saturday' or 'YYYY-MM-DD').")


def parse_shift_phrase(phrase: str, ref_date: date | None = None) -> Shift:
    """Parse a natural-language phrase like 'I work Saturday 10 to 6' into a Shift."""
    d_iso = parse_shift_date(phrase, ref_date=ref_date)
    time_text = re.sub(r"(?<!\w)\d{4}-\d{2}-\d{2}(?!\w)", " ", str(phrase or ""))
    start, end, hours = parse_time_range(time_text)
    return Shift(date=d_iso, start=start, end=end, hours=hours)


def _skeleton(today_str: str) -> str:
    return (
        f"---\n"
        f"category: work\n"
        f"workplace: {WORKPLACE}\n"
        f"role: {ROLE}\n"
        f"updated: {today_str}\n"
        f"source: mochi\n"
        f"trust: trusted\n"
        f"---\n\n"
        f"# {WORKPLACE} — Ca làm\n\n"
        f"Ghi chú công việc của bạn (viết tự do ở đây):\n\n"
        f"{MOCHI_START}\n"
        f"| Date | Day | Start | End | Hours | Note |\n"
        f"| --- | --- | --- | --- | --- | --- |\n"
        f"{MOCHI_END}\n"
    )


def _parse_shifts_from_md(raw: str) -> list[Shift]:
    _, inner, _ = split_mochi_block(raw)
    body = inner if inner is not None else raw
    shifts: list[Shift] = []
    for cols in parse_md_table(body, min_cols=6):
        d_str, _day, start, end, hrs_s, note = cols
        if not valid_iso_date(d_str):
            continue
        try:
            hrs = float(hrs_s)
        except ValueError:
            hrs = 0.0
        shifts.append(Shift(date=d_str, start=start, end=end, hours=hrs, note=note))
    shifts.sort(key=lambda s: (s.date, s.start))
    return shifts


def _render_shifts_table(shifts: list[Shift]) -> str:
    ordered = sorted(shifts, key=lambda s: (s.date, s.start))
    lines = [
        "| Date | Day | Start | End | Hours | Note |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for s in ordered:
        hrs_fmt = f"{s.hours:g}"
        lines.append(
            f"| {s.date} | {s.day_name} | {s.start} | {s.end} | {hrs_fmt} | {clean_cell(s.note)} |"
        )
    return "\n".join(lines)


def load_shifts(vault_root: Path | str | None = None) -> list[Shift]:
    root = resolve_vault_root(vault_root)
    raw = read_note_safe(root, SHIFTS_REL)
    if not raw:
        return []
    return _parse_shifts_from_md(raw)


def _valid_shift_row(cols: list[str]) -> bool:
    try:
        start = time.fromisoformat(cols[2])
        end = time.fromisoformat(cols[3])
        hours = float(cols[4])
        return bool(
            re.fullmatch(r"\d{2}:\d{2}", cols[2])
            and re.fullmatch(r"\d{2}:\d{2}", cols[3])
            and end > start
            and math.isfinite(hours)
            and hours >= 0
        )
    except ValueError:
        return False


def _reminders_state_path(vault_root: Path | str | None = None) -> Path:
    return resolve_vault_root(vault_root) / _REMINDERS_STATE_FILE


def _load_tracked_reminders(vault_root: Path | str | None = None) -> list[dict[str, str]]:
    path = _reminders_state_path(vault_root)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return [r for r in raw if isinstance(r, dict)]
    except (OSError, ValueError):
        pass
    return []


def _save_tracked_reminders(entries: list[dict[str, str]], vault_root: Path | str | None = None) -> None:
    path = _reminders_state_path(vault_root)
    if not entries:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(entries, ensure_ascii=False, indent=2) + "\n", mode=0o600)


def cancel_evening_before_reminders(
    shift_date: str,
    *,
    shift_start: str | None = None,
    vault_root: Path | str | None = None,
    cancel_fn=None,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Cancel tracked evening-before reminders for a shift date (optionally filtered by start time).

    Returns ``(cancelled, failed)``. Entries whose cancellation fails or raises
    are kept in the tracking file so they are not silently lost.
    """
    with _storage_lock:
        entries = _load_tracked_reminders(vault_root)
        if not entries:
            return [], []
        matched: list[dict[str, str]] = []
        kept: list[dict[str, str]] = []
        for entry in entries:
            if entry.get("shift_date") == shift_date and (
                shift_start is None or entry.get("shift_start") == shift_start
            ):
                matched.append(entry)
            else:
                kept.append(entry)
        if not matched:
            return [], []
        fn = cancel_fn
        if fn is None:
            from actions.reminder import cancel_reminder as fn
        cancelled: list[dict[str, str]] = []
        failed: list[dict[str, str]] = []
        for entry in matched:
            ok = False
            try:
                ok = bool(fn(
                    entry.get("reminder_date", ""),
                    entry.get("reminder_time", ""),
                    entry.get("message", ""),
                ))
            except Exception as exc:
                print(f"[Shifts] failed to cancel evening-before reminder: {exc}")
                ok = False
            if ok:
                cancelled.append(entry)
            else:
                failed.append(entry)
                kept.append(entry)
        _save_tracked_reminders(kept, vault_root)
        return cancelled, failed


def upsert_shift(
    shift: Shift,
    vault_root: Path | str | None = None,
    replace_existing: bool = True,
    *,
    preserve_existing: bool = False,
    cancel_fn=None,
    reminder_fn=None,
    reschedule_reminder: bool = True,
    now: datetime | None = None,
    player=None,
    reminder_report: dict[str, Any] | None = None,
) -> tuple[Shift, Path]:
    """Add or update a Modish shift in the vault.

    When an existing shift is replaced, any tracked evening-before reminder for
    the old shift is cancelled automatically; if cancellation succeeds and
    ``reschedule_reminder`` is True, a new reminder is scheduled for the edited
    shift at the same reminder time. Saving an identical shift again leaves its
    reminder untouched.
    """
    root = resolve_vault_root(vault_root)
    today_str = datetime.now().strftime("%Y-%m-%d")
    saved = [shift]
    replaced_old: list[Shift] = []

    def _transform(raw: str) -> str:
        replaced_old.clear()
        ensure_rewritable_note(raw, ("Date", "Day", "Start", "End", "Hours", "Note"), _valid_shift_row)
        existing = _parse_shifts_from_md(raw)
        same_day = [i for i, s in enumerate(existing) if s.date == shift.date]
        new = shift
        remove_index = None
        if preserve_existing:
            exact = [i for i in same_day if existing[i].start == shift.start and existing[i].end == shift.end]
            if len(exact) == 1:
                remove_index = exact[0]
            else:
                for i in same_day:
                    old = existing[i]
                    if shift.start < old.end and old.start < shift.end:
                        raise ValueError(
                            "This shift overlaps an existing shift on the same day. "
                            "Use edit to change the existing shift."
                        )
        elif replace_existing and same_day:
            if len(same_day) > 1:
                matches = [i for i in same_day if existing[i].start == shift.start]
                if len(matches) != 1:
                    raise ValueError(
                        "There are several shifts on this day and none has the same start time. "
                        "Nothing was changed; edit the note in Obsidian."
                    )
                remove_index = matches[0]
            else:
                remove_index = same_day[0]
        if remove_index is not None:
            old = existing.pop(remove_index)
            unchanged = (old.start, old.end) == (shift.start, shift.end)
            if not (unchanged and reschedule_reminder):
                replaced_old.append(old)
            new = replace(shift, note=shift.note or old.note)
        existing.append(new)
        saved[0] = new
        return replace_mochi_block(
            raw,
            _render_shifts_table(existing),
            frontmatter_updates={"updated": today_str},
        )

    path = safe_rmw_note(root, SHIFTS_REL, _transform, default_skeleton=_skeleton(today_str))
    all_cancelled: list[dict[str, str]] = []
    all_failed: list[dict[str, str]] = []
    for old in replaced_old:
        c_list, f_list = cancel_evening_before_reminders(
            old.date,
            shift_start=old.start,
            vault_root=root,
            cancel_fn=cancel_fn,
        )
        all_cancelled.extend(c_list)
        all_failed.extend(f_list)

    rescheduled_msg = ""
    rescheduled_time = ""
    if reschedule_reminder and all_cancelled and not all_failed:
        rescheduled_time = str(all_cancelled[-1].get("reminder_time") or "20:00").strip()
        rescheduled_msg = schedule_evening_before_reminder(
            saved[0],
            reminder_time=rescheduled_time,
            now=now,
            player=player,
            reminder_fn=reminder_fn,
            vault_root=root,
            cancel_fn=cancel_fn,
        )

    if reminder_report is not None:
        reminder_report["cancelled"] = all_cancelled
        reminder_report["failed"] = all_failed
        if rescheduled_msg:
            reminder_report["rescheduled"] = rescheduled_msg
            reminder_report["reminder_time"] = rescheduled_time

    return saved[0], path


def remove_shift(
    shift_date: str,
    vault_root: Path | str | None = None,
    *,
    cancel_fn=None,
    reminder_report: dict[str, Any] | None = None,
) -> bool:
    """Delete a shift on ``shift_date`` (YYYY-MM-DD) and cancel its evening-before reminder(s)."""
    root = resolve_vault_root(vault_root)
    today_str = datetime.now().strftime("%Y-%m-%d")
    removed = [False]

    def _transform(raw: str) -> str | None:
        ensure_rewritable_note(raw, ("Date", "Day", "Start", "End", "Hours", "Note"), _valid_shift_row)
        existing = _parse_shifts_from_md(raw)
        kept = [s for s in existing if s.date != shift_date]
        if len(kept) == len(existing):
            return None
        removed[0] = True
        return replace_mochi_block(
            raw,
            _render_shifts_table(kept),
            frontmatter_updates={"updated": today_str},
        )

    if not (root / SHIFTS_REL).exists():
        return False
    safe_rmw_note(root, SHIFTS_REL, _transform)
    if removed[0]:
        cancelled, failed = cancel_evening_before_reminders(shift_date, vault_root=root, cancel_fn=cancel_fn)
        if reminder_report is not None:
            reminder_report["cancelled"] = cancelled
            reminder_report["failed"] = failed
    return removed[0]


def get_next_shift(now: datetime | None = None, vault_root: Path | str | None = None) -> Shift | None:
    """Return the next upcoming shift (whose end time is still in the future)."""
    cur = now or datetime.now()
    for s in load_shifts(vault_root):
        try:
            if s.end_dt() > cur:
                return s
        except ValueError:
            continue
    return None


def get_week_shifts(ref_date: date | None = None, vault_root: Path | str | None = None) -> tuple[date, date, list[Shift], float]:
    """Return ``(week_start_mon, week_end_sun, shifts, total_hours)`` for the ISO week."""
    ref = ref_date or datetime.now().date()
    week_start = ref - timedelta(days=ref.weekday())
    week_end = week_start + timedelta(days=6)
    start_s, end_s = week_start.isoformat(), week_end.isoformat()
    matched = [s for s in load_shifts(vault_root) if start_s <= s.date <= end_s]
    total = round(sum(s.hours for s in matched), 2)
    return week_start, week_end, matched, total


def schedule_evening_before_reminder(
    shift: Shift,
    reminder_time: str = "20:00",
    now: datetime | None = None,
    player=None,
    reminder_fn=None,
    *,
    vault_root: Path | str | None = None,
    cancel_fn=None,
) -> str:
    """Schedule an optional reminder the evening before the shift using ``actions/reminder.py``."""
    cur = now or datetime.now()
    prev_day = date.fromisoformat(shift.date) - timedelta(days=1)
    try:
        hh, mm = map(int, reminder_time.split(":"))
        target_dt = datetime.combine(prev_day, time(hh, mm))
    except ValueError:
        target_dt = datetime.combine(prev_day, time(20, 0))
        reminder_time = "20:00"

    if target_dt <= cur:
        return "Skipped evening-before reminder because that time has already passed."

    # Replace any existing reminder for this exact shift so duplicates don't accumulate
    cancel_evening_before_reminders(
        shift.date,
        shift_start=shift.start,
        vault_root=vault_root,
        cancel_fn=cancel_fn,
    )

    msg = f"{WORKPLACE} shift tomorrow ({shift.day_name}): {shift.start} to {shift.end}."
    fn = reminder_fn
    if fn is None:
        from actions.reminder import reminder as fn
    res = str(fn({"date": prev_day.isoformat(), "time": reminder_time, "message": msg}, player=player))
    low = res.lower()
    if not any(err in low for err in ("couldn't", "could not", "already passed", "something went wrong", "i need both")):
        with _storage_lock:
            entries = _load_tracked_reminders(vault_root)
            entries.append({
                "shift_date": shift.date,
                "shift_start": shift.start,
                "shift_end": shift.end,
                "reminder_date": prev_day.isoformat(),
                "reminder_time": reminder_time,
                "message": msg,
            })
            _save_tracked_reminders(entries, vault_root)
    return res
