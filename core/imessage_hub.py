"""Connect Mochi to the owner's iMessage Hub over MCP, with RPC fallback.

Settings live in config/api_keys.json (never hardcoded secrets):

    imessage_hub_base_url     default http://127.0.0.1:8765
    imessage_hub_mcp_url      default {base}/mcp/
    imessage_hub_token        optional, stored like other secrets
    imessage_hub_token_file   optional path to a bearer-token file
    imessage_hub_stdio        optional command list or string for `imessage-hub mcp`

Tool names are discovered at runtime. If MCP is down, the same tool names are
tried on POST {base}/api/rpc, which the Hub already exposes.
"""
from __future__ import annotations

import json
import os
import shlex
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from core.mcp_client import HttpMcpClient, McpError, StdioMcpClient, join_mcp_url

_lock = threading.Lock()
_client = None
_tools: dict[str, dict] = {}
_mode = ""  # "mcp-http" | "mcp-stdio" | "rpc" | ""


def _cfg() -> dict:
    try:
        from memory.config_manager import load_api_keys
        return load_api_keys()
    except Exception:
        return {}


def base_url() -> str:
    raw = str(_cfg().get("imessage_hub_base_url") or os.environ.get("IMESSAGE_HUB_URL")
              or "http://127.0.0.1:8765").strip()
    return raw.rstrip("/")


def mcp_url() -> str:
    raw = str(_cfg().get("imessage_hub_mcp_url") or os.environ.get("IMESSAGE_HUB_MCP_URL") or "").strip()
    url = raw or join_mcp_url(base_url(), "/mcp/")
    if url.rstrip("/").endswith("/mcp"):
        return url.rstrip("/") + "/"
    return url


def _token() -> str:
    cfg = _cfg()
    stored = str(cfg.get("imessage_hub_token") or "").strip()
    if stored:
        try:
            from core.secretstore import reveal
            opened = reveal(stored, "imessage_hub_token")
            if opened:
                return opened
        except Exception:
            if not stored.startswith(("dpapi1:", "aead1:")):
                return stored
    env = str(os.environ.get("IMESSAGE_HUB_TOKEN") or "").strip()
    if env:
        return env
    path = str(cfg.get("imessage_hub_token_file") or os.environ.get("IMESSAGE_HUB_TOKEN_FILE") or "").strip()
    candidates = []
    if path:
        candidates.append(Path(path).expanduser())
    candidates.append(Path.home() / ".imessage-hub" / "token")
    for p in candidates:
        try:
            text = p.read_text(encoding="utf-8").strip()
            if text:
                return text
        except OSError:
            continue
    return ""


def owner_command_token() -> str:
    """Local token required by Hub send_now. Never log or return this to the model."""
    cfg = _cfg()
    path = str(cfg.get("imessage_hub_owner_token_file")
               or os.environ.get("IMESSAGE_HUB_OWNER_TOKEN_FILE")
               or "").strip()
    candidates = []
    if path:
        candidates.append(Path(path).expanduser())
    candidates.append(Path.home() / ".imessage-hub" / "owner_command_token")
    for p in candidates:
        try:
            text = p.read_text(encoding="utf-8").strip()
            if text:
                return text
        except OSError:
            continue
    return ""


def approval_secret() -> str:
    """Local approval secret for Hub /api/local/approve/{draft_id}. Never log or expose to the model."""
    cfg = _cfg()
    path = str(cfg.get("imessage_hub_approval_secret_file")
               or os.environ.get("IMESSAGE_HUB_APPROVAL_SECRET_FILE")
               or "").strip()
    candidates = []
    if path:
        candidates.append(Path(path).expanduser())
    candidates.append(Path.home() / ".imessage-hub" / "approval_secret")
    for p in candidates:
        try:
            text = p.read_text(encoding="utf-8").strip()
            if text:
                return text
        except OSError:
            continue
    return ""


