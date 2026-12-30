"""iMessage through the local iMessage Hub (127.0.0.1:8765).

Supports text, local attachments, GIF search (Tenor/DDGS), and custom animated meme GIF
generation (Gemini image + Pillow kinetic animation).

Sending waits for the user's own yes (core/confirm.py), then approves the Hub
draft with the Hub's command for a person's approval. The owner chose this on
2026-12-29 so that one yes is enough: the Hub's own macOS dialog is skipped here,
and only here. So _approve() must never run outside a confirm.request() callback.
"""
from __future__ import annotations

import html
import io
import json
import math
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from core import confirm, outcome
from core.appidentity import fold

_URL = "http://127.0.0.1:8765/api/rpc"
_TOKEN = Path.home() / ".imessage-hub" / "token"
_HUB = Path.home() / ".imessage-hub" / "venv" / "bin" / "imessage-hub"
_DOWNLOADS = Path(__file__).resolve().parent.parent / "downloads"
# The owner's nicknames for people and group chats. Local and gitignored.
_PEOPLE = Path(__file__).resolve().parent.parent / "config" / "people.json"


def _rpc(action: str, params: dict, timeout: float = 30.0) -> dict:
    req = urllib.request.Request(
        _URL,
        data=json.dumps({"action": action, "params": params}).encode("utf-8"),
        headers={"Authorization": f"Bearer {_TOKEN.read_text(encoding='utf-8').strip()}",
                 "Content-Type": "application/json"},
        method="POST")
    # No proxy: the token must never leave this machine.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"iMessage Hub: {e.read().decode('utf-8', 'replace')[:300]}") from e


