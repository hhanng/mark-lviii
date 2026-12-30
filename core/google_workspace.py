"""Gmail, Calendar and Tasks. Prefer Google's official gwscli when it is installed.

From 2027-02-01 Google asks AI tools that read Workspace data to use the
official Workspace CLI or MCP. Until then, and when gwscli is missing, the
existing token.json Google API path still works.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime, timedelta


def gwscli() -> str | None:
    return shutil.which("gwscli")


def _run(args: list[str], timeout: int = 40) -> dict | list | str:
    exe = gwscli()
    if not exe:
        raise RuntimeError("gwscli is not installed")
    res = subprocess.run([exe, *args, "--format", "json"], capture_output=True,
                         text=True, timeout=timeout)
    if res.returncode != 0:
        # Some builds use --json instead of --format json.
        res = subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout)
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or "gwscli failed")[:300])
    text = (res.stdout or "").strip()
    try:
        return json.loads(text)
    except ValueError:
        return text


def list_tasks() -> list[dict]:
    if gwscli():
        try:
            data = _run(["tasks", "list_tasks"])
            items = data.get("tasks") or data.get("items") or data if isinstance(data, list) else []
            if isinstance(data, dict) and not items:
                items = data.get("tasks") or []
            out = []
            for t in items if isinstance(items, list) else []:
                if isinstance(t, dict):
                    out.append({"id": t.get("id"), "title": t.get("title"),
                                "due": t.get("due"), "status": t.get("status"),
                                "link": t.get("webViewLink") or t.get("selfLink") or ""})
            return out
        except Exception:
            pass
    try:
        from core.google_api import service
        tasks = service("tasks", "v1")
        lists = tasks.tasklists().list(maxResults=5).execute().get("items", [])
        out = []
        for lst in lists:
            found = tasks.tasks().list(tasklist=lst["id"], showCompleted=False,
                                       maxResults=20).execute().get("items", [])
            for t in found:
                out.append({"id": t.get("id"), "title": t.get("title"),
                            "due": t.get("due"), "status": t.get("status"),
                            "link": t.get("webViewLink") or ""})
        return out
    except Exception as e:
        raise RuntimeError(f"Google Tasks unavailable: {e}") from e


def list_mail(query: str, limit: int = 10) -> list[dict]:
    if gwscli():
        try:
            data = _run(["gmail", "search_threads", "--query", query])
            threads = data.get("threads") or data.get("items") or []
            out = []
            for t in threads[:limit]:
                if not isinstance(t, dict):
                    continue
                out.append({"id": t.get("id") or t.get("threadId"),
                            "from": t.get("from") or "",
                            "subject": t.get("subject") or t.get("snippet") or "",
                            "snippet": (t.get("snippet") or "")[:200]})
            if out:
                return out
        except Exception:
            pass
    from core.google_api import list_mail as api_mail
    return api_mail(query, limit)


def list_events(days: int = 2) -> list[dict]:
    if gwscli():
        try:
            data = _run(["calendar", "list_events"])
            items = data.get("events") or data.get("items") or []
            out = []
            for e in items:
                if not isinstance(e, dict):
                    continue
                start = e.get("start")
                if isinstance(start, dict):
                    start = start.get("dateTime") or start.get("date")
                out.append({"id": e.get("id"), "start": start,
                            "summary": e.get("summary") or "(no title)"})
            if out:
                return out
        except Exception:
            pass
    from core.google_api import list_events as api_events
    return api_events(days)