def _stdio_command() -> list[str]:
    raw = _cfg().get("imessage_hub_stdio") or os.environ.get("IMESSAGE_HUB_STDIO") or ""
    if isinstance(raw, list):
        return [str(x) for x in raw if str(x).strip()]
    text = str(raw).strip()
    if text:
        return shlex.split(text)
    return []


def _headers() -> dict:
    token = _token()
    return {"Authorization": f"Bearer {token}"} if token else {}


def _rpc_http(action: str, params: dict, timeout: float) -> dict:
    token = _token()
    if not token:
        raise RuntimeError("iMessage Hub token is not configured")
    req = urllib.request.Request(
        f"{base_url()}/api/rpc",
        data=json.dumps({"action": action, "params": params}).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"iMessage Hub: {e.read().decode('utf-8', 'replace')[:300]}") from e
    if isinstance(data, dict):
        return data
    return {"result": data}


def reset() -> None:
    """Drop the cached client. Tests use this; a settings change can too."""
    global _client, _tools, _mode
    with _lock:
        if _client is not None:
            try:
                _client.close()
            except Exception:
                pass
        _client = None
        _tools = {}
        _mode = ""


def discovered_tools() -> list[dict]:
    connect()
    return list(_tools.values())


def tool_names() -> set[str]:
    connect()
    return set(_tools)


def mode() -> str:
    connect()
    return _mode


def connect(force: bool = False) -> str:
    """Open MCP if possible. Returns the mode that succeeded, or raises."""
    global _client, _tools, _mode
    with _lock:
        if _client is not None and _mode and not force:
            return _mode
        errors = []
        headers = _headers()
        http = HttpMcpClient(mcp_url(), headers=headers, timeout=3.0)
        try:
            http.connect()
            _client, _mode = http, "mcp-http"
            _tools = {t["name"]: t for t in http.tools}
            return _mode
        except Exception as e:
            errors.append(f"http: {e}")
            try:
                http.close()
            except Exception:
                pass
        cmd = _stdio_command()
        if cmd:
            stdio = StdioMcpClient(cmd, timeout=20.0)
            try:
                stdio.connect()
                _client, _mode = stdio, "mcp-stdio"
                _tools = {t["name"]: t for t in stdio.tools}
                return _mode
            except Exception as e:
                errors.append(f"stdio: {e}")
                try:
                    stdio.close()
                except Exception:
                    pass
        # RPC fallback: Hub is up even if MCP handshake failed.
        try:
            health = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                f"{base_url()}/api/health", timeout=2)
            if health.status == 200:
                _client, _mode, _tools = None, "rpc", {}
                return _mode
        except Exception as e:
            errors.append(f"rpc: {e}")
        raise RuntimeError("iMessage Hub is not reachable (" + "; ".join(errors)[:400] + ")")


def call(action: str, params: dict | None = None, timeout: float = 30.0) -> dict:
    """Call a Hub tool by name. MCP first, then the Hub's JSON RPC."""
    global _tools
    params = dict(params or {})
    try:
        connect()
    except Exception:
        # Last chance: RPC even if health check failed (token/network).
        return _rpc_http(action, params, timeout)

    if _mode.startswith("mcp") and _client is not None:
        names = set(_tools)
        if not names or action in names or action == "contacts_search":
            try:
                if action in names or not names:
                    result = _client.call_tool(action, params, timeout=timeout)
                    return result if isinstance(result, dict) else {"result": result}
            except McpError:
                if action in names:
                    # Tool exists; surface the MCP error rather than guessing RPC.
                    try:
                        return _rpc_http(action, params, timeout)
                    except Exception:
                        raise
            except Exception:
                pass
        # Unknown to this MCP snapshot: refresh once, then RPC.
        try:
            tools = _client.list_tools()
            with _lock:
                _tools = {t["name"]: t for t in tools}
            if action in _tools:
                result = _client.call_tool(action, params, timeout=timeout)
                return result if isinstance(result, dict) else {"result": result}
        except Exception:
            pass
    return _rpc_http(action, params, timeout)


def health() -> dict:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{base_url()}/api/health", timeout=2) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:
        return {"ok": False, "error": str(e)}
