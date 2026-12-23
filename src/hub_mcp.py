#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generic MCP clients used by the pasAgent application hub.

Supports any language or runtime that exposes an MCP stdio server, plus
Streamable HTTP MCP endpoints that answer with JSON or text/event-stream.
No language-specific code belongs in this module.
"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional

from agent_tools import ToolRegistry, ToolSpec


class MCPError(RuntimeError):
    """Base error for MCP client failures."""


class MCPStdioError(MCPError):
    """Raised when an MCP stdio server fails, times out or returns an error."""


class MCPHttpError(MCPError):
    """Raised when an MCP HTTP endpoint fails, times out or returns an error."""


class StdioMCPClient:
    """Minimal newline-delimited JSON-RPC client for MCP stdio servers."""

    def __init__(
        self,
        command: List[str],
        *,
        env: Optional[Dict[str, str]] = None,
        cwd: Optional[str] = None,
        timeout_s: float = 30.0,
    ) -> None:
        if not command:
            raise MCPStdioError("MCP stdio 命令不能为空")
        self.command = [str(c) for c in command]
        self.env = env or {}
        self.cwd = cwd
        self.timeout_s = max(1.0, float(timeout_s))
        self._proc: Optional[subprocess.Popen] = None
        self._queue: "queue.Queue[Optional[str]]" = queue.Queue()
        self._stderr: Deque[str] = deque(maxlen=30)
        self._next_id = 0
        self._initialized = False

    def _stderr_tail(self) -> str:
        text = " | ".join(list(self._stderr)[-5:])
        return text[:600]

    def start(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        child_env = os.environ.copy()
        for key, value in self.env.items():
            child_env[str(key)] = str(value)
        try:
            self._proc = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                cwd=self.cwd,
                env=child_env,
            )
        except OSError as exc:
            raise MCPStdioError(f"无法启动 MCP stdio 服务：{exc}") from exc
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def _read_stdout(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            self._queue.put(None)
            return
        try:
            for line in proc.stdout:
                self._queue.put(line)
        except Exception:
            pass
        finally:
            self._queue.put(None)

    def _read_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            for line in proc.stderr:
                text = line.strip()
                if text:
                    self._stderr.append(text)
        except Exception:
            pass

    def _send(self, payload: Dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise MCPStdioError("MCP stdio 服务尚未启动")
        try:
            self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self._proc.stdin.flush()
        except OSError as exc:
            raise MCPStdioError(f"写入 MCP stdio 服务失败：{exc}") from exc

    def _request(
        self,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        timeout_s: Optional[float] = None,
    ) -> Any:
        self.start()
        self._next_id += 1
        request_id = self._next_id
        self._send({
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": params or {},
        })
        deadline = time.monotonic() + (timeout_s or self.timeout_s)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MCPStdioError(
                    f"MCP 请求超时：{method}（{timeout_s or self.timeout_s}s）"
                )
            try:
                line = self._queue.get(timeout=remaining)
            except queue.Empty:
                raise MCPStdioError(f"MCP 请求超时：{method}")
            if line is None:
                code = self._proc.poll() if self._proc else None
                detail = self._stderr_tail()
                raise MCPStdioError(
                    f"MCP stdio 服务已退出（code={code}）"
                    + (f"：{detail}" if detail else "")
                )
            text = line.strip()
            if not text:
                continue
            try:
                message = json.loads(text)
            except json.JSONDecodeError:
                continue
            if not isinstance(message, dict):
                continue
            if message.get("id") != request_id:
                continue
            if "error" in message:
                error = message.get("error") or {}
                if isinstance(error, dict):
                    raise MCPStdioError(
                        f"MCP 错误 {error.get('code')}: {error.get('message')}"
                    )
                raise MCPStdioError(f"MCP 错误：{error}")
            return message.get("result")

    def _notify(self, method: str, params: Optional[Dict[str, Any]] = None) -> None:
        self.start()
        self._send({
            "jsonrpc": "2.0",
            "method": method,
            "params": params or {},
        })

    def initialize(self) -> Dict[str, Any]:
        if self._initialized:
            return {}
        result = self._request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "pasagent-hub", "version": "0.5.0"},
            },
        )
        self._notify("notifications/initialized", {})
        self._initialized = True
        return result if isinstance(result, dict) else {}

    def list_tools(self) -> List[Dict[str, Any]]:
        if not self._initialized:
            self.initialize()
        result = self._request("tools/list", {})
        tools = result.get("tools") if isinstance(result, dict) else []
        return [t for t in (tools or []) if isinstance(t, dict)]

    def call_tool(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if not self._initialized:
            self.initialize()
        result = self._request(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
        )
        return result if isinstance(result, dict) else {"content": result}

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        self._initialized = False
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except Exception:
            pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except Exception:
                    pass
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except Exception:
                pass


class HttpMCPClient:
    """MCP Streamable HTTP client.

    The endpoint receives one JSON-RPC request per POST. Responses may be
    plain JSON or a text/event-stream body containing data: JSON events. The
    Mcp-Session-Id response header is remembered and sent on later requests.
    """

    def __init__(
        self,
        url: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        timeout_s: float = 30.0,
    ) -> None:
        parsed = urllib.parse.urlparse(str(url or "").strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise MCPHttpError(f"无效的 MCP HTTP URL：{url}")
        self.url = str(url).strip()
        self.extra_headers = {str(k): str(v) for k, v in (headers or {}).items()}
        self.timeout_s = max(1.0, float(timeout_s))
        self._next_id = 0
        self._initialized = False
        self._session_id = ""

    def _headers(self) -> Dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        headers.update(self.extra_headers)
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    @staticmethod
    def _pick_response(message: Any, request_id: int) -> Optional[Dict[str, Any]]:
        if isinstance(message, list):
            for item in message:
                found = HttpMCPClient._pick_response(item, request_id)
                if found is not None:
                    return found
            return None
        if isinstance(message, dict) and message.get("id") == request_id:
            return message
        return None

    def _extract_response(self, body: str, content_type: str, request_id: int) -> Optional[Dict[str, Any]]:
        if "text/event-stream" in content_type.lower():
            for block in re.split(r"\r?\n\r?\n", body):
                data_lines = [
                    line[5:].strip()
                    for line in block.splitlines()
                    if line.startswith("data:")
                ]
                if not data_lines:
                    continue
                payload = "\n".join(data_lines)
                try:
                    parsed = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                found = self._pick_response(parsed, request_id)
                if found is not None:
                    return found
            return None
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError as exc:
            raise MCPHttpError(f"MCP HTTP 响应不是合法 JSON：{exc}") from exc
        return self._pick_response(parsed, request_id)

    def _post(
        self,
        payload: Dict[str, Any],
        *,
        request_id: Optional[int],
    ) -> Optional[Dict[str, Any]]:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            self.url,
            data=data,
            headers=self._headers(),
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                session_id = response.headers.get("Mcp-Session-Id") or response.headers.get("mcp-session-id")
                if session_id:
                    self._session_id = session_id
                body = response.read().decode("utf-8", "replace")
                content_type = response.headers.get("Content-Type", "")
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read().decode("utf-8", "replace")[:600]
            except Exception:
                detail = ""
            finally:
                exc.close()
            raise MCPHttpError(
                f"MCP HTTP 错误 {exc.code}: {exc.reason}"
                + (f"：{detail}" if detail else "")
            ) from exc
        except urllib.error.URLError as exc:
            raise MCPHttpError(f"MCP HTTP 连接失败：{exc.reason}") from exc
        except OSError as exc:
            raise MCPHttpError(f"MCP HTTP 请求失败：{exc}") from exc
        if request_id is None:
            return None
        if not body.strip():
            raise MCPHttpError("MCP HTTP 返回空响应")
        message = self._extract_response(body, content_type, request_id)
        if message is None:
            raise MCPHttpError("MCP HTTP 响应没有匹配当前请求 ID")
        if "error" in message:
            error = message.get("error") or {}
            if isinstance(error, dict):
                raise MCPHttpError(
                    f"MCP 错误 {error.get('code')}: {error.get('message')}"
                )
            raise MCPHttpError(f"MCP 错误：{error}")
        return message

    def _request(self, method: str, params: Optional[Dict[str, Any]] = None) -> Any:
        self._next_id += 1
        request_id = self._next_id
        message = self._post({
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": params or {},
        }, request_id=request_id)
        return message.get("result") if isinstance(message, dict) else None

    def _notify(self, method: str, params: Optional[Dict[str, Any]] = None) -> None:
        self._post({
            "jsonrpc": "2.0",
            "method": method,
            "params": params or {},
        }, request_id=None)

    def initialize(self) -> Dict[str, Any]:
        if self._initialized:
            return {}
        result = self._request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "pasagent-hub", "version": "0.5.0"},
            },
        )
        self._notify("notifications/initialized", {})
        self._initialized = True
        return result if isinstance(result, dict) else {}

    def list_tools(self) -> List[Dict[str, Any]]:
        if not self._initialized:
            self.initialize()
        result = self._request("tools/list", {})
        tools = result.get("tools") if isinstance(result, dict) else []
        return [t for t in (tools or []) if isinstance(t, dict)]

    def call_tool(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if not self._initialized:
            self.initialize()
        result = self._request(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
        )
        return result if isinstance(result, dict) else {"content": result}

    def close(self) -> None:
        self._initialized = False
        self._session_id = ""


def _safe_tool_component(text: str) -> str:
    value = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(text or "tool")).strip("_")
    return value or "tool"


