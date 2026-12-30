"""GitHub CI failures and new PRs on the owner's repos. Read-only."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.request


def _token() -> str:
    env = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    if env:
        return env
    try:
        from memory.config_manager import load_api_keys
        return str(load_api_keys().get("github_token") or "").strip()
    except Exception:
        return ""


def _gh(args: list[str]) -> str:
    exe = shutil.which("gh")
    if not exe:
        raise RuntimeError("gh is not installed")
    res = subprocess.run([exe, *args], capture_output=True, text=True, timeout=30)
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or "gh failed")[:240])
    return res.stdout


def snapshot() -> list[dict]:
    rows = []
    if shutil.which("gh"):
        try:
            raw = _gh(["run", "list", "--limit", "15", "--json",
                       "databaseId,name,status,conclusion,headBranch,url,displayTitle"])
            for run in json.loads(raw or "[]"):
                if run.get("conclusion") == "failure" or run.get("status") in ("queued", "in_progress"):
                    if run.get("conclusion") != "failure" and run.get("status") != "in_progress":
                        continue
                    if run.get("conclusion") != "failure":
                        continue
                    title = run.get("displayTitle") or run.get("name") or "CI"
                    branch = run.get("headBranch") or ""
                    rows.append({
                        "id": f"github:run:{run.get('databaseId')}",
                        "source": "github",
                        "key": str(run.get("databaseId")),
                        "title": f"CI failing: {title}",
                        "detail": f"CI on {branch or 'a branch'} failing: {title}",
                        "link": run.get("url") or "",
                        "score": 4.5,
                        "fingerprint": f"{run.get('databaseId')}|failure",
                        "next": "track",
                    })
        except Exception:
            pass
        try:
            raw = _gh(["pr", "list", "--limit", "10", "--json",
                       "number,title,url,updatedAt,author,isDraft"])
            for pr in json.loads(raw or "[]"):
                if pr.get("isDraft"):
                    continue
                rows.append({
                    "id": f"github:pr:{pr.get('number')}",
                    "source": "github",
                    "key": str(pr.get("number")),
                    "title": f"PR #{pr.get('number')}: {pr.get('title')}",
                    "detail": f"PR #{pr.get('number')} {pr.get('title')}",
                    "link": pr.get("url") or "",
                    "score": 2.0,
                    "fingerprint": f"{pr.get('number')}|{pr.get('updatedAt')}",
                    "next": "track",
                })
        except Exception:
            pass
        if rows:
            return rows

    token = _token()
    if not token:
        raise RuntimeError("GitHub is not connected (install gh or set github_token)")
    req = urllib.request.Request(
        "https://api.github.com/user/repos?per_page=8&sort=updated",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "User-Agent": "mochi"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        repos = json.loads(resp.read().decode("utf-8"))
    for repo in repos[:6]:
        full = repo.get("full_name")
        if not full:
            continue
        runs_req = urllib.request.Request(
            f"https://api.github.com/repos/{full}/actions/runs?per_page=5",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                     "User-Agent": "mochi"})
        try:
            with urllib.request.urlopen(runs_req, timeout=20) as resp:
                runs = json.loads(resp.read().decode("utf-8")).get("workflow_runs") or []
        except Exception:
            continue
        for run in runs:
            if run.get("conclusion") == "failure":
                rows.append({
                    "id": f"github:run:{run.get('id')}",
                    "source": "github",
                    "key": str(run.get("id")),
                    "title": f"CI failing on {full}",
                    "detail": f"CI on {full} failing on {run.get('head_branch')}: {run.get('display_title') or run.get('name')}",
                    "link": run.get("html_url") or "",
                    "score": 4.5,
                    "fingerprint": f"{run.get('id')}|failure",
                    "next": "track",
                })
    return rows
