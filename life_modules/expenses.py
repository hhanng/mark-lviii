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
    ensure_rewritable_note,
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
@dataclass
class Expense:
    date: str          # YYYY-MM-DD
    amount: Decimal    # USD quantized to 0.01
    category: str
    note: str = ""


def _to_decimal(val: Decimal | float | int | str) -> Decimal:
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid amount: {val!r}") from exc
    if not d.is_finite() or d <= 0:
        raise ValueError("Expense amount must be a positive number.")
    if d > Decimal("1000000"):
        raise ValueError("Expense amount exceeds sanity limit ($1,000,000).")
    result = d.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)
    if result <= 0:
        raise ValueError("Expense amount must be at least one cent.")
    return result


def _word_number(tokens: list[str]) -> int | None:
    """Convert English number words, including thousands and millions."""
    total = 0
    current = 0
    used = False
    for t in tokens:
        t = t.lower()
        if t == "and":
            continue
        if t in _UNITS:
            current += _UNITS[t]
        elif t in _TENS:
            current += _TENS[t]
        elif t == "hundred":
            current = (current or 1) * 100
        elif t in ("thousand", "million"):
            total += (current or 1) * (1000 if t == "thousand" else 1000000)
            current = 0
        else:
            return None
        used = True
    return total + current if used else None


_WORDS = sorted(set(_UNITS) | set(_TENS) | {"hundred", "thousand", "million", "and"}, key=len, reverse=True)
_WORD = "(?:" + "|".join(_WORDS) + ")"
_WORD_SEQ_RE = re.compile(r"\b" + _WORD + r"\b(?:[\s-]+" + _WORD + r"\b)*", re.IGNORECASE)
_AMOUNT = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?"
_CURRENCY_RE = re.compile(
    (
        r"(?<![\w.,])\$\s*(?P<prefix>AMOUNT)"
        r"|(?<![\w.,])USD\s*(?P<usd>AMOUNT)"
        r"|(?<![\w.,$])(?P<suffix>AMOUNT)\s*(?:dollars?|bucks?|usd)\b"
        r"|(?<![\w.,$])(?P<cents>AMOUNT)\s*(?:cents?\b|¢)"
    ).replace("AMOUNT", _AMOUNT),
    re.IGNORECASE,
)
_NUMBER_RE = re.compile(r"(?<![\w.,$])" + _AMOUNT + r"(?![\w]|\.\d|,\d)")
_ISO_DATE_RE = re.compile(r"(?<!\w)\d{4}-\d{2}-\d{2}(?!\w)")


def _convert_word_amounts(text: str) -> str:
    def replace(m: re.Match) -> str:
        whole = m.group(0)
        tokens_m = list(re.finditer(r"[A-Za-z]+", whole))
        while tokens_m and tokens_m[0].group().lower() == "and":
            tokens_m.pop(0)
        while tokens_m and tokens_m[-1].group().lower() == "and":
            tokens_m.pop()
        if not tokens_m:
            return whole
        start = m.start() + tokens_m[0].start()
        end = m.start() + tokens_m[-1].end()
        currency_after = re.match(r"\s*(?:dollars?|bucks?|usd|cents?)\b", text[end:], re.IGNORECASE)
        cents_context = re.search(r"(?:dollars?|bucks?|usd)\b\s*(?:and\s*)?$", text[:start], re.IGNORECASE)
        if not currency_after and not cents_context:
            return whole

        tokens = [t.group().lower() for t in tokens_m]
        # Discard articles that do not represent a number.
        for i in range(len(tokens) - 1, -1, -1):
            if tokens[i] in ("a", "an"):
                nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
                numeric = nxt in ("hundred", "thousand", "million") or (not nxt and bool(currency_after))
                if numeric:
                    tokens_m, tokens = tokens_m[i:], tokens[i:]
                else:
                    tokens_m, tokens = tokens_m[i + 1:], tokens[i + 1:]
                break
        while tokens and tokens[0] == "and":
            tokens_m, tokens = tokens_m[1:], tokens[1:]
        if not tokens:
            return whole
        value = _word_number(tokens)
        if value is None:
            return whole
        return whole[:tokens_m[0].start()] + str(value) + whole[tokens_m[-1].end():]

    return _WORD_SEQ_RE.sub(replace, text)


def _check_amount_suffix(text: str, end: int) -> None:
    rest = text[end:]
    if re.match(r"(?:\d|[.,]\d|\w)", rest) or re.match(
        r"\s*(?:k|thousand|thousands|million|millions|billion|hundred|grand)\b", rest, re.IGNORECASE
    ):
        raise ValueError("Malformed or ambiguous expense amount. Please give the amount as a number, such as $1200.")


