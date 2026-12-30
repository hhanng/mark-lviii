"""Shared security guards for Mochi tools.

Centralizes:
- Secret file read deny-list (aligned with iMessage Hub).
- Protected write/modify path deny-list (Mochi repo, dotfiles, ~/Library, ~/.imessage-hub).
- Sensitive frontmost-app detection (terminals, IDEs, agent apps, Hub Web Inbox).
- Per-turn untrusted-content taint tracking (blocks prompt-injected save_memory).
"""
from __future__ import annotations

import platform
import subprocess
import threading
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

_SECRET_FILENAMES = {
    ".env",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "api_keys.json",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    "authorized_keys",
    "known_hosts",
    "credentials",
    "credentials.json",
    "token",
    "token.json",
    "outbox_secret",
    "hub.db",
    "chat.db",
    "passwd",
    "shadow",
    "jarvis.key",
}

_SECRET_EXTENSIONS = {
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".kdbx",
    ".keychain",
    ".keychain-db",
    ".jks",
}

_SENSITIVE_APPS = {
    "terminal",
    "iterm",
    "iterm2",
    "warp",
    "alacritty",
    "kitty",
    "ghostty",
    "wezterm",
    "hyper",
    "code",
    "visual studio code",
    "cursor",
    "windsurf",
    "antigravity",
    "claude",
    "xcode",
    "pycharm",
    "intellij idea",
    "zed",
    "script editor",
    "automator",
    "shortcuts",
    "keychain access",
    "system settings",
    "messages",
    "mail",
    "1password",
    "bitwarden",
}


def _safe_resolve(path: Path | str) -> Path:
    try:
        return Path(path).expanduser().resolve()
    except Exception:
        return Path(path).expanduser()


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _secret_roots() -> list[Path]:
    home = Path.home().resolve()
    return [
        home / ".ssh",
        home / ".aws",
        home / ".gnupg",
        home / ".kube",
        home / ".imessage-hub",
        home / ".config" / "gcloud",
        home / "Library" / "Keychains",
        home / "Library" / "Cookies",
        home / "Library" / "Messages",
        BASE_DIR / "config" / "certs",
    ]


def is_secret_path(path: Path | str) -> bool:
    """True when reading this path would expose secrets, tokens, keys, or private DBs."""
    p = _safe_resolve(path)
    name = p.name.lower()
    if name in _SECRET_FILENAMES or name.startswith(".env."):
        return True
    if p.suffix.lower() in _SECRET_EXTENSIONS:
        return True
    for root in _secret_roots():
        if _is_under(p, root):
            return True
    return False


def is_protected_write_path(path: Path | str) -> bool:
    """True when writing/moving/copying/renaming to this path could hijack Mochi or the Mac."""
    p = _safe_resolve(path)
    home = Path.home().resolve()

    if is_secret_path(p):
        return True

    # Never allow tools to overwrite Mochi's own code, plugins, config, or memory
    if _is_under(p, BASE_DIR):
        return True

    # Never write into ~/Library (LaunchAgents, Keychains, Preferences, Messages, etc.)
    if _is_under(p, home / "Library"):
        return True

    # Never write to home-level dotfiles or dot-directories (~/.zshrc, ~/.ssh, ~/.claude, etc.)
    try:
        rel = p.relative_to(home)
        if rel.parts and rel.parts[0].startswith("."):
            return True
    except ValueError:
        # Outside home directory: block system roots (resolved to handle macOS /etc -> /private/etc)
        for sys_root in (Path("/etc"), Path("/private/etc"), Path("/private/var"),
                         Path("/System"), Path("/usr"), Path("/bin"),
                         Path("/sbin"), Path("/Library"), Path("/opt"), Path("/Applications")):
            if _is_under(p, _safe_resolve(sys_root)):
                return True

    return False