def _approve(draft_id: int) -> dict:
    r = subprocess.run([str(_HUB), "approve", str(int(draft_id)), "--yes"],
                       capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        why = (r.stderr or r.stdout).strip().splitlines() or ["no reason given"]
        return {"sent": False, "message": why[-1][:300]}
    return json.loads(r.stdout)


def _is_handle(text: str) -> bool:
    return "@" in text or sum(c.isdigit() for c in text) >= 7


def _dial(handle: str) -> str:
    """A number with its country code. Without one, Messages guesses, and it sent
    a Dallas number to Vietnam (+84). US area codes never start with 0 or 1."""
    digits = "".join(c for c in handle if c.isdigit())
    if "@" in handle or handle.strip().startswith("+"):
        return handle.strip()
    if len(digits) == 10 and digits[0] in "23456789":
        return "+1" + digits
    if len(digits) == 11 and digits[0] == "1":
        return "+" + digits
    if len(digits) == 10 and digits[0] == "0":
        return "+84" + digits[1:]
    return handle.strip()


def _find(contact: str) -> list[dict]:
    """One-on-one chats for a name; exact name matches win over partial ones."""
    chats = _rpc("imsg_list_chats", {"query": contact, "include_previews": False}).get("chats") or []
    people = {}
    for c in chats:
        handle = str(c.get("chat_identifier") or "")
        if handle and not c.get("is_group"):
            people.setdefault(handle, {"handle": handle, "name": c.get("display_name") or handle,
                                       "chat_id": c.get("chat_id")})
    # The same ten digits under +1 and a wrongly guessed +84 are one person.
    found = [p for h, p in people.items()
             if not (h.startswith("+84") and len(h) == 13 and "+1" + h[3:] in people)]
    exact = [p for p in found if p["name"].casefold() == contact.casefold()]
    return exact or found


def _contacts(name: str) -> list[dict]:
    """Apple Contacts through the Hub, which can read them. One entry per phone
    number; an email only for a person who has no number."""
    r = _rpc("contacts_search", {"query": name})
    if not r.get("readable"):
        raise RuntimeError("the iMessage Hub cannot read Apple Contacts; it needs Full Disk Access")
    out = []
    for c in r.get("contacts") or []:
        phones = [h for h in c["handles"] if "@" not in h]
        out += [{"handle": _dial(h), "name": c["name"], "chat_id": None} for h in phones or c["handles"][:1]]
    return out


def _book() -> dict:
    try:
        return json.loads(_PEOPLE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _tail(handle: str) -> str:
    """What two spellings of one handle share: the email, or the last ten digits."""
    if "@" in handle:
        return handle.strip().casefold()
    return "".join(c for c in handle if c.isdigit())[-10:]


def _entry(section: str, spoken: str) -> dict | None:
    raw_want = " ".join(spoken.casefold().split())
    folded_want = " ".join(fold(w).replace("đ", "d") or w for w in raw_want.split())
    for e in _book().get(section, []):
        aliases = [a.casefold() for a in e.get("aliases", [])]
        if raw_want in aliases:
            return e
        folded_aliases = [" ".join(fold(w).replace("đ", "d") or w for w in a.split()) for a in aliases]
        if folded_want in folded_aliases:
            return e
    return None


def _find_group(group: dict):
    """The group chat whose members are the listed people; asks if that is not one chat."""
    people = {p["name"]: p for p in _book().get("people", [])}
    members = [people[n] for n in group.get("members", []) if n in people]
    known = [[_tail(h) for h in m.get("handles", [])] for m in members if m.get("handles")]
    if not known:
        return None, outcome.ask("imessage", "who is in that group chat?")
    chats = _rpc("imsg_list_chats", {"query": known[0][0], "include_previews": False,
                                     "limit": 100}).get("chats") or []
    hits = []
    for c in chats:
        there = {_tail(str(p.get("handle") or "")) for p in c.get("participants") or []}
        if (c.get("is_group") and len(there) == len(group.get("members", []))
                and all(there & set(k) for k in known)):
            hits.append({"handle": str(c.get("chat_identifier") or ""), "chat_id": c.get("chat_id"),
                         "name": ", ".join(p.get("name") or p.get("handle") for p in c["participants"])})
    if len(hits) != 1:
        why = "which group chat is meant?" if hits else "I cannot find that group chat; what is it called?"
        return None, outcome.ask("imessage", why, matches="; ".join(h["name"] for h in hits[:5]))
    return hits[0], None


def _known_person(entry: dict) -> dict | None:
    """A nickname's chat: by phone number, then by contact name, then by email."""
    handles = entry.get("handles", [])
    for h in [h for h in handles if "@" not in h]:
        for p in _find(_tail(h)):
            return p
        return {"handle": _dial(h), "name": entry["name"], "chat_id": None}
    found = _find(entry.get("search") or entry["name"])
    if len(found) == 1:
        return found[0]
    if handles and not found:
        return {"handle": handles[0], "name": entry["name"], "chat_id": None}
    return None


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "gif").lower()).strip("-")
    return (s[:32] or "gif") + f"-{int(time.time())}"


def _gif_says(description: str, words: str) -> int | None:
    """0 = the GIF says exactly these words, 1 = it starts with them, None = it does not say them."""
    # Tenor often drops accents ("chúc mung"), so compare without them.
    norm = lambda s: " ".join(fold(w).replace("đ", "d") or w for w in re.findall(r"\w+|\"", s))
    # The words must come right after "says": "i don t think it worked" is not "it worked".
    m = re.search(r'\b(?:says?|saying|reads?|reading|words?|written|text|caption) (" )?'
                  + re.escape(norm(words.replace('"', ""))) + r'(?!\w)(.*)', norm(description))
    if not m:
        return None
    rest = m[2].strip()
    return 0 if not rest or (m[1] and rest.startswith('"')) else 1


