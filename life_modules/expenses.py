"""USD expense tracking stored in ``Chi tiêu/YYYY-MM.md``.

Supports natural-language phrases ("I spent 12 dollars on lunch"), robust
amount parsing (symbols, commas, decimals, cents, English number words),
automatic categorization, and weekly/monthly per-category summaries.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from life_modules.storage import (
    DIR_EXPENSES,
    MOCHI_END,
    MOCHI_START,
    clean_cell,
    fold_vi,
    parse_md_table,
    read_note_safe,
    replace_mochi_block,
    resolve_vault_root,
    safe_rmw_note,
    split_mochi_block,
)

DEFAULT_CURRENCY = "USD"
_TWO_PLACES = Decimal("0.01")

_CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "coffee": ("coffee", "latte", "matcha", "boba", "tea", "starbucks", "cafe", "espresso"),
    "food": (
        "lunch", "dinner", "breakfast", "brunch", "snack", "pizza", "pho", "sushi",
        "burger", "noodle", "meal", "restaurant", "takeout", "doordash", "ubereats", "food",
    ),
    "groceries": ("grocery", "groceries", "supermarket", "costco", "trader joe", "walmart", "target", "market", "produce", "milk", "eggs"),
    "transport": ("gas", "uber", "lyft", "parking", "toll", "bus", "train", "metro", "transit", "fuel", "car wash"),
    "bills": ("rent", "electric", "electricity", "water bill", "internet", "wifi", "phone bill", "utility", "utilities", "insurance", "subscription"),
    "health": ("pharmacy", "medicine", "doctor", "dentist", "gym", "vitamins", "skincare", "clinic"),
    "shopping": ("clothes", "shoes", "amazon", "jacket", "bag", "cosmetics", "makeup", "gift", "electronics"),
    "entertainment": ("movie", "concert", "game", "netflix", "spotify", "tickets", "bowling", "bar", "drinks"),
    "work": ("uniform", "work", "supplies", "modish"),
}

_UNITS = {
    "zero": 0, "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4,
    "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}

# Reject explicit negative numbers before matching unsigned amounts
_NEGATIVE_AMOUNT_RE = re.compile(r"(?:^|\s)-\s*\$?\s*\d+(?:[.,]\d+)?")
_DOLLAR_NUM_RE = re.compile(
    r"\$\s*(?P<num>\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<dec>\d{1,2}))?(?!\d)"
)
_WORD_DOLLAR_RE = re.compile(
    r"\b(?P<num>\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<dec>\d{1,2}))?\s*"
    r"(?:dollars?|bucks?|usd)\b(?:\s*(?:and\s*)?(?P<cents>\d{1,2})\s*(?:cents?)?)?",
    re.IGNORECASE,
)
_CENTS_ONLY_RE = re.compile(r"\b(?P<cents>\d{1,4})\s*cents?\b", re.IGNORECASE)
_PLAIN_NUM_RE = re.compile(r"(?<![A-Za-z0-9_$\-])(?P<num>\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<dec>\d{1,2}))?(?![A-Za-z0-9_.])")


@dataclass
class Expense:
    date: str          # YYYY-MM-DD
    amount: Decimal    # USD quantized to 0.01
    category: str
    note: str = ""


def _parse_small_words(tokens: list[str]) -> int | None:
    """Parse English number words up to 999 (e.g. 'twenty five', 'two hundred ten')."""
    if not tokens:
        return None
    total = 0
    cur = 0
    used = False
    for tok in tokens:
        t = tok.lower().strip("-")
        if t == "and":
            continue
        if t in _UNITS:
            cur += _UNITS[t]
            used = True
        elif t in _TENS:
            cur += _TENS[t]
            used = True
        elif t == "hundred":
            cur = (cur or 1) * 100
            used = True
        else:
            return None
    total += cur
    return total if used else None


def _to_decimal(val: Decimal | float | int | str) -> Decimal:
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid amount: {val!r}") from exc
    if not d.is_finite() or d <= 0:
        raise ValueError("Expense amount must be a positive number.")
    if d > Decimal("1000000"):
        raise ValueError("Expense amount exceeds sanity limit ($1,000,000).")
    return d.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)


def parse_amount(raw: str | int | float | Decimal) -> Decimal:
    """Robustly parse a positive USD amount from numeric or natural-language input.

    Supports: ``$12``, ``$12.50``, ``$1,250.75``, ``12 dollars``, ``12 bucks``,
    ``12 dollars 50 cents``, ``50 cents``, ``0.99``, ``twelve dollars``,
    ``twenty-five bucks``, ``a dollar fifty``.
    Raises ``ValueError`` on negative, zero, NaN, malformed, or missing amounts.
    """
    if isinstance(raw, (int, float, Decimal)) and not isinstance(raw, bool):
        return _to_decimal(raw)

    text = str(raw or "").strip()
    if not text:
        raise ValueError("Empty expense amount.")

    if _NEGATIVE_AMOUNT_RE.search(text):
        raise ValueError("Expense amount cannot be negative.")

    # Reject malformed multi-decimal numbers like "$12.500" or "12.3.4"
    if re.search(r"\d+\.\d{3,}\b", text) or re.search(r"\d+\.\d+\.\d+", text):
        raise ValueError(f"Malformed decimal amount in: {text!r}")

    # 1. "$12.50" or "$1,250.75"
    m = _DOLLAR_NUM_RE.search(text)
    if m:
        num = m.group("num").replace(",", "")
        dec = m.group("dec")
        return _to_decimal(f"{num}.{dec}" if dec is not None else num)

    # 2. "12 dollars [and 50 cents]" / "12.50 bucks" / "12 USD"
    m = _WORD_DOLLAR_RE.search(text)
    if m:
        num = m.group("num").replace(",", "")
        dec = m.group("dec")
        cents = m.group("cents")
        base = Decimal(f"{num}.{dec}" if dec is not None else num)
        if cents is not None:
            base += Decimal(int(cents)) / Decimal(100)
        return _to_decimal(base)

    # 3. "50 cents"
    m = _CENTS_ONLY_RE.search(text)
    if m:
        return _to_decimal(Decimal(int(m.group("cents"))) / Decimal(100))

    # 4. English words + currency ("twelve dollars", "twenty-five bucks", "a dollar fifty")
    word_m = re.search(
        r"\b(?P<whole>(?:(?:a|an|one|two|three|four|five|six|seven|eight|nine|ten|"
        r"eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|"
        r"twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|and)[\s\-]+)+)"
        r"(?:dollars?|bucks?|usd)\b(?:\s*(?:and\s*)?(?P<frac>(?:twenty|thirty|forty|fifty|"
        r"sixty|seventy|eighty|ninety|ten|fifteen|five|one|two|three|four|six|seven|eight|nine)[\s\-]*)+)?",
        text,
        re.IGNORECASE,
    )
    if word_m:
        whole_toks = [t for t in re.split(r"[\s\-]+", word_m.group("whole").strip()) if t]
        whole = _parse_small_words(whole_toks)
        if whole is not None:
            total = Decimal(whole)
            frac_raw = (word_m.group("frac") or "").strip()
            if frac_raw:
                frac_toks = [t for t in re.split(r"[\s\-]+", frac_raw) if t]
                frac = _parse_small_words(frac_toks)
                if frac is not None and 0 < frac < 100:
                    total += Decimal(frac) / Decimal(100)
            return _to_decimal(total)

    # 5. Plain numeric value (e.g. "12.50" or "spent 15 on lunch") — skip ISO dates first
    stripped_dates = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", text)
    m = _PLAIN_NUM_RE.search(stripped_dates)
    if m:
        num = m.group("num").replace(",", "")
        dec = m.group("dec")
        return _to_decimal(f"{num}.{dec}" if dec is not None else num)

    raise ValueError(f"Could not parse a valid USD amount from: {text!r}")


def infer_category(note: str, explicit_category: str = "") -> str:
    if explicit_category and explicit_category.strip():
        return fold_vi(explicit_category).strip().lower()
    low = fold_vi(note)
    for cat, words in _CATEGORY_KEYWORDS.items():
        if any(w in low for w in words):
            return cat
    return "other"


def parse_expense_phrase(phrase: str, ref_date: date | None = None) -> Expense:
    """Parse 'I spent 12 dollars on lunch [yesterday]' into an Expense."""
    base = ref_date or datetime.now().date()
    text = str(phrase or "").strip()
    amount = parse_amount(text)

    # Optional date extraction
    d_iso = base.isoformat()
    iso_m = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text)
    if iso_m:
        d_iso = date.fromisoformat(iso_m.group(1)).isoformat()
    elif re.search(r"\byesterday\b", text, re.IGNORECASE):
        d_iso = (base - timedelta(days=1)).isoformat()

    # Extract description after "on ..." or "for ..." or "at ..."
    note = ""
    desc_m = re.search(r"\b(?:on|for|at)\s+(.+)$", text, re.IGNORECASE)
    if desc_m:
        note = desc_m.group(1).strip()
    else:
        note = text
    note = re.sub(r"\b(?:yesterday|today|\d{4}-\d{2}-\d{2})\b", "", note, flags=re.IGNORECASE).strip(" .,;-")
    category = infer_category(note)
    return Expense(date=d_iso, amount=amount, category=category, note=note or category)


def _month_rel(year_month: str) -> str:
    return f"{DIR_EXPENSES}/{year_month}.md"


def _month_skeleton(year_month: str, today_str: str) -> str:
    return (
        f"---\n"
        f"category: expenses\n"
        f"month: {year_month}\n"
        f"currency: {DEFAULT_CURRENCY}\n"
        f"updated: {today_str}\n"
        f"source: mochi\n"
        f"trust: trusted\n"
        f"---\n\n"
        f"# Chi tiêu {year_month}\n\n"
        f"{MOCHI_START}\n"
        f"| Date | Amount (USD) | Category | Note |\n"
        f"| --- | --- | --- | --- |\n"
        f"{MOCHI_END}\n"
    )


def _parse_expenses_from_md(raw: str) -> list[Expense]:
    _, inner, _ = split_mochi_block(raw)
    body = inner if inner is not None else raw
    rows: list[Expense] = []
    for cols in parse_md_table(body, min_cols=4):
        d_str, amt_s, cat, note = cols
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        try:
            amt = _to_decimal(amt_s.replace("$", "").replace(",", "").strip())
        except ValueError:
            continue
        rows.append(Expense(date=d_str, amount=amt, category=cat.strip().lower() or "other", note=note))
    return rows


def _render_expenses_table(rows: list[Expense]) -> str:
    lines = [
        "| Date | Amount (USD) | Category | Note |",
        "| --- | --- | --- | --- |",
    ]
    for r in rows:
        lines.append(
            f"| {r.date} | ${r.amount:.2f} | {clean_cell(r.category)} | {clean_cell(r.note)} |"
        )
    return "\n".join(lines)


def add_expense(
    amount: str | int | float | Decimal,
    note: str = "",
    category: str = "",
    expense_date: str | None = None,
    vault_root: Path | str | None = None,
) -> tuple[Expense, Path]:
    """Append an expense entry to ``Chi tiêu/YYYY-MM.md``."""
    root = resolve_vault_root(vault_root)
    amt = parse_amount(amount)
    d_str = expense_date or datetime.now().strftime("%Y-%m-%d")
    # Validate ISO date
    date.fromisoformat(d_str)
    cat = infer_category(note, explicit_category=category)
    exp = Expense(date=d_str, amount=amt, category=cat, note=clean_cell(note) or cat)
    ym = d_str[:7]
    rel = _month_rel(ym)
    today_str = datetime.now().strftime("%Y-%m-%d")

    def _transform(raw: str) -> str:
        existing = _parse_expenses_from_md(raw)
        existing.append(exp)
        return replace_mochi_block(
            raw,
            _render_expenses_table(existing),
            frontmatter_updates={"updated": today_str},
        )

    path = safe_rmw_note(root, rel, _transform, default_skeleton=_month_skeleton(ym, today_str))
    return exp, path


def load_month_expenses(year_month: str, vault_root: Path | str | None = None) -> list[Expense]:
    root = resolve_vault_root(vault_root)
    raw = read_note_safe(root, _month_rel(year_month))
    if not raw:
        return []
    return _parse_expenses_from_md(raw)


def load_range_expenses(start_date: date, end_date: date, vault_root: Path | str | None = None) -> list[Expense]:
    """Load expenses across any date range (handles ISO weeks spanning two months)."""
    months: list[str] = []
    cur = date(start_date.year, start_date.month, 1)
    end_m = date(end_date.year, end_date.month, 1)
    while cur <= end_m:
        months.append(cur.strftime("%Y-%m"))
        if cur.month == 12:
            cur = date(cur.year + 1, 1, 1)
        else:
            cur = date(cur.year, cur.month + 1, 1)

    start_s, end_s = start_date.isoformat(), end_date.isoformat()
    out: list[Expense] = []
    for ym in months:
        for exp in load_month_expenses(ym, vault_root=vault_root):
            if start_s <= exp.date <= end_s:
                out.append(exp)
    out.sort(key=lambda e: e.date)
    return out


def summarize_expenses(
    period: str = "month",
    ref_date: date | None = None,
    vault_root: Path | str | None = None,
) -> dict[str, Any]:
    """Compute total USD spent and per-category breakdown for 'week', 'month', or 'YYYY-MM'."""
    ref = ref_date or datetime.now().date()
    p = (period or "month").strip().lower()

    if p == "week":
        start_d = ref - timedelta(days=ref.weekday())
        end_d = start_d + timedelta(days=6)
        label = f"this week ({start_d.isoformat()} to {end_d.isoformat()})"
        items = load_range_expenses(start_d, end_d, vault_root=vault_root)
    elif re.match(r"^\d{4}-\d{2}$", p):
        label = p
        items = load_month_expenses(p, vault_root=vault_root)
    else:
        ym = ref.strftime("%Y-%m")
        label = f"this month ({ym})"
        items = load_month_expenses(ym, vault_root=vault_root)

    by_cat: dict[str, Decimal] = {}
    total = Decimal("0.00")
    for exp in items:
        total += exp.amount
        by_cat[exp.category] = by_cat.get(exp.category, Decimal("0.00")) + exp.amount

    ordered_cats = sorted(by_cat.items(), key=lambda kv: (-kv[1], kv[0]))
    return {
        "label": label,
        "count": len(items),
        "total": total.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP),
        "by_category": ordered_cats,
        "items": items,
    }
