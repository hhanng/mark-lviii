"""Play a specific song in the Spotify desktop app (macOS).

No Spotify API key: the track link is found with a web search, played through
AppleScript, then read back from Spotify so the answer names what is really playing.
"""
from __future__ import annotations

import os
import platform
import re
import subprocess
import time
from urllib.parse import quote

from core import outcome

_TRACK = re.compile(r"open\.spotify\.com/(?:intl-[a-z]+/)?track/([A-Za-z0-9]{22})")


def _find_track(query: str) -> str | None:
    try:
        from ddgs import DDGS

        for row in DDGS().text(f"site:open.spotify.com/track {query}", max_results=8):
            hit = _TRACK.search(row.get("href") or "")
            if hit:
                return f"spotify:track:{hit.group(1)}"
    except Exception as e:
        print(f"[Spotify] search failed: {e}")
    return None


def _has_app() -> bool:
    return any(os.path.isdir(os.path.expanduser(d + "/Spotify.app"))
               for d in ("/Applications", "~/Applications"))


def _open_web(uri: str | None, query: str) -> str:
    url = (f"https://open.spotify.com/track/{uri.split(':')[-1]}" if uri
           else f"https://open.spotify.com/search/{quote(query)}")
    if subprocess.run(["open", url], timeout=10).returncode != 0:
        return outcome.failed("spotify_play", "could not open the browser")
    return outcome.unverified("spotify_play", "the Spotify app is not installed; opened the web "
                              "player, the user may need to press play", query=query)


def _osascript(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=20)


def spotify_play(parameters: dict, player=None) -> str:
    query = str((parameters or {}).get("query") or "").strip()
    if not query:
        return outcome.ask("spotify_play", "Which song?")
    if platform.system() != "Darwin":
        return outcome.failed("spotify_play", "only macOS is supported")

    uri = _find_track(query)
    if not _has_app():
        return _open_web(uri, query)
    if not uri:
        shown = subprocess.run(["open", "-g", f"spotify:search:{quote(query)}"], timeout=10)
        if shown.returncode != 0:
            return outcome.failed("spotify_play", "could not open Spotify")
        return outcome.unverified("spotify_play", "no exact track found; opened the Spotify "
                                  "search so the user can pick", query=query)

    act = _osascript(f'tell application "Spotify" to play track "{uri}"')
    if act.returncode != 0:
        return outcome.failed("spotify_play", act.stderr.strip() or "Spotify did not respond")
    time.sleep(1.5)
    now = _osascript('tell application "Spotify" to return (name of current track) & " | " & '
                     '(artist of current track) & " | " & (player state as string)')
    if now.returncode != 0 or not now.stdout.strip().endswith("playing"):
        return outcome.unverified("spotify_play", "asked Spotify to play but it is not confirmed",
                                  query=query)
    name, artist = now.stdout.strip().split(" | ")[0:2]
    return outcome.done("spotify_play", playing=name, artist=artist, asked_for=query)


TOOL = {
    "name": "spotify_play",
    "description": (
        "Play a specific song in the Spotify app. Use whenever the user asks to play or open a "
        "song on Spotify. query = song title plus artist if known. Afterwards say which track "
        "and artist are actually playing, so a wrong match is noticed."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {"query": {"type": "STRING", "description": "Song title and artist"}},
        "required": ["query"],
    },
    "handler": spotify_play,
}