def search_and_download_gif(query: str, says: str = "") -> tuple[Path, str]:
    """Search Tenor (then DDGS fallback) and save a verified .gif. Returns it with its description.

    With `says`, only a GIF whose description shows those words counts; LookupError if there is none.
    """
    import httpx
    from ddgs import DDGS

    _DOWNLOADS.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": "Mozilla/5.0"}
    # Extra words such as "animated text" pull in unrelated GIFs, so search the words alone.
    query = says or query
    found: list[tuple[str, str]] = []   # (url, description)

    # 1. Try Tenor search page directly (best animated reaction GIFs)
    try:
        slug = re.sub(r"[\W_]+", "-", query.lower()).strip("-")   # keeps accents: "chúc-mừng"
        r = httpx.get(f"https://tenor.com/search/{slug}-gifs", headers=headers, timeout=10.0, follow_redirects=True)
        if r.status_code == 200:
            for url, alt in re.findall(
                    r'<img src="(https://media\d?\.tenor\.com/[^"]+\.gif)"[^>]*? alt="([^"]*)"', r.text):
                # The page shows thumbnails; the same id with AAAAC is the full size.
                full = re.sub(r"//media\d?\.tenor\.com/(\S+?)AAAAM/", r"//media1.tenor.com/m/\1AAAAC/", url)
                found += [(full, html.unescape(alt)), (url, html.unescape(alt))]
    except Exception:
        pass

    # 2. Fallback: DDGS image search for .gif URLs
    if not found:
        try:
            results = list(DDGS().images(f"{query} gif", max_results=12))
            found.extend((r.get("image", ""), str(r.get("title") or "")) for r in results
                         if ".gif" in str(r.get("image", "")).lower())
        except Exception:
            pass

    if says:
        found = [f for f in found if _gif_says(f[1], says) is not None]
        found.sort(key=lambda f: _gif_says(f[1], says))   # stable: Tenor's own order breaks ties
        if not found:
            raise LookupError(f"no GIF found that says '{says}'")

    seen = set()
    for url, description in found:
        if url in seen:
            continue
        seen.add(url)
        try:
            resp = httpx.get(url, headers=headers, timeout=15.0, follow_redirects=True)
            data = resp.content
            if resp.status_code != 200 or len(data) < 1000 or len(data) > 12_000_000:
                continue
            if not (data.startswith(b"GIF87a") or data.startswith(b"GIF89a")):
                continue
            out = _DOWNLOADS / f"{_slug(query)}.gif"
            out.write_bytes(data)
            # Web text that the model will read: words only, and short.
            return out, " ".join(re.findall(r"\w+", description))[:120]
        except Exception:
            continue
    raise RuntimeError(f"Could not download a valid GIF for '{query}'.")


_art_source = ""   # where the last make_gif picture came from, shown before sending


def _generate_base_image(prompt: str, size: int = 480):
    """Try Gemini image generation -> free DDGS cartoon illustration -> comic sunburst fallback."""
    global _art_source
    import httpx
    from PIL import Image, ImageDraw, ImageOps

    try:
        from google import genai
        from google.genai import types
        from memory.config_manager import get_gemini_key

        key = get_gemini_key()
        if key:
            client = genai.Client(api_key=key)
            for model in ("gemini-3.1-flash-image", "gemini-2.5-flash-image"):
                try:
                    resp = client.models.generate_content(
                        model=model,
                        contents=f"Generate a vibrant square comic-style sticker illustration (no text): {prompt}",
                        config=types.GenerateContentConfig(response_modalities=["TEXT", "IMAGE"]),
                    )
                    part = next(p for p in resp.candidates[0].content.parts if p.inline_data)
                    img = ImageOps.fit(Image.open(io.BytesIO(part.inline_data.data)).convert("RGBA"), (size, size))
                    _art_source = "newly drawn by Gemini"
                    return img
                except Exception:
                    continue
    except Exception:
        pass

    # Free high-quality cartoon/meme illustration search via DDGS (zero quota limits)
    try:
        from ddgs import DDGS

        results = list(DDGS().images(f"{prompt} cartoon cute meme", max_results=8))
        for r in results:
            url = r.get("image") or r.get("thumbnail") or ""
            if not url.startswith("http"):
                continue
            try:
                resp = httpx.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=8.0, follow_redirects=True)
                if resp.status_code == 200 and len(resp.content) > 4000:
                    img = ImageOps.fit(Image.open(io.BytesIO(resp.content)).convert("RGBA"), (size, size))
                    _art_source = "a picture found on the web, not newly drawn"
                    return img
            except Exception:
                continue
    except Exception:
        pass

    # Clean comic sunburst fallback (works offline)
    _art_source = "a plain background, image generation failed"
    img = Image.new("RGBA", (size, size), (255, 240, 245, 255))
    draw = ImageDraw.Draw(img)
    colors = [(255, 183, 197, 255), (255, 217, 92, 255), (147, 197, 253, 255), (167, 243, 208, 255)]
    for i in range(16):
        draw.pieslice([-size, -size, size * 2, size * 2], i * 22.5, (i + 1) * 22.5, fill=colors[i % len(colors)])
    return img


