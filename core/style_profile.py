"""Local style profile learned from the owner's own exports. Never uploaded.

Sources: X/Twitter archive (tweets.js / tweets.json), Facebook/Instagram/Messenger
JSON or HTML dumps, plain text, and iMessage Hub voice_get_profile when available.
The profile stays in memory/style_profile.json.
"""
from __future__ import annotations

import json
import re
import zipfile
from collections import Counter
from pathlib import Path

_PATH = Path(__file__).resolve().parent.parent / "memory" / "style_profile.json"
_CORPUS = Path(__file__).resolve().parent.parent / "memory" / "style_corpus"

_EMOJI = re.compile(
    "["
    "\U0001F300-\U0001F6FF"
    "\U0001F900-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\u2600-\u26FF"
    "]+"
)
_WORD = re.compile(r"[^\W\d_]{2,}", re.UNICODE)
_VI_PARTICLES = ("nha", "nhé", "nha", "đi", "với", "ừ", "ờ", "ha", "á", "ạ", "ơi", "luôn", "rồi")
_SLANG = ("lol", "lmao", "omg", "vl", "vcl", "dm", "ukm", "okela", "oke", "ib", "rep")


def _texts_from_json(data) -> list[str]:
    out = []
    if isinstance(data, str):
        if data.strip():
            out.append(data.strip())
        return out
    if isinstance(data, list):
        for item in data:
            out.extend(_texts_from_json(item))
        return out
    if not isinstance(data, dict):
        return out
    for key in ("full_text", "text", "content", "message", "body", "tweet"):
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            out.append(val.strip())
        elif isinstance(val, dict):
            out.extend(_texts_from_json(val))
    for key in ("tweets", "messages", "data", "items"):
        if key in data:
            out.extend(_texts_from_json(data[key]))
    return out


def _decode_meta(text: str) -> str:
    # Facebook/Instagram dumps often store UTF-8 as latin-1 mojibake.
    try:
        return text.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return text


def extract_texts(path: Path) -> list[str]:
    path = Path(path)
    texts: list[str] = []
    if path.is_dir():
        for child in path.rglob("*"):
            if child.is_file() and child.suffix.lower() in {".json", ".js", ".txt", ".md", ".csv", ".html"}:
                texts.extend(extract_texts(child))
        return texts
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("utf-8", "replace")
    suffix = path.suffix.lower()
    name = path.name.lower()
    if suffix in {".json", ".js"} or name.startswith("tweets"):
        blob = text
        if suffix == ".js" or blob.lstrip().startswith("window."):
            eq = blob.find("=")
            blob = blob[eq + 1:].strip().rstrip(";") if eq != -1 else blob
        try:
            texts.extend(_decode_meta(t) for t in _texts_from_json(json.loads(blob)))
            return texts
        except ValueError:
            pass
    if suffix == ".html":
        plain = re.sub(r"<[^>]+>", " ", text)
        texts.extend(line.strip() for line in plain.splitlines() if len(line.strip()) > 2)
        return texts
    texts.extend(line.strip() for line in text.splitlines() if line.strip())
    return texts


def extract_zip(path: Path) -> list[str]:
    texts = []
    with zipfile.ZipFile(path) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = info.filename.lower()
            if not name.endswith((".json", ".js", ".txt", ".md", ".csv", ".html")):
                continue
            raw = zf.read(info)
            tmp = _CORPUS / Path(info.filename).name
            tmp.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(raw)
            texts.extend(extract_texts(tmp))
    return texts


def build_profile(texts: list[str], source: str = "") -> dict:
    cleaned = [t.strip() for t in texts if t and t.strip() and not t.startswith("RT @")]
    cleaned = cleaned[:8000]
    words = Counter()
    emoji = Counter()
    particles = Counter()
    slang = Counter()
    lengths = []
    vi = 0
    for t in cleaned:
        lengths.append(len(t))
        low = t.casefold()
        if any(ch in low for ch in "ăâêôơưđáàảãạ"):
            vi += 1
        for w in _WORD.findall(low):
            words[w] += 1
            if w in _VI_PARTICLES:
                particles[w] += 1
            if w in _SLANG:
                slang[w] += 1
        for e in _EMOJI.findall(t):
            emoji[e] += 1
    n = max(1, len(cleaned))
    profile = {
        "source": source,
        "samples": len(cleaned),
        "avg_length": round(sum(lengths) / n, 1) if cleaned else 0,
        "vietnamese_share": round(vi / n, 3) if cleaned else 0,
        "top_words": [w for w, _ in words.most_common(40)],
        "particles": [w for w, _ in particles.most_common(12)],
        "slang": [w for w, _ in slang.most_common(12)],
        "emoji": [w for w, _ in emoji.most_common(12)],
        "examples": cleaned[:12],
        "tone": "casual Vietnamese, short bursts" if vi / n > 0.25 else "casual, short messages",
    }
    return profile


def save_profile(profile: dict) -> Path:
    _PATH.parent.mkdir(parents=True, exist_ok=True)
    _PATH.write_text(json.dumps(profile, indent=2, ensure_ascii=False), encoding="utf-8")
    return _PATH


def load_profile() -> dict:
    if not _PATH.exists():
        return {}
    try:
        data = json.loads(_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def ingest(path: str, source: str = "") -> dict:
    p = Path(path).expanduser()
    if not p.exists():
        raise FileNotFoundError(f"no export at {p}")
    _CORPUS.mkdir(parents=True, exist_ok=True)
    texts = extract_zip(p) if p.suffix.lower() == ".zip" else extract_texts(p)
    # Keep a local copy of extracted lines only, never upload.
    (_CORPUS / "lines.txt").write_text("\n".join(texts[:8000]), encoding="utf-8")
    profile = build_profile(texts, source=source or p.name)
    try:
        from actions.imessage import _rpc
        hub = _rpc("voice_get_profile", {})
        if isinstance(hub, dict):
            profile["hub_voice"] = {
                "guide": str(hub.get("voice_guide") or hub.get("guide") or "")[:1500],
                "examples": (hub.get("contact_specific_sent_examples")
                             or hub.get("examples") or [])[:8],
            }
    except Exception:
        pass
    save_profile(profile)
    return profile


def guide() -> str:
    p = load_profile()
    if not p:
        return "No local style profile yet. Import an export with style_profile."
    lines = [
        f"Tone: {p.get('tone')}",
        f"Average length: {p.get('avg_length')} chars; Vietnamese share: {p.get('vietnamese_share')}",
        "Particles: " + ", ".join(p.get("particles") or []) ,
        "Slang: " + ", ".join(p.get("slang") or []),
        "Emoji: " + " ".join(p.get("emoji") or []),
        "Examples:",
    ]
    lines.extend(f"- {ex}" for ex in (p.get("examples") or [])[:8])
    hub = p.get("hub_voice") or {}
    if hub.get("guide"):
        lines.append("Hub voice guide:\n" + hub["guide"][:800])
    return "\n".join(lines)
