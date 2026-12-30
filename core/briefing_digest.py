"""What matters today: collect, rank, skip repeats, offer next actions.

Sources: Gmail, Calendar, Google Tasks, iMessage Hub, GitHub. Each item is a
short fact with a source link. Ranking learns from what the owner acts on or
dismisses. Nothing here sends a message or creates an event; the action layer
does that after a yes.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

_BASE = Path(__file__).resolve().parent.parent
_STATE = _BASE / "memory" / "briefing_state.json"

_PROMO = re.compile(
    r"\b(unsubscribe|newsletter|% off|sale|promo|deal of the|webinar|"
    r"no-?reply marketing|view in browser)\b",
    re.I,
)
_MONEY = re.compile(
    r"\b(overdraft|couldn't charge|could not charge|payment (failed|declined)|"
    r"insufficient|low balance|under \$|retry.*(card|payment)|premium)\b",
    re.I,
)
_SCHOOL = re.compile(
    r"\b(advising|hold|vaccine|registrar|tuition|deadline|due|submit|"
    r"financial aid|canvas|blackboard)\b",
    re.I,
)
_URGENT = re.compile(r"\b(urgent|asap|overdue|failed|failing|action required|hold)\b", re.I)


def _now() -> datetime:
    return datetime.now().astimezone()


def load_state() -> dict:
    if not _STATE.exists():
        return {"told": {}, "weights": {}, "acted": [], "dismissed": []}
    try:
        data = json.loads(_STATE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"told": {}, "weights": {}}
    except Exception:
        return {"told": {}, "weights": {}, "acted": [], "dismissed": []}


def save_state(state: dict) -> None:
    _STATE.parent.mkdir(parents=True, exist_ok=True)
    _STATE.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def item_id(source: str, key: str) -> str:
    return f"{source}:{key}"[:180]


def is_routine(text: str) -> bool:
    return bool(_PROMO.search(text or ""))


def base_score(item: dict) -> float:
    text = f"{item.get('title', '')} {item.get('detail', '')}"
    score = float(item.get("score") or 1.0)
    if _MONEY.search(text):
        score += 5
    if _SCHOOL.search(text):
        score += 4
    if _URGENT.search(text):
        score += 3
    if item.get("source") == "github" and "fail" in text.lower():
        score += 4
    if item.get("source") == "tasks" and "overdue" in text.lower():
        score += 4
    if item.get("source") == "calendar":
        score += 2
    if item.get("source") == "imessage":
        score += 3
    if is_routine(text):
        score -= 8
    return score


def ranked(items: list[dict], state: dict | None = None, limit: int = 4) -> list[dict]:
    state = state or load_state()
    weights = state.get("weights") or {}
    told = state.get("told") or {}
    today = _now().strftime("%Y-%m-%d")
    out = []
    for raw in items:
        item = dict(raw)
        iid = item.get("id") or item_id(item.get("source", "x"), item.get("key") or item.get("title", ""))
        item["id"] = iid
        if is_routine(f"{item.get('title', '')} {item.get('detail', '')}"):
            continue
        # Already told today, and nothing new about it.
        prev = told.get(iid)
        if prev and prev.get("day") == today and prev.get("fingerprint") == item.get("fingerprint", item.get("detail")):
            continue
        score = base_score(item) + float(weights.get(item.get("source"), 0))
        score += float(weights.get(iid, 0))
        item["score"] = score
        if score <= 0:
            continue
        out.append(item)
    out.sort(key=lambda x: -x["score"])
    return out[: max(1, min(4, limit))]


def mark_told(items: list[dict], state: dict | None = None) -> dict:
    state = state or load_state()
    told = state.setdefault("told", {})
    today = _now().strftime("%Y-%m-%d")
    for item in items:
        told[item["id"]] = {
            "day": today,
            "fingerprint": item.get("fingerprint", item.get("detail")),
            "title": item.get("title"),
        }
    # Drop told records older than 14 days.
    cutoff = (_now() - timedelta(days=14)).strftime("%Y-%m-%d")
    state["told"] = {k: v for k, v in told.items() if str(v.get("day") or "") >= cutoff}
    save_state(state)
    return state


def learn(item_id_: str, acted: bool) -> dict:
    state = load_state()
    weights = state.setdefault("weights", {})
    source = item_id_.split(":", 1)[0]
    delta = 0.6 if acted else -0.8
    weights[source] = float(weights.get(source, 0)) + delta
    weights[item_id_] = float(weights.get(item_id_, 0)) + delta
    bucket = "acted" if acted else "dismissed"
    state.setdefault(bucket, []).append({"id": item_id_, "at": _now().isoformat(timespec="seconds")})
    state[bucket] = state[bucket][-80:]
    save_state(state)
    return state


_GOOGLE_HINT = (
    "Google is not connected. Put the Google token at config/token.json, "
    "or install Google's gwscli and sign in, then ask again."
)


def _google_missing(err: Exception) -> bool:
    text = str(err).lower()
    return "not connected" in text or "token.json" in text or "google" in text and "unavailable" in text


def _safe(label: str, fn):
    try:
        return fn()
    except Exception as e:
        detail = _GOOGLE_HINT if label in ("mail", "calendar", "tasks") and _google_missing(e) else str(e)[:160]
        return [{"id": item_id(label, "error"), "source": label, "key": "error",
                 "title": f"{label} could not be checked",
                 "detail": detail, "link": "", "score": 1.6 if "not connected" in detail.lower() or "Google is not" in detail else 0.4,
                 "fingerprint": detail[:80]}]


def collect_mail() -> list[dict]:
    from core.google_workspace import list_mail
    rows = []
    for query, bump in (
        ('newer_than:2d (overdraft OR "payment declined" OR "couldn\'t charge" OR "insufficient funds" OR "low balance")', 5),
        ("is:unread is:important newer_than:2d -category:promotions -category:social", 2),
        ("is:unread newer_than:2d -category:promotions -category:social", 1),
    ):
        for m in list_mail(query, 8):
            text = f"{m.get('subject', '')} {m.get('snippet', '')}"
            if is_routine(text):
                continue
            mid = m.get("id") or m.get("subject")
            rows.append({
                "id": item_id("mail", mid),
                "source": "mail",
                "key": mid,
                "title": m.get("subject") or "(no subject)",
                "detail": f"{m.get('from', '')}: {m.get('snippet', '')}"[:220],
                "link": f"https://mail.google.com/mail/u/0/#inbox/{mid}" if m.get("id") else "https://mail.google.com",
                "score": bump,
                "fingerprint": text[:120],
                "next": "track",
            })
    # de-dupe by id
    seen, out = set(), []
    for r in rows:
        if r["id"] not in seen:
            seen.add(r["id"])
            out.append(r)
    return out


def collect_calendar() -> list[dict]:
    from core.google_workspace import list_events
    events = list_events(1)
    if not events:
        return [{
            "id": item_id("calendar", "light"),
            "source": "calendar",
            "key": "light",
            "title": "Calendar is light today",
            "detail": "No events on the calendar today.",
            "link": "https://calendar.google.com",
            "score": 1.2,
            "fingerprint": "light",
            "next": "",
        }]
    rows = []
    for e in events:
        rows.append({
            "id": item_id("calendar", e.get("id") or e.get("summary")),
            "source": "calendar",
            "key": e.get("id") or e.get("summary"),
            "title": e.get("summary") or "(no title)",
            "detail": f"{e.get('start')}: {e.get('summary')}",
            "link": "https://calendar.google.com",
            "score": 2.0,
            "fingerprint": f"{e.get('start')}|{e.get('summary')}",
            "next": "",
        })
    if len(rows) <= 2:
        rows.append({
            "id": item_id("calendar", "summary"),
            "source": "calendar",
            "key": "summary",
            "title": "Calendar is light today",
            "detail": "Only " + "; ".join(r["detail"] for r in rows),
            "link": "https://calendar.google.com",
            "score": 2.2,
            "fingerprint": "|".join(r["fingerprint"] for r in rows),
            "next": "",
        })
    return rows


def collect_apple_reminders() -> list[dict]:
    """Incomplete Apple Reminders due today. Missing permission is reported once by the caller."""
    from core.apple_reminders import list_incomplete
    today = _now().date().isoformat()
    rows = []
    for item in list_incomplete(due=today):
        title = str(item.get("title") or "(reminder)")
        due = str(item.get("due") or "")[:10]
        detail = title + (f" due {due}" if due else " due today")
        rows.append({
            "id": item_id("reminders", item.get("id") or title),
            "source": "reminders",
            "key": item.get("id") or title,
            "title": title,
            "detail": detail,
            "link": "",
            "score": 3.2,
            "fingerprint": detail,
            "next": "remind",
        })
    return rows


def collect_tasks() -> list[dict]:
    from core.google_workspace import list_tasks
    rows = []
    today = _now().date()
    for t in list_tasks():
        title = t.get("title") or "(task)"
        due = (t.get("due") or "")[:10]
        overdue = bool(due and due < today.isoformat() and t.get("status") != "completed")
        if t.get("status") == "completed":
            continue
        detail = title + (f" overdue since {due}" if overdue else (f" due {due}" if due else ""))
        rows.append({
            "id": item_id("tasks", t.get("id") or title),
            "source": "tasks",
            "key": t.get("id") or title,
            "title": title,
            "detail": detail,
            "link": t.get("link") or "https://tasks.google.com",
            "score": 4.0 if overdue else 1.5,
            "fingerprint": detail,
            "next": "remind",
        })
    return rows


def collect_messages() -> list[dict]:
    from actions.imessage import _rpc
    rows = []
    try:
        status = _rpc("imsg_status", {})
        pending = ((status.get("counts") or {}).get("pending_drafts")
                   or status.get("pending_drafts") or 0)
        if int(pending or 0) > 0:
            rows.append({
                "id": item_id("imessage", "pending_drafts"),
                "source": "imessage",
                "key": "pending_drafts",
                "title": "Pending drafts",
                "detail": f"{int(pending)} tin nháp đang chờ duyệt trong iMessage Hub",
                "link": "http://127.0.0.1:8765/",
                "score": 3.8,
                "fingerprint": f"drafts:{pending}",
                "next": "",
            })
    except Exception:
        pass
    try:
        alerts = _rpc("imsg_get_triage_inbox", {"only_injection_alerts": True, "limit": 5})
        for e in (alerts.get("events") or [])[:3]:
            who = e.get("contact_name") or e.get("handle") or "someone"
            rows.append({
                "id": item_id("imessage", f"inject:{e.get('id') or who}"),
                "source": "imessage",
                "key": f"inject:{who}",
                "title": "Injection alert",
                "detail": f"Cảnh báo injection trong tin từ {who}",
                "link": "",
                "score": 6.0,
                "fingerprint": f"inject:{e.get('id') or who}",
                "next": "",
            })
    except Exception:
        pass
    data = _rpc("imsg_get_triage_inbox", {"only_needs_reply": True, "limit": 12})
    events = data.get("events") or []
    for e in events:
        who = e.get("contact_name") or e.get("handle") or e.get("from") or "someone"
        preview = e.get("summary") or e.get("preview") or e.get("body") or ""
        key = str(e.get("id") or e.get("chat_id") or who)
        rows.append({
            "id": item_id("imessage", key),
            "source": "imessage",
            "key": key,
            "title": f"Message from {who}",
            "detail": f"{who}: {preview}"[:220],
            "link": "",
            "score": 3.5 if e.get("needs_reply", True) else 2.0,
            "fingerprint": preview[:120],
            "next": "reply",
            "contact": who,
        })
    return rows


def collect_github() -> list[dict]:
    from core.github_status import snapshot
    return snapshot()


def collect_all(collectors: dict | None = None) -> list[dict]:
    collectors = collectors or {
        "mail": collect_mail,
        "calendar": collect_calendar,
        "tasks": collect_tasks,
        "reminders": collect_apple_reminders,
        "imessage": collect_messages,
        "github": collect_github,
    }
    items = []
    for name, fn in collectors.items():
        items.extend(_safe(name, fn))
    return items


def speak_lines(items: list[dict]) -> list[str]:
    lines = []
    for item in items:
        link = f" ({item['link']})" if item.get("link") else ""
        lines.append(f"{item.get('detail') or item.get('title')}{link}")
    return lines


def next_actions(items: list[dict]) -> list[dict]:
    offers = []
    for item in items:
        kind = item.get("next") or ""
        if kind == "reply":
            offers.append({"action": "draft_reply", "item": item["id"],
                           "label": f"draft a reply to {item.get('contact') or 'them'}"})
        elif kind == "remind":
            offers.append({"action": "remind", "item": item["id"],
                           "label": f"set a reminder for {item.get('title')}"})
        elif kind == "track":
            offers.append({"action": "track", "item": item["id"],
                           "label": f"keep tracking {item.get('title')}"})
        elif item.get("source") == "calendar" and item.get("key") not in ("light", "summary"):
            offers.append({"action": "calendar", "item": item["id"],
                           "label": f"keep {item.get('title')} on the calendar"})
    # Unique labels, at most 3.
    seen, out = set(), []
    for o in offers:
        if o["label"] not in seen:
            seen.add(o["label"])
            out.append(o)
        if len(out) >= 3:
            break
    return out


def build(collectors: dict | None = None, limit: int = 4, remember: bool = True) -> dict:
    state = load_state()
    picked = ranked(collect_all(collectors), state, limit=limit)
    if remember and picked:
        mark_told(picked, state)
    return {
        "items": picked,
        "lines": speak_lines(picked),
        "offers": next_actions(picked),
        "empty": not picked,
    }
