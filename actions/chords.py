"""Open the chord sheet for a song, Hop Am Chuan first."""
from __future__ import annotations

import subprocess
import sys
import webbrowser
from urllib.parse import quote_plus

from core import outcome


def _search(query: str, must_contain: str = "") -> str | None:
    try:
        from ddgs import DDGS

        for row in DDGS().text(query, max_results=8):
            url = row.get("href") or ""
            if url.startswith("https://") and must_contain in url:
                return url
    except Exception as e:
        print(f"[Chords] search failed: {e}")
    return None


def _show(url: str) -> bool:
    if sys.platform == "darwin":
        return subprocess.run(["open", url], timeout=10).returncode == 0
    return webbrowser.open(url)


def chords(parameters: dict, player=None) -> str:
    song = str((parameters or {}).get("song") or "").strip()
    if not song:
        return outcome.ask("chords", "Which song?")
    url = (_search(f"site:hopamchuan.com {song}", "hopamchuan.com/song/")
           or _search(f"{song} hợp âm chords"))
    exact = bool(url)
    if not url:
        url = f"https://www.google.com/search?q={quote_plus(song + ' hợp âm chords')}"
    if not _show(url):
        return outcome.failed("chords", "could not open the browser")
    if not exact:
        return outcome.unverified("chords", "no chord page found; opened a web search", song=song)
    return outcome.done("chords", opened=url, asked_for=song)


TOOL = {
    "name": "chords",
    "description": "Open the free guitar/piano chord sheet (hợp âm) for a song in the browser.",
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {"song": {"type": "STRING", "description": "Song title and artist"}},
        "required": ["song"],
    },
    "handler": chords,
}