def _mcp_result_to_tool_result(result: Dict[str, Any]) -> Dict[str, Any]:
    content = result.get("content")
    texts: List[str] = []
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                texts.append(str(item.get("text") or ""))
    text = "\n".join(t for t in texts if t)
    if result.get("isError"):
        return {
            "ok": False,
            "error": text or "MCP 工具返回 isError=true",
            "raw": result if not text else None,
        }
    if text:
        return {"ok": True, "result": text}
    return {"ok": True, "result": result}


def _register_mcp_tools(
    registry: ToolRegistry,
    *,
    server_id: str,
    language: str,
    risk: str,
    connector: str,
    tools: List[Dict[str, Any]],
    call_tool: Callable[[str, Dict[str, Any]], Dict[str, Any]],
) -> List[str]:
    existing = set(registry.names())
    registered: List[str] = []
    for tool in tools:
        raw_name = str(tool.get("name") or "").strip()
        if not raw_name:
            continue
        suffix = _safe_tool_component(raw_name)
        name = f"mcp__{server_id}__{suffix}"
        if len(name) > 64:
            name = name[:64]
        if name in existing:
            continue
        schema = tool.get("inputSchema")
        if not isinstance(schema, dict) or not schema:
            schema = {"type": "object", "properties": {}, "required": []}
        elif "type" not in schema:
            schema = {"type": "object", **schema}
        description = str(tool.get("description") or "").strip()
        description = f"[MCP/{language}:{server_id}] {description}".strip()

        def make_handler(raw: str):
            def handler(args: Dict[str, Any]) -> Dict[str, Any]:
                return _mcp_result_to_tool_result(call_tool(raw, args))
            return handler

        registry.register(ToolSpec(
            name=name,
            description=description,
            parameters=schema,
            handler=make_handler(raw_name),
            source="mcp",
            risk=risk,
            connector=connector,
            language=language,
        ))
        existing.add(name)
        registered.append(name)
    return registered