def frontmost_is_sensitive() -> str | None:
    """Return the frontmost app/window label if it is a terminal, IDE, agent app, or Hub Web Inbox."""
    if platform.system() != "Darwin":
        return None
    try:
        r = subprocess.run(
            [
                "osascript",
                "-e",
                'tell application "System Events" to get name of first application process whose frontmost is true',
            ],
            capture_output=True,
            text=True,
            timeout=2,
        )
        app = (r.stdout or "").strip()
        if not app:
            return None
        if app.lower() in _SENSITIVE_APPS:
            return app
        # Also check browser window title for iMessage Hub Web Inbox
        if app.lower() in ("safari", "google chrome", "arc", "brave browser", "firefox", "microsoft edge", "comet"):
            r2 = subprocess.run(
                [
                    "osascript",
                    "-e",
                    'tell application "System Events" to get name of front window of (first application process whose frontmost is true)',
                ],
                capture_output=True,
                text=True,
                timeout=2,
            )
            title = (r2.stdout or "").strip()
            low = title.lower()
            if "imessage hub" in low or "127.0.0.1:8765" in low or "localhost:8765" in low:
                return f"{app} ({title[:40]})"
    except Exception:
        pass
    return None


# ── Per-turn untrusted taint tracking ────────────────────────────────────────
# If untrusted external content (web page, iMessage, file read, clipboard) entered
# the model context since the user last spoke, block save_memory so injected text
# cannot poison long-term memory.
_taint_lock = threading.Lock()
_turn_tainted = False


def note_untrusted_result() -> None:
    global _turn_tainted
    with _taint_lock:
        _turn_tainted = True


def note_user_spoke() -> None:
    global _turn_tainted
    with _taint_lock:
        _turn_tainted = False


def is_turn_tainted() -> bool:
    with _taint_lock:
        return _turn_tainted

# ── Outbound URL gate (kept from the cloud security pass) ─────────────────────
import re
from urllib.parse import urlparse

_FAMILIAR = (
    "google.com", "youtube.com", "github.com", "gmail.com", "apple.com",
    "icloud.com", "wikipedia.org", "stackoverflow.com", "microsoft.com",
    "live.com", "outlook.com", "office.com",
)
_URL = re.compile(r"https?://[^\s]+", re.I)
_TOKENISH = re.compile(r"[A-Za-z0-9_\-]{24,}")


def taint(source: str = "external") -> None:
    note_untrusted_result()


def clear() -> None:
    note_user_spoke()


def note_result(text: str, source: str = "tool") -> None:
    blob = str(text or "")
    if "<<<UNTRUSTED" in blob or "UNTRUSTED_EXTERNAL_DATA" in blob:
        note_untrusted_result()


def _host_familiar(host: str) -> bool:
    host = (host or "").lower().rstrip(".")
    if not host:
        return False
    return any(host == item or host.endswith("." + item) for item in _FAMILIAR)


def url_risk(url: str) -> str:
    if not is_turn_tainted():
        return ""
    raw = (url or "").strip()
    if not raw or raw.casefold() in ("about:blank", "about:blank/"):
        return ""
    parsed = urlparse(raw if "://" in raw else "https://" + raw)
    if parsed.scheme and parsed.scheme not in ("http", "https", "about"):
        return f"scheme {parsed.scheme}"
    if parsed.query:
        return "query parameters"
    if parsed.hostname and not _host_familiar(parsed.hostname):
        return "unfamiliar domain"
    return ""


def query_risk(query: str) -> str:
    if not is_turn_tainted():
        return ""
    text = str(query or "")
    for match in _URL.findall(text):
        why = url_risk(match)
        if why:
            return why
    if _TOKENISH.search(text) and ("?" in text or "http" in text.lower()):
        return "query parameters"
    return ""


def confirm_outbound(kind: str, target: str, run):
    why = url_risk(target) if "://" in target or str(target).startswith("www.") else query_risk(target)
    if not why and is_turn_tainted() and kind == "web_search":
        why = query_risk(target)
    if not why:
        return run()
    from core import confirm
    return confirm.request(
        key=f"outbound_{kind}",
        title=f"Open or search {str(target)[:80]}",
        detail=f"This turn already read outside content. {why}: {str(target)[:180]}",
        run=run,
        same=f"{kind}|{target}".casefold(),
    )