def make_custom_gif(prompt: str, caption: str = "", size: int = 480) -> Path:
    """Create a 480x480 animated meme GIF with bounce zoom, sparkles, and bold kinetic caption."""
    from PIL import Image, ImageDraw, ImageFont

    _DOWNLOADS.mkdir(parents=True, exist_ok=True)
    base = _generate_base_image(prompt, size=size)

    try:
        font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Impact.ttf", 52)
    except Exception:
        font = ImageFont.load_default()

    frames = []
    n_frames = 18
    label = caption.strip().upper()[:28]   # no caption, no words on the picture

    for i in range(n_frames):
        phase = (2 * math.pi * i) / n_frames
        scale = 1.0 + 0.06 * math.sin(phase)
        sw = int(size * scale)
        zoomed = base.resize((sw, sw), Image.Resampling.LANCZOS)
        off = (sw - size) // 2
        frame = zoomed.crop((off, off, off + size, off + size)).copy()
        draw = ImageDraw.Draw(frame)

        # Twinkling comic sparkles
        for k, (sx, sy) in enumerate([(55, 65), (size - 60, 75), (70, size - 130), (size - 70, size - 125)]):
            r = int(8 + 6 * math.sin(phase + k * 1.6))
            if r > 4:
                draw.line([(sx - r, sy), (sx + r, sy)], fill=(255, 255, 255, 255), width=3)
                draw.line([(sx, sy - r), (sx, sy + r)], fill=(255, 255, 255, 255), width=3)

        # Bouncy kinetic caption with bold comic outline
        if label:
            bbox = draw.textbbox((0, 0), label, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            tx = (size - tw) // 2
            ty = size - th - 26 + int(7 * math.sin(phase * 2))
            for dx in (-3, -2, 0, 2, 3):
                for dy in (-3, -2, 0, 2, 3):
                    if dx or dy:
                        draw.text((tx + dx, ty + dy), label, font=font, fill=(20, 20, 20, 255))
            draw.text((tx, ty), label, font=font, fill=(255, 245, 110, 255))

        frames.append(frame.convert("P", palette=Image.Palette.ADAPTIVE))

    out = _DOWNLOADS / f"{_slug(label or prompt)}.gif"
    frames[0].save(
        out,
        save_all=True,
        append_images=frames[1:],
        duration=65,
        loop=0,
        optimize=True,
    )
    return out


def _resolve_person(contact: str):
    group = _entry("groups", contact)
    if group:
        return _find_group(group)
    entry = _entry("people", contact)
    if entry:
        person = _known_person(entry)
        if person:
            return person, None
        contact = entry.get("search") or entry["name"]
    if _is_handle(contact):
        number = _dial(contact)
        if "@" not in number and not number.startswith("+"):
            return None, outcome.ask("imessage", f"which country code does {contact} have?")
        return {"handle": number, "name": number, "chat_id": None}, None
    found = _find(contact) or _contacts(contact)
    if not found:
        return None, outcome.ask("imessage", f"no chat or contact matches {contact}; what is the phone number?")
    if len(found) > 1:
        return None, outcome.ask("imessage", "which one is meant?",
                                 matches=", ".join(f"{p['name']} ({p['handle']})" for p in found[:5]))
    if "@" not in found[0]["handle"] and not found[0]["handle"].startswith("+"):
        return None, outcome.ask("imessage", f"which country code does {found[0]['handle']} have?")
    return found[0], None


def _send(contact: str, text: str = "", attachment_path: str = "", summary_label: str = "", same: str = "") -> str:
    if not contact or (not text and not attachment_path):
        return outcome.failed("imessage", "send needs a contact and either text or an attachment")
    if attachment_path:
        from core import secguard
        if secguard.is_secret_path(attachment_path):
            return outcome.failed("imessage", f"refused to attach secret or protected file: {Path(attachment_path).name}")
    person, err = _resolve_person(contact)
    if err:
        return err

    def run() -> str:
        params = {
            "recipient_handle": person["handle"],
            "recipient_name": person["name"],
            "chat_id": person["chat_id"],
            "body": text,
        }
        if attachment_path:
            params["attachment_path"] = str(attachment_path)
        draft = _rpc("draft_create", params)
        try:
            res = _approve(draft["id"])
        except subprocess.TimeoutExpired:
            return outcome.unverified("imessage", "the Hub took too long; check Messages before sending again",
                                      to=person["name"])
        if res.get("sent"):
            return outcome.unverified("imessage", "handed to Messages; it shows there if delivery fails",
                                      to=person["name"])
        return outcome.failed("imessage", str(res.get("message") or res.get("error") or "the Hub did not send it"),
                              to=person["name"])

    if summary_label:
        detail = f"{summary_label} + file: {attachment_path}" if attachment_path else summary_label
    elif text and attachment_path:
        detail = f"{text} + file: {attachment_path}"
    elif attachment_path:
        detail = f"file: {attachment_path}"
    else:
        detail = text
    res = confirm.request(
        key="imessage_gif" if attachment_path else "imessage",
        title=f"Send iMessage to {person['name']} ({person['handle']})",
        detail=detail,
        run=run,
        same=same,
    )
    if attachment_path and "[CONFIRMATION_PENDING]" in res:
        res += " Do NOT call imessage(action='send') afterward — this confirmation already sends the GIF."
    return res


def _resolve_who(contact: str) -> tuple[dict | None, str | None]:
    """Resolve a contact/nickname/group into an RPC selector ({chat_id} or {contact})."""
    if _entry("people", contact) or _entry("groups", contact):
        person, err = _resolve_person(contact)
        if err:
            return None, err
        who = ({"chat_id": person["chat_id"]} if person["chat_id"] is not None
               else {"contact": person["handle"]})
        return {**who, "_person": person}, None
    return {"contact": contact}, None


def imessage(parameters: dict, player=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or "").strip().lower()
    contact = str(p.get("contact") or "").strip()
    text = str(p.get("text") or "").strip()
    query = str(p.get("query") or "").strip()
    gif_query = str(p.get("gif_query") or "").strip()
    gif_text = str(p.get("gif_text") or "").strip()
    caption = str(p.get("caption") or "").strip()
    attachment_path = str(p.get("attachment_path") or "").strip()
    item_id = p.get("item_id")
    destination = str(p.get("destination") or "").strip()
    same = "|".join((action, contact, text, gif_query, gif_text, caption, attachment_path)).casefold()
    try:
        if action in ("send", "send_gif", "make_gif"):
            repeat = confirm.already(same)
            if repeat:
                return repeat
        if (action == "send" and not attachment_path and len(text.split()) <= 10
                and re.search(r"\bgif\b", text, re.IGNORECASE)):
            return outcome.failed("imessage", "that would send the words, not a GIF. Call send_gif, "
                                              "or make_gif to create a new one, with gif_query")
        if action == "send":
            return _send(contact, text, attachment_path=attachment_path, same=same)
        if action == "send_gif":
            if not contact or not (gif_query or gif_text):
                return outcome.failed("imessage", "send_gif needs contact and gif_query or gif_text")
            try:
                gif_path, shows = search_and_download_gif(gif_query, gif_text)
            except LookupError as e:
                return outcome.failed("imessage", f"{e}. Offer to create one: make_gif with caption='{gif_text}'")
            # Say what was found, not what was asked for, so a wrong GIF is caught before the yes.
            return _send(contact, text, attachment_path=str(gif_path), summary_label=f"GIF that shows: {shows or 'unknown, no description'}", same=same)
        if action == "make_gif":
            if not contact or not (gif_query or caption):
                return outcome.failed("imessage", "make_gif needs contact and gif_query or caption")
            gif_path = make_custom_gif(gif_query or caption, caption=caption)
            return _send(contact, text, attachment_path=str(gif_path), summary_label=f"Custom GIF ({caption or gif_query}), {_art_source}", same=same)
        if action == "style":
            res = _rpc("voice_get_profile", {"contact": contact} if contact else {})
        elif action == "learn_voice":
            res = _rpc("voice_build_profile", {"contact": contact} if contact else {})
        elif action == "read":
            if not contact:
                return outcome.failed("imessage", "read needs a contact")
            who, err = _resolve_who(contact)
            if err:
                return err
            rpc_who = {k: v for k, v in who.items() if not k.startswith("_")}
            res = _rpc("imsg_read_chat", {**rpc_who, "limit": 15})
        elif action == "smart_reply":
            if not contact:
                return outcome.failed("imessage", "smart_reply needs a contact")
            who, err = _resolve_who(contact)
            if err:
                return err
            rpc_who = {k: v for k, v in who.items() if not k.startswith("_")}
            person_name = (who.get("_person") or {}).get("name") or contact
            person_handle = (who.get("_person") or {}).get("handle") or contact
            from concurrent.futures import ThreadPoolExecutor
            bundle: dict = {"contact": person_name}
            def _get_msgs():
                return _rpc("imsg_read_chat", {**rpc_who, "limit": 10}, timeout=8.0)
            def _get_voice():
                try:
                    return _rpc("voice_get_profile", {"contact": person_handle}, timeout=5.0)
                except Exception:
                    return _rpc("voice_get_profile", {}, timeout=5.0)
            def _get_prof():
                return _rpc("contact_profile", {"contact": person_handle}, timeout=5.0)
            with ThreadPoolExecutor(max_workers=3) as ex:
                f_msgs, f_voice, f_prof = ex.submit(_get_msgs), ex.submit(_get_voice), ex.submit(_get_prof)
                try:
                    bundle["recent_messages"] = f_msgs.result()
                except Exception as e:
                    bundle["recent_messages_error"] = str(e)
                try:
                    bundle["voice_style"] = f_voice.result()
                except Exception:
                    pass
                try:
                    bundle["contact_profile"] = f_prof.result()
                except Exception:
                    pass
            res = bundle
        elif action == "inbox":
            triage = _rpc("imsg_get_triage_inbox", {"only_needs_reply": True, "limit": 15})
            staged = {}
            try:
                staged = _rpc("staged_list", {"status": "pending", "limit": 10})
            except Exception:
                pass
            res = {"inbox": triage, "pending_staged_items": staged}
        elif action == "search":
            q = query or text
            if not q:
                return outcome.failed("imessage", "search needs a query")
            params = {"query": q, "limit": 15}
            if contact:
                who, err = _resolve_who(contact)
                if not err and who:
                    params["contact"] = (who.get("_person") or {}).get("handle") or contact
            res = _rpc("imsg_search_messages", params)
        elif action == "chats":
            params = {"limit": 20, "include_previews": False}
            if query or contact:
                params["query"] = query or contact
            res = _rpc("imsg_list_chats", params)
        elif action == "profile":
            if not contact:
                return outcome.failed("imessage", "profile needs a contact")
            who, err = _resolve_who(contact)
            if err:
                return err
            handle = (who.get("_person") or {}).get("handle") or contact
            res = _rpc("contact_profile", {"contact": handle})
        elif action == "staged":
            res = _rpc("staged_list", {"status": "pending", "limit": 15})
        elif action == "sync_staged":
            if item_id is None:
                return outcome.failed("imessage", "sync_staged needs item_id (call action='staged' first)")
            iid = int(item_id)
            dest = destination or None
            def _do_sync() -> str:
                r = _rpc("staged_sync", {"item_id": iid, **({"destination": dest} if dest else {})})
                return outcome.done("imessage", synced=iid, result=str(r)[:300])
            return confirm.request(
                key=f"imessage_sync_staged:{iid}",
                title=f"Sync staged iMessage item #{iid} to {dest or 'Apple Calendar/Reminders'}",
                detail=f"item_id={iid}, destination={dest or 'default'}",
                run=_do_sync,
            )
        elif action == "drafts":
            if item_id is not None:
                res = _rpc("draft_update_or_discard", {"draft_id": int(item_id), "discard": True})
            else:
                res = _rpc("draft_list", {"status": "pending", "limit": 15})
        else:
            return outcome.failed("imessage", f"unknown action '{action}'")
        from core import secguard
        secguard.note_untrusted_result()
        return outcome.untrusted("imessage", json.dumps(res, ensure_ascii=False)[:8000])
    except Exception as e:
        return outcome.failed("imessage", f"{type(e).__name__}: {e}")


TOOL = {
    "name": "imessage",
    "description": (
        "The user's full iMessage/SMS hub (text, photos, Tenor GIFs, custom meme GIFs, triage, search, voice twin, commitments). "
        "send = FAST 1-step send: whenever the user already says what to text ('nhắn cho TT là...', 'text chú ...'), call send IMMEDIATELY without calling smart_reply/style/read first! NEVER call 'send' for a GIF or after send_gif/make_gif! "
        "smart_reply = ONLY when the user asks you to read a thread and compose a reply without giving the wording ('trả lời chú giùm anh'): fetches recent chat, voice style, and profile in one parallel call. "
        "style = how the user texts this contact. learn_voice = rebuild the user's texting voice profile from sent messages. "
        "send_gif = DEFAULT for any GIF request: searches Tenor for a real animated GIF matching 'gif_query' and sends it directly to 'contact' once confirmed. "
        "If the user wants certain words in the GIF ('a GIF that says It Worked'), put those exact words in 'gif_text', never paraphrased. "
        "Before the yes, tell the user what the found GIF shows. "
        "make_gif = when the user asks to create, draw or generate a NEW GIF; caption is optional and only for words they want on it; sends directly once confirmed. "
        "read = recent messages with a contact. inbox = unread/needs-reply triage plus extracted commitments/reminders. "
        "search = search all iMessage history by 'query' (optional 'contact'). chats = list recent 1-on-1 & group chats. "
        "profile = relationship dossier for 'contact'. staged = list calendar events/reminders extracted from texts. "
        "sync_staged = sync a staged item (by 'item_id') to Apple Calendar/Reminders/Notes (confirmed). drafts = list or discard pending drafts. "
        "contact may be a nickname or a group as the user says it ('chú', 'dì', 'TT', 'family', 'gia đình'); pass it unchanged, do not ask who that is. "
        "Always use this for iMessage, never send_message."),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": [
                "smart_reply", "style", "learn_voice", "send", "send_gif", "make_gif",
                "read", "inbox", "search", "chats", "profile", "staged", "sync_staged", "drafts"
            ]},
            "contact": {"type": "STRING", "description": (
                "the name exactly as the user says it, never translated: 'chú Khan' stays "
                "'chú Khan', not 'Uncle Khan'. Or a phone number or email")},
            "text": {"type": "STRING", "description": "for send/send_gif/make_gif: optional message text"},
            "query": {"type": "STRING", "description": "for search or chats: keyword to search across iMessages or chat list"},
            "gif_query": {"type": "STRING", "description": "for send_gif or make_gif: what the GIF should show (e.g. 'Asian man thumbs up' or 'shiba inu sunglasses')"},
            "gif_text": {"type": "STRING", "description": "for send_gif: the exact words that must be written in the GIF, only as the user said them (e.g. 'It Worked'). No style words such as 'animated text'. Leave out if the user named no words"},
            "caption": {"type": "STRING", "description": "for make_gif: short bold meme text overlaid on the animated GIF (e.g. 'NICE TRY!')"},
            "attachment_path": {"type": "STRING", "description": "for send: optional local file path to a photo, video, or GIF"},
            "item_id": {"type": "INTEGER", "description": "for sync_staged (staged item ID) or drafts (draft ID to discard)"},
            "destination": {"type": "STRING", "description": "for sync_staged: optional destination ('apple_calendar', 'apple_reminders', 'apple_notes')"},
        },
        "required": ["action"],
    },
    "handler": imessage,
}