def _normalize_risk(value: Any) -> str:
    risk = str(value or "execute").lower()
    return risk if risk in ("read", "write", "execute") else "execute"


def add_stdio_mcp_tools(
    registry: ToolRegistry,
    server: Dict[str, Any],
    *,
    base_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Start one configured MCP stdio server and register all its tools."""
    server_id = _safe_tool_component(str(server.get("id") or server.get("name") or "server"))
    info: Dict[str, Any] = {
        "id": server_id,
        "transport": "mcp-stdio",
        "ok": False,
        "connected": False,
        "registered": [],
        "error": "",
        "client": None,
    }
    command_value = server.get("command")
    if isinstance(command_value, list):
        command = [str(c) for c in command_value]
    elif isinstance(command_value, str) and command_value.strip():
        command = [command_value.strip()]
    else:
        info["error"] = "MCP 配置缺少 command"
        return info
    extra_args = server.get("args")
    if isinstance(extra_args, list):
        command.extend(str(a) for a in extra_args)
    env = server.get("env") if isinstance(server.get("env"), dict) else {}
    env = {str(k): str(v) for k, v in env.items()}
    cwd = server.get("cwd")
    if cwd and base_dir is not None and not Path(cwd).is_absolute():
        cwd = str((base_dir / cwd).resolve())
    timeout_s = float(server.get("timeout_s") or 30)
    client = StdioMCPClient(command, env=env, cwd=cwd, timeout_s=timeout_s)
    try:
        client.initialize()
        tools = client.list_tools()
    except Exception as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
        client.close()
        return info
    risk = _normalize_risk(server.get("risk"))
    language = str(server.get("language") or "agnostic")
    info["registered"] = _register_mcp_tools(
        registry,
        server_id=server_id,
        language=language,
        risk=risk,
        connector=f"mcp:{server_id}",
        tools=tools,
        call_tool=client.call_tool,
    )
    info["ok"] = True
    info["connected"] = True
    info["client"] = client
    return info


def _header_value(value: Any) -> str:
    text = str(value or "")
    if text.startswith("env:"):
        return os.environ.get(text[4:].strip(), "")
    return text


def add_http_mcp_tools(
    registry: ToolRegistry,
    server: Dict[str, Any],
) -> Dict[str, Any]:
    """Connect one MCP Streamable HTTP endpoint and register all its tools.

    Config shape::

        {"id": "rust-http", "language": "rust", "transport": "http",
         "url": "http://127.0.0.1:9000/mcp", "headers": {"Authorization": "env:MY_TOKEN"},
         "risk": "read", "timeout_s": 20}
    """
    server_id = _safe_tool_component(str(server.get("id") or server.get("name") or "server"))
    info: Dict[str, Any] = {
        "id": server_id,
        "transport": "mcp-http",
        "ok": False,
        "connected": False,
        "registered": [],
        "error": "",
        "client": None,
    }
    url = str(server.get("url") or "").strip()
    if not url:
        info["error"] = "MCP HTTP 配置缺少 url"
        return info
    raw_headers = server.get("headers") if isinstance(server.get("headers"), dict) else {}
    headers = {str(k): _header_value(v) for k, v in raw_headers.items()}
    timeout_s = float(server.get("timeout_s") or 30)
    try:
        client = HttpMCPClient(url, headers=headers, timeout_s=timeout_s)
        client.initialize()
        tools = client.list_tools()
    except Exception as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
        return info
    risk = _normalize_risk(server.get("risk"))
    language = str(server.get("language") or "agnostic")
    info["registered"] = _register_mcp_tools(
        registry,
        server_id=server_id,
        language=language,
        risk=risk,
        connector=f"mcp:{server_id}",
        tools=tools,
        call_tool=client.call_tool,
    )
    info["ok"] = True
    info["connected"] = True
    info["client"] = client
    return info