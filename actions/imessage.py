"""iMessage through the local iMessage Hub (127.0.0.1:8765).

Supports text, local attachments, GIF search (Tenor/DDGS), and custom animated meme GIF
generation (Gemini image + Pillow kinetic animation).

Sending waits for the user's own yes (core/confirm.py), then approves the Hub
draft with the Hub's command for a person's approval. The owner chose this on
2026-12-29 so that one yes is enough: the Hub's own macOS dialog is skipped here,
and only here. So _approve() must never run outside a confirm.request() callback.
"""
from __future__ import annotations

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

_URL = "http://127.0.0.1:8765/api/rpc"
_TOKEN = Path.home() / ".imessage-hub" / "token"
_HUB = Path.home() / ".imessage-hub" / "venv" / "bin" / "imessage-hub"
_DOWNLOADS = Path(__file__).resolve().parent.parent / "downloads"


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


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "gif").lower()).strip("-")
    return (s[:32] or "gif") + f"-{int(time.time())}"


def search_and_download_gif(query: str) -> Path:
    """Search Tenor (then DDGS fallback) for a GIF matching query and save a verified .gif locally."""
    import httpx
    from ddgs import DDGS

    _DOWNLOADS.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": "Mozilla/5.0"}
    urls: list[str] = []

    # 1. Try Tenor search page directly (best animated reaction GIFs)
    try:
        slug = re.sub(r"[^a-z0-9]+", "-", query.lower()).strip("-")
        r = httpx.get(f"https://tenor.com/search/{slug}-gifs", headers=headers, timeout=10.0, follow_redirects=True)
        if r.status_code == 200:
            urls.extend(re.findall(r"https://media\d?\.tenor\.com/[^\s\"'<>]+\.gif", r.text))
    except Exception:
        pass

    # 2. Fallback: DDGS image search for .gif URLs
    if not urls:
        try:
            results = list(DDGS().images(f"{query} gif", max_results=12))
            urls.extend(r.get("image", "") for r in results if ".gif" in str(r.get("image", "")).lower())
        except Exception:
            pass

    seen = set()
    for url in urls:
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
            return out
        except Exception:
            continue
    raise RuntimeError(f"Could not download a valid GIF for '{query}'.")


def _generate_base_image(prompt: str, size: int = 480):
    """Try Gemini image generation -> free DDGS cartoon illustration -> comic sunburst fallback."""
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
                    return ImageOps.fit(Image.open(io.BytesIO(part.inline_data.data)).convert("RGBA"), (size, size))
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
                    return ImageOps.fit(Image.open(io.BytesIO(resp.content)).convert("RGBA"), (size, size))
            except Exception:
                continue
    except Exception:
        pass

    # Clean comic sunburst fallback (works offline)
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
    label = (caption or prompt).strip().upper()[:28]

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
    if _is_handle(contact):
        number = _dial(contact)
        if "@" not in number and not number.startswith("+"):
            return None, outcome.ask("imessage", f"which country code does {contact} have?")
        return {"handle": number, "name": number, "chat_id": None}, None
    found = _find(contact)
    if not found:
        return None, outcome.ask("imessage", f"no iMessage chat matches {contact}; what is the phone number?")
    if len(found) > 1:
        return None, outcome.ask("imessage", "which one is meant?",
                                 matches=", ".join(f"{p['name']} ({p['handle']})" for p in found[:5]))
    return found[0], None


def _send(contact: str, text: str = "", attachment_path: str = "", summary_label: str = "") -> str:
    if not contact or (not text and not attachment_path):
        return outcome.failed("imessage", "send needs a contact and either text or an attachment")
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

    detail = summary_label or text or Path(attachment_path).name
    res = confirm.request(
        key="imessage_gif" if attachment_path else "imessage",
        title=f"Send iMessage to {person['name']} ({person['handle']})",
        detail=detail,
        run=run,
    )
    if attachment_path and "[CONFIRMATION_PENDING]" in res:
        res += " Do NOT call imessage(action='send') afterward — this confirmation already sends the GIF."
    return res


def imessage(parameters: dict, player=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or "").strip().lower()
    contact = str(p.get("contact") or "").strip()
    text = str(p.get("text") or "").strip()
    gif_query = str(p.get("gif_query") or "").strip()
    caption = str(p.get("caption") or "").strip()
    attachment_path = str(p.get("attachment_path") or "").strip()
    try:
        if action == "send":
            return _send(contact, text, attachment_path=attachment_path)
        if action == "send_gif":
            if not contact or not gif_query:
                return outcome.failed("imessage", "send_gif needs both contact and gif_query")
            gif_path = search_and_download_gif(gif_query)
            return _send(contact, text, attachment_path=str(gif_path), summary_label=f"GIF ({gif_query}): {gif_path.name}")
        if action == "make_gif":
            if not contact or not (gif_query or caption):
                return outcome.failed("imessage", "make_gif needs contact and gif_query or caption")
            gif_path = make_custom_gif(gif_query or caption, caption=caption)
            return _send(contact, text, attachment_path=str(gif_path), summary_label=f"Custom GIF ({caption or gif_query}): {gif_path.name}")
        if action == "style":
            res = _rpc("voice_get_profile", {"contact": contact} if contact else {})
        elif action == "read":
            if not contact:
                return outcome.failed("imessage", "read needs a contact")
            res = _rpc("imsg_read_chat", {"contact": contact, "limit": 15})
        elif action == "inbox":
            res = _rpc("imsg_get_triage_inbox", {"only_needs_reply": True, "limit": 15})
        else:
            return outcome.failed("imessage", f"unknown action '{action}'")
        return outcome.untrusted("imessage", json.dumps(res, ensure_ascii=False)[:8000])
    except Exception as e:
        return outcome.failed("imessage", f"{type(e).__name__}: {e}")


TOOL = {
    "name": "imessage",
    "description": (
        "The user's iMessage/SMS (text, photos, Tenor GIFs, and custom generated meme GIFs). "
        "style = how the user texts this contact; call it before writing a message for them. "
        "send = send plain 'text' (or local 'attachment_path') to 'contact'. NEVER call 'send' for a GIF or after send_gif/make_gif! "
        "send_gif = DEFAULT for any GIF request: searches Tenor for a real animated GIF matching 'gif_query' and sends it directly to 'contact' once confirmed. "
        "make_gif = ONLY when user asks to draw/generate a custom meme with specific overlaid 'caption' text; sends directly once confirmed. "
        "read = recent messages with a contact. inbox = messages that need a reply. "
        "Always use this for iMessage, never send_message."),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["style", "send", "send_gif", "make_gif", "read", "inbox"]},
            "contact": {"type": "STRING", "description": (
                "the name exactly as the user says it, never translated: 'chú Khan' stays "
                "'chú Khan', not 'Uncle Khan'. Or a phone number or email")},
            "text": {"type": "STRING", "description": "for send/send_gif/make_gif: optional message text"},
            "gif_query": {"type": "STRING", "description": "for send_gif or make_gif: what the GIF should show (e.g. 'Asian man thumbs up' or 'shiba inu sunglasses')"},
            "caption": {"type": "STRING", "description": "for make_gif: short bold meme text overlaid on the animated GIF (e.g. 'NICE TRY!')"},
            "attachment_path": {"type": "STRING", "description": "for send: optional local file path to a photo, video, or GIF"},
        },
        "required": ["action"],
    },
    "handler": imessage,
}
