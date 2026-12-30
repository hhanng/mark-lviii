"""Minimal MCP client: Streamable HTTP and stdio, JSON-RPC 2.0.

Mochi uses this to talk to local MCP servers (iMessage Hub first). The client
discovers tools at runtime, so a server that adds or renames a tool does not
need a matching code change here.

No secrets live in this file. Callers pass the URL, headers and command.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Optional
from urllib.parse import urljoin, urlparse, urlunparse

PROTOCOL = "2025-03-26"
_CLIENT = {"name": "mochi", "version": "1.0"}


class McpError(RuntimeError):
    """The server answered, and the answer was a failure."""


def _jsonrpc(method: str, params: dict | None, req_id: int) -> dict:
    msg = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


def _notify(method: str, params: dict | None = None) -> dict:
    msg = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        msg["params"] = params
    return msg


def parse_http_body(content_type: str, body: bytes) -> list[dict]:
    """JSON-RPC messages from a Streamable HTTP response (JSON or SSE)."""
    text = body.decode("utf-8", "replace").strip()
    if not text:
        return []
    ctype = (content_type or "").lower()
    if "text/event-stream" in ctype or text.startswith("event:") or text.startswith("data:"):
        out = []
        data_lines: list[str] = []
        for line in text.splitlines():
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
            elif not line.strip() and data_lines:
                chunk = "\n".join(data_lines).strip()
                data_lines = []
                if chunk and chunk != "[DONE]":
                    try:
                        parsed = json.loads(chunk)
                    except ValueError:
                        continue
                    if isinstance(parsed, dict):
                        out.append(parsed)
                    elif isinstance(parsed, list):
                        out.extend(x for x in parsed if isinstance(x, dict))
        if data_lines:
            chunk = "\n".join(data_lines).strip()
            if chunk and chunk != "[DONE]":
                try:
                    parsed = json.loads(chunk)
                    if isinstance(parsed, dict):
                        out.append(parsed)
                except ValueError:
                    pass
        return out
    try:
        parsed = json.loads(text)
    except ValueError as e:
        raise McpError(f"MCP response was not JSON: {text[:200]}") from e
    if isinstance(parsed, list):
        return [x for x in parsed if isinstance(x, dict)]
    if isinstance(parsed, dict):
        return [parsed]
    raise McpError("MCP response was not a JSON-RPC object")


def result_of(messages: list[dict], req_id: int) -> Any:
    for msg in messages:
        if msg.get("id") != req_id:
            continue
        if "error" in msg:
            err = msg["error"] or {}
            raise McpError(str(err.get("message") or err))
        return msg.get("result")
    raise McpError("MCP response had no matching result")


def tool_text(result: Any) -> str:
    """Flatten an MCP tools/call result into text the rest of Mochi can read."""
    if result is None:
        return ""
    if isinstance(result, str):
        return result
    if not isinstance(result, dict):
        return json.dumps(result, ensure_ascii=False, default=str)
    if result.get("isError"):
        content = result.get("content") or []
        bits = [c.get("text", "") for c in content if isinstance(c, dict)]
        raise McpError(" ".join(b for b in bits if b) or "MCP tool failed")
    content = result.get("content")
    if isinstance(content, list):
        texts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") in (None, "text"):
                texts.append(str(item.get("text") or ""))
            elif isinstance(item, str):
                texts.append(item)
        joined = "\n".join(t for t in texts if t)
        if joined:
            return joined
    if "structuredContent" in result:
        return json.dumps(result["structuredContent"], ensure_ascii=False, default=str)
    return json.dumps(result, ensure_ascii=False, default=str)


def tool_payload(result: Any) -> Any:
    """Prefer JSON decoded from the tool text; otherwise the raw result."""
    text = tool_text(result)
    if not text:
        return result
    try:
        return json.loads(text)
    except ValueError:
        return {"text": text}


class HttpMcpClient:
    """Streamable HTTP MCP. Works with JSON responses and SSE."""

    def __init__(self, url: str, headers: dict | None = None, timeout: float = 30.0,
                 opener: Callable | None = None):
        self.url = (url or "").strip()
        self.headers = dict(headers or {})
        self.timeout = timeout
        self._opener = opener  # test hook: (url, headers, body, timeout) -> (status, headers, body)
        self._session = ""
        self._next_id = 1
        self._lock = threading.Lock()
        self._ready = False
        self.tools: list[dict] = []
        self.server_info: dict = {}

    def _id(self) -> int:
        with self._lock:
            n = self._next_id
            self._next_id += 1
            return n

    def _post(self, payload: dict, timeout: float | None = None) -> tuple[int, dict, bytes]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self.headers,
        }
        if self._session:
            headers["Mcp-Session-Id"] = self._session
        body = json.dumps(payload).encode("utf-8")
        wait = self.timeout if timeout is None else timeout
        if self._opener:
            return self._opener(self.url, headers, body, wait)
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _McpRedirectHandler(),
        )
        current = self.url
        last_status, last_headers, last_body = 0, {}, b""
        for _ in range(5):
            req = urllib.request.Request(current, data=body, headers=headers, method="POST")
            try:
                with opener.open(req, timeout=wait) as resp:
                    raw_headers = {k.lower(): v for k, v in resp.headers.items()}
                    status, raw, resp_body = resp.status, raw_headers, resp.read()
            except urllib.error.HTTPError as e:
                raw_headers = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
                status, raw, resp_body = e.code, raw_headers, e.read()
            last_status, last_headers, last_body = status, raw, resp_body
            if status not in (301, 302, 303, 307, 308):
                if current != self.url:
                    self.url = current
                return status, raw, resp_body
            location = raw.get("location") or ""
            nxt = _resolve_redirect(current, location)
            if not nxt or nxt == current:
                return status, raw, resp_body
            current = nxt
        return last_status, last_headers, last_body

    def _rpc(self, method: str, params: dict | None = None, timeout: float | None = None) -> Any:
        req_id = self._id()
        status, headers, body = self._post(_jsonrpc(method, params, req_id), timeout=timeout)
        session = headers.get("mcp-session-id") or headers.get("mcp-session-id".title())
        if session:
            self._session = session
        if status >= 400:
            raise McpError(f"MCP HTTP {status}: {body.decode('utf-8', 'replace')[:300]}")
        if method.startswith("notifications/"):
            return None
        return result_of(parse_http_body(headers.get("content-type", ""), body), req_id)

    def connect(self) -> dict:
        result = self._rpc("initialize", {
            "protocolVersion": PROTOCOL,
            "capabilities": {},
            "clientInfo": _CLIENT,
        }) or {}
        self.server_info = result if isinstance(result, dict) else {}
        try:
            self._post(_notify("notifications/initialized"))
        except Exception:
            pass
        self._ready = True
        self.tools = self.list_tools()
        return self.server_info

    def list_tools(self) -> list[dict]:
        result = self._rpc("tools/list", {}) or {}
        tools = result.get("tools") if isinstance(result, dict) else result
        self.tools = [t for t in (tools or []) if isinstance(t, dict) and t.get("name")]
        return list(self.tools)

    def call_tool(self, name: str, arguments: dict | None = None, timeout: float | None = None) -> Any:
        if not self._ready:
            self.connect()
        result = self._rpc("tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout)
        return tool_payload(result)

    def close(self) -> None:
        self._ready = False
        self._session = ""


class StdioMcpClient:
    """MCP over a child process stdin/stdout, newline-delimited JSON-RPC."""

    def __init__(self, command: list[str], env: dict | None = None, timeout: float = 30.0,
                 cwd: str | None = None):
        if not command:
            raise ValueError("stdio MCP needs a command")
        self.command = list(command)
        self.env = env
        self.timeout = timeout
        self.cwd = cwd
        self._proc: subprocess.Popen | None = None
        self._next_id = 1
        self._lock = threading.Lock()
        self.tools: list[dict] = []
        self.server_info: dict = {}

    def _ensure(self) -> subprocess.Popen:
        if self._proc and self._proc.poll() is None:
            return self._proc
        merged = os.environ.copy()
        if self.env:
            merged.update(self.env)
        self._proc = subprocess.Popen(
            self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, cwd=self.cwd, env=merged, text=True, bufsize=1)
        return self._proc

    def _rpc(self, method: str, params: dict | None = None, timeout: float | None = None) -> Any:
        proc = self._ensure()
        assert proc.stdin and proc.stdout
        with self._lock:
            req_id = self._next_id
            self._next_id += 1
            proc.stdin.write(json.dumps(_jsonrpc(method, params, req_id)) + "\n")
            proc.stdin.flush()
            deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
            while time.monotonic() < deadline:
                line = proc.stdout.readline()
                if not line:
                    err = ""
                    if proc.stderr:
                        err = proc.stderr.read()[-300:]
                    raise McpError(f"MCP stdio closed: {err or 'no output'}")
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict) or msg.get("id") != req_id:
                    continue
                if "error" in msg:
                    err = msg["error"] or {}
                    raise McpError(str(err.get("message") or err))
                return msg.get("result")
            raise McpError(f"MCP stdio timed out on {method}")

    def connect(self) -> dict:
        result = self._rpc("initialize", {
            "protocolVersion": PROTOCOL,
            "capabilities": {},
            "clientInfo": _CLIENT,
        }) or {}
        self.server_info = result if isinstance(result, dict) else {}
        proc = self._ensure()
        if proc.stdin:
            proc.stdin.write(json.dumps(_notify("notifications/initialized")) + "\n")
            proc.stdin.flush()
        self.tools = self.list_tools()
        return self.server_info

    def list_tools(self) -> list[dict]:
        result = self._rpc("tools/list", {}) or {}
        tools = result.get("tools") if isinstance(result, dict) else result
        self.tools = [t for t in (tools or []) if isinstance(t, dict) and t.get("name")]
        return list(self.tools)

    def call_tool(self, name: str, arguments: dict | None = None, timeout: float | None = None) -> Any:
        if self._proc is None:
            self.connect()
        return tool_payload(self._rpc("tools/call", {"name": name, "arguments": arguments or {}},
                                      timeout=timeout))

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if not proc:
            return
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


class _McpRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Keep POST, body, Content-Type and Authorization across 307/308."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if code not in (301, 302, 303, 307, 308):
            return None
        copied = {k: v for k, v in req.header_items()}
        return urllib.request.Request(
            newurl, data=req.data, headers=copied, method=req.get_method(),
        )


def _resolve_redirect(current: str, location: str) -> str:
    location = (location or "").strip()
    if not location:
        return ""
    return urljoin(current, location)


def join_mcp_url(base: str, path: str = "/mcp/") -> str:
    """Join a Hub base URL to the MCP path and keep a trailing slash on /mcp/."""
    base = (base or "").rstrip("/") + "/"
    raw_path = path or "/mcp/"
    joined = urljoin(base, raw_path.lstrip("/"))
    parsed = urlparse(joined)
    clean = parsed.path or "/"
    if clean.rstrip("/") == "/mcp" or raw_path.endswith("/"):
        if not clean.endswith("/"):
            clean += "/"
    return urlunparse(parsed._replace(path=clean))