def parse_amount(raw: str | int | float | Decimal) -> Decimal:
    """Parse a positive USD amount; reject negative, malformed, or ambiguous inputs."""
    if isinstance(raw, (int, float, Decimal)) and not isinstance(raw, bool):
        return _to_decimal(raw)

    text = str(raw or "").strip()
    if not text:
        raise ValueError("Empty expense amount.")

    text = _ISO_DATE_RE.sub(" ", text)
    text = re.sub(r"\bon\s+\d{1,2}/\d{1,2}(?:/\d{2,4})?\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\b7[- ]eleven\b", "store", text, flags=re.IGNORECASE)

    if (
        _NEGATIVE_AMOUNT_RE.search(text)
        or re.search(r"(?:^|[\s(])[-−–]\s*\$?\s*(?:\d|\.\d)", text)
        or re.search(r"\$\s*[-−–]", text)
        or re.search(r"\b(?:minus|negative)\b", text, re.IGNORECASE)
    ):
        raise ValueError("Expense amount cannot be negative.")

    if re.search(r"\d+\.\d{3,}\b", text) or re.search(r"\d+\.\d+\.\d+", text):
        raise ValueError("Malformed decimal amount.")

    if re.search(
        r"\b(?:half|quarter)\s+(?:(?:a|an|of)\s+)?(?:dollars?|bucks?|hundred|thousand)\b"
        r"|\b(?:dollars?|bucks?)\s+and\s+a\s+half\b",
        text, re.IGNORECASE,
    ):
        raise ValueError("Please give the fractional expense amount as a decimal number.")

    # Leading decimal amounts: $.50 or .75 dollars.
    text = re.sub(r"(?<![\w.,])\.(\d{1,2})(?![\d.])", r"0.\1", text)

    for token in re.finditer(r"\d[\d,]*(?:\.\d+)?", text):
        value = token.group(0).rstrip(",")
        if "," in value and not re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", value):
            raise ValueError("Malformed expense amount. Use commas only as thousands separators.")

    if re.search(r"\d\s*(?:k|hundred|thousand|million|billion|grand)\b", text, re.IGNORECASE):
        raise ValueError("Please give the expense amount as a single number, such as $2000.")
    text = _convert_word_amounts(text)
    matches = list(_CURRENCY_RE.finditer(text))
    if matches:
        m = matches[0]
        if m.group("cents") is not None:
            if len(matches) != 1:
                raise ValueError("Found more than one expense amount. Please specify one total.")
            _check_amount_suffix(text, m.end())
            return _to_decimal(Decimal(m.group("cents").replace(",", "")) / Decimal(100))

        number = m.group("prefix") or m.group("usd") or m.group("suffix")
        _check_amount_suffix(text, m.end())
        base = Decimal(number.replace(",", ""))
        end = m.end()
        consumed = {0}
        rest = text[end:]
        cm = re.match(
            r"\s+(?:and\s+)?(?P<cents>\d{1,2})(?![\d]|[.,]\d)"
            r"(?P<unit>\s*(?:cents?\b|¢))?",
            rest, re.IGNORECASE,
        )
        if cm:
            tail = rest[cm.end():]
            bare_end = re.fullmatch(r"\s*[.!]?\s*", tail) is not None
            if cm.group("unit") or bare_end:
                if "." in number:
                    raise ValueError("Ambiguous expense amount. Please specify one total.")
                if not cm.group("unit") and len(cm.group("cents")) != 2:
                    raise ValueError("Ambiguous cents. Please specify the cents, such as 5 dollars and 5 cents.")
                base += Decimal(int(cm.group("cents"))) / Decimal(100)
                end += cm.end()
                for i, other in enumerate(matches[1:], 1):
                    if other.start() < end:
                        consumed.add(i)
        if len(consumed) != len(matches):
            raise ValueError("Found more than one expense amount. Please specify one total.")
        return _to_decimal(base)

    if "$" in text:
        raise ValueError("Could not parse a valid USD amount.")

    numbers = list(_NUMBER_RE.finditer(text))
    if not numbers:
        raise ValueError("Could not parse a valid USD amount.")
    chosen = numbers[0]
    if len(numbers) > 1:
        preferred = [
            n for n in numbers
            if re.search(r"\b(?:spent|paid|pay|cost(?:\s+me)?|logged|log|expense(?:\s+of)?)\s+$", text[:n.start()], re.IGNORECASE)
        ]
        if len(preferred) != 1:
            raise ValueError("Found several numbers. Please specify which amount you spent, such as $12.")
        chosen = preferred[0]
        if re.match(r"\s*(?:and|or|to|-|\+)\s*\d", text[chosen.end():], re.IGNORECASE):
            raise ValueError("Found several possible expense amounts. Please specify one total.")
    _check_amount_suffix(text, chosen.end())
    return _to_decimal(chosen.group(0).replace(",", ""))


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


def _valid_expense_row(cols: list[str]) -> bool:
    try:
        _to_decimal(cols[1].replace("$", "").replace(",", "").strip())
        return True
    except ValueError:
        return False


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
    # Validate and normalize the ISO date
    d_str = date.fromisoformat(d_str).isoformat()
    cat = infer_category(note, explicit_category=category)
    exp = Expense(date=d_str, amount=amt, category=cat, note=clean_cell(note) or cat)
    ym = d_str[:7]
    rel = _month_rel(ym)
    today_str = datetime.now().strftime("%Y-%m-%d")

    def _transform(raw: str) -> str:
        ensure_rewritable_note(raw, ("Date", "Amount (USD)", "Category", "Note"), _valid_expense_row)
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
