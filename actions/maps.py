"""Open Google Maps or Apple Maps for places, directions, distance, and shareable links.

Always constructs official, verified Maps URLs (never hallucinated maps.app.goo.gl
shortlinks) so the returned `url` can be opened directly or sent in iMessage.
"""
from __future__ import annotations

import platform
import subprocess
import webbrowser
from urllib.parse import urlencode

from core import outcome

_TRAVEL_MODES = {"driving", "walking", "transit", "bicycling"}
_APPLE_DIRFLG = {"driving": "d", "walking": "w", "transit": "r", "bicycling": "w"}


def _provider(raw: str) -> str:
    p = str(raw or "").strip().lower()
    if p in ("apple", "apple_maps", "apple maps"):
        return "apple"
    return "google"


def build_search_url(place: str, provider: str = "google") -> str:
    q = " ".join(str(place or "").split())
    if _provider(provider) == "apple":
        return "https://maps.apple.com/?" + urlencode({"q": q})
    return "https://www.google.com/maps/search/?" + urlencode({"api": "1", "query": q})


def build_directions_url(
    destination: str,
    origin: str = "",
    travel_mode: str = "driving",
    provider: str = "google",
) -> str:
    dest = " ".join(str(destination or "").split())
    orig = " ".join(str(origin or "").split())
    mode = str(travel_mode or "driving").strip().lower()
    if mode not in _TRAVEL_MODES:
        mode = "driving"
    if _provider(provider) == "apple":
        params = {"daddr": dest, "dirflg": _APPLE_DIRFLG.get(mode, "d")}
        if orig:
            params["saddr"] = orig
        return "https://maps.apple.com/?" + urlencode(params)
    params = {"api": "1", "destination": dest, "travelmode": mode}
    if orig:
        params["origin"] = orig
    return "https://www.google.com/maps/dir/?" + urlencode(params)


def _open_url(url: str, provider: str) -> bool:
    if platform.system() == "Darwin":
        cmd = ["open", "-a", "Maps", url] if _provider(provider) == "apple" else ["open", url]
        try:
            if subprocess.run(cmd, timeout=10).returncode == 0:
                return True
        except Exception:
            pass
    try:
        return bool(webbrowser.open(url))
    except Exception:
        return False


def maps_action(parameters: dict, player=None, session_memory=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or "open").strip().lower()
    provider = _provider(p.get("provider") or "google")
    place = str(p.get("place") or p.get("query") or "").strip()
    places = [str(x).strip() for x in (p.get("places") or []) if str(x).strip()]
    origin = str(p.get("origin") or "").strip()
    destination = str(p.get("destination") or "").strip()
    travel_mode = str(p.get("travel_mode") or "driving").strip().lower()

    if action in ("directions", "distance", "route"):
        if not destination and place:
            destination = place
        if not destination:
            return outcome.ask("maps", "where do you want directions or distance to?")
        url = build_directions_url(destination, origin=origin, travel_mode=travel_mode, provider=provider)
        opened = _open_url(url, provider)
        if not opened:
            return outcome.failed("maps", "could not open Maps", url=url)
        return outcome.done(
            "maps",
            action="directions",
            provider=provider,
            origin=origin or "current location",
            destination=destination,
            travel_mode=travel_mode if travel_mode in _TRAVEL_MODES else "driving",
            url=url,
        )

    if action == "link":
        targets = places or ([place] if place else [])
        if not targets and destination:
            url = build_directions_url(destination, origin=origin, travel_mode=travel_mode, provider=provider)
            return outcome.done("maps", action="link", provider=provider, url=url)
        if not targets:
            return outcome.ask("maps", "which place do you want a Maps link for?")
        links = {name: build_search_url(name, provider=provider) for name in targets[:8]}
        if len(links) == 1:
            name, url = next(iter(links.items()))
            return outcome.done("maps", action="link", provider=provider, place=name, url=url)
        formatted = "\n".join(f"{name}: {url}" for name, url in links.items())
        return outcome.done("maps", action="link", provider=provider, links=formatted)

    # Default: open / search a place on Google Maps or Apple Maps
    if not place and places:
        place = places[0]
    if not place:
        return outcome.ask("maps", "which place should I open on the map?")
    url = build_search_url(place, provider=provider)
    opened = _open_url(url, provider)
    if not opened:
        return outcome.failed("maps", "could not open Maps", url=url)
    return outcome.done("maps", action="open", provider=provider, place=place, url=url)


TOOL = {
    "name": "maps",
    "tier": "core",
    "description": (
        "Open Google Maps (default) or Apple Maps to view a place, check distance/directions "
        "between two places, or generate real shareable map links. Use this whenever the user "
        "wants to see a location on a map, check driving/walking distance or route, or send "
        "Google Maps / Apple Maps links in iMessage. NEVER invent maps.app.goo.gl shortlinks — "
        "always use the exact `url` returned by this tool. "
        "Actions: open (view a place on the map), directions (check distance/route from origin to "
        "destination; omit origin for current location), link (get real shareable URL(s) for one "
        "or more places without opening a tab)."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["open", "directions", "link"],
                "description": "open = view place on map; directions = distance & route; link = build real shareable link(s)",
            },
            "provider": {
                "type": "STRING",
                "enum": ["google", "apple"],
                "description": "google (default, Google Maps) or apple (Apple Maps app)",
            },
            "place": {"type": "STRING", "description": "Place name or address (for open or link)"},
            "places": {
                "type": "ARRAY",
                "items": {"type": "STRING"},
                "description": "Multiple places to generate real map links for (action='link')",
            },
            "origin": {"type": "STRING", "description": "Starting place for directions/distance (optional)"},
            "destination": {"type": "STRING", "description": "Destination place for directions/distance"},
            "travel_mode": {
                "type": "STRING",
                "enum": ["driving", "walking", "transit", "bicycling"],
                "description": "Mode of travel for directions (default driving)",
            },
        },
        "required": ["action"],
    },
    "handler": maps_action,
}
