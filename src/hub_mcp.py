#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generic stdio MCP client used by the pasAgent application hub.

Any language or runtime that exposes an MCP stdio server can be mounted by a
single JSON config entry.  No language-specific code belongs in this module.
"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

from agent_tools import ToolRegistry, ToolSpec


class MCPStdioError(RuntimeError):
    """Raised when an MCP stdio server fails, times out or returns an error."""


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
        result = self._request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "pasagent-hub", "version": "0.4.0"},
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


def add_stdio_mcp_tools(
    registry: ToolRegistry,
    server: Dict[str, Any],
    *,
    base_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Start one configured MCP stdio server and register all its tools.

    Config shape::

        {"id": "py-tools", "language": "python", "command": "python",
         "args": ["server.py"], "risk": "read", "timeout_s": 20}

    Failures are returned as structured diagnostics instead of crashing the
    whole hub, so other connectors remain usable.
    """
    server_id = _safe_tool_component(str(server.get("id") or server.get("name") or "server"))
    info: Dict[str, Any] = {
        "id": server_id,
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

    risk = str(server.get("risk") or "execute").lower()
    if risk not in ("read", "write", "execute"):
        risk = "execute"
    language = str(server.get("language") or "agnostic")
    connector = f"mcp:{server_id}"
    existing = set(registry.names())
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

        def make_handler(raw: str, mcp_client: StdioMCPClient):
            def handler(args: Dict[str, Any]) -> Dict[str, Any]:
                return _mcp_result_to_tool_result(mcp_client.call_tool(raw, args))
            return handler

        registry.register(ToolSpec(
            name=name,
            description=description,
            parameters=schema,
            handler=make_handler(raw_name, client),
            source="mcp",
            risk=risk,
            connector=connector,
            language=language,
        ))
        existing.add(name)
        info["registered"].append(name)

    info["ok"] = True
    info["connected"] = True
    info["client"] = client
    return info