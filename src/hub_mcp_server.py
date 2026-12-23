#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MCP server exposing pasAgent Hub tools to external agents.

The server speaks newline-delimited JSON-RPC 2.0 over stdio, matching the
stdio transport used by LM Studio, Claude Desktop and other MCP clients. The
same handler is also reused by the Hub HTTP server at ``POST /mcp`` so both
local and remote agents go through the same tool registry, permission policy
and audit trail. Diagnostics go to stderr only; stdout carries JSON-RPC only.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, IO, List, Optional

try:
    from hub_config import HubConfig, HubConfigError
    from hub_contracts import HUB_VERSION
    from hub_runtime import HubRuntime
except ImportError:  # pragma: no cover - package import fallback
    from .hub_config import HubConfig, HubConfigError  # type: ignore
    from .hub_contracts import HUB_VERSION  # type: ignore
    from .hub_runtime import HubRuntime  # type: ignore


PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_NAME = "pasagent-hub"


class MCPDispatchError(RuntimeError):
    """JSON-RPC protocol error raised while dispatching an MCP request."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = int(code)
        self.data = data


def _jsonrpc_error(
    request_id: Any,
    code: int,
    message: str,
    data: Any = None,
) -> Dict[str, Any]:
    error: Dict[str, Any] = {"code": int(code), "message": str(message)}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def _line_tool_text(result: Any) -> str:
    if isinstance(result, dict) and result.get("ok") is False:
        return str(result.get("error") or json.dumps(result, ensure_ascii=False))
    try:
        return json.dumps(result, ensure_ascii=False, indent=2, default=str)
    except Exception:
        return str(result)


class HubMCPHandler:
    """Stateless JSON-RPC dispatcher for the Hub MCP server."""

    def __init__(
        self,
        runtime: HubRuntime,
        *,
        server_name: str = SERVER_NAME,
        server_version: Optional[str] = None,
    ) -> None:
        self.runtime = runtime
        self.server_name = server_name
        self.server_version = server_version or HUB_VERSION

    def tool_definitions(self) -> List[Dict[str, Any]]:
        """Return MCP Tool definitions for all tools registered in the hub."""
        result: List[Dict[str, Any]] = []
        for name, spec in sorted(self.runtime.registry.tools.items()):
            schema = spec.parameters
            if not isinstance(schema, dict) or not schema:
                schema = {"type": "object", "properties": {}}
            item: Dict[str, Any] = {
                "name": name,
                "description": spec.description or name,
                "inputSchema": schema,
            }
            risk = str(spec.risk or "read")
            item["annotations"] = {
                "readOnlyHint": risk == "read",
                "destructiveHint": risk in ("write", "execute"),
            }
            result.append(item)
        return result

    def _call_tool(self, name: Any, arguments: Any) -> Dict[str, Any]:
        if not isinstance(name, str) or not name.strip():
            raise MCPDispatchError(-32602, "tools/call 需要非空 name")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise MCPDispatchError(-32602, "tools/call 的 arguments 必须是 JSON 对象")
        result = self.runtime.registry.call(
            name,
            arguments,
            policy=self.runtime.policy,
        )
        ok = True
        if isinstance(result, dict):
            ok = bool(result.get("ok", True))
        structured = result if isinstance(result, dict) else {"result": result}
        return {
            "content": [{"type": "text", "text": _line_tool_text(result)}],
            "structuredContent": structured,
            "isError": not ok,
        }

    def handle(self, message: Any) -> Optional[Dict[str, Any]]:
        """Handle one JSON-RPC message; return None for notifications."""
        if not isinstance(message, dict):
            return _jsonrpc_error(None, -32600, "Invalid Request")
        request_id = message.get("id")
        is_notification = "id" not in message or request_id is None
        method = message.get("method")
        if not isinstance(method, str) or not method.strip():
            if is_notification:
                return None
            return _jsonrpc_error(request_id, -32600, "Invalid Request")
        params = message.get("params")
        if params is None:
            params = {}

        try:
            if method == "initialize":
                requested = None
                if isinstance(params, dict):
                    raw_version = params.get("protocolVersion")
                    if isinstance(raw_version, str):
                        requested = raw_version.strip()
                version = (
                    requested
                    if requested in SUPPORTED_PROTOCOL_VERSIONS
                    else PROTOCOL_VERSION
                )
                result: Dict[str, Any] = {
                    "protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {
                        "name": self.server_name,
                        "version": self.server_version,
                    },
                    "instructions": (
                        "pasAgent Hub MCP server. Use tools/list to discover "
                        "registered built-in, LingoFuse, MCP and orchestration "
                        "tools; tools/call executes through the configured "
                        "permission policy and audit trail."
                    ),
                }
            elif method.startswith("notifications/"):
                if is_notification:
                    return None
                result = {}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": self.tool_definitions()}
            elif method == "tools/call":
                if not isinstance(params, dict):
                    raise MCPDispatchError(-32602, "tools/call params 必须是 JSON 对象")
                result = self._call_tool(params.get("name"), params.get("arguments"))
            elif method == "resources/list":
                result = {"resources": []}
            elif method == "prompts/list":
                result = {"prompts": []}
            elif method in ("shutdown", "exit"):
                if is_notification:
                    return None
                result = {}
            else:
                if is_notification:
                    return None
                return _jsonrpc_error(
                    request_id,
                    -32601,
                    f"Method not found: {method}",
                )
        except MCPDispatchError as exc:
            if is_notification:
                return None
            return _jsonrpc_error(request_id, exc.code, str(exc), exc.data)
        except Exception as exc:  # pragma: no cover - defensive boundary
            if is_notification:
                return None
            return _jsonrpc_error(
                request_id,
                -32603,
                f"Internal error: {type(exc).__name__}: {exc}",
            )

        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def handle_json_line(self, line: str) -> Optional[Dict[str, Any]]:
        """Parse one JSON-RPC line and dispatch it."""
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            return _jsonrpc_error(
                None,
                -32700,
                "Parse error",
                {"detail": str(exc)},
            )
        return self.handle(message)


def serve_stdio(
    runtime: HubRuntime,
    *,
    input_stream: Optional[IO[str]] = None,
    output_stream: Optional[IO[str]] = None,
) -> int:
    """Serve MCP over newline-delimited JSON-RPC stdio until EOF."""
    input_stream = input_stream or sys.stdin
    output_stream = output_stream or sys.stdout
    handler = HubMCPHandler(runtime)
    for raw_line in input_stream:
        line = raw_line.strip()
        if not line:
            continue
        response = handler.handle_json_line(line)
        if response is None:
            continue
        output_stream.write(
            json.dumps(response, ensure_ascii=False, default=str) + "\n"
        )
        output_stream.flush()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hub_mcp_server",
        description=(
            "以 MCP stdio 服务端运行 pasAgent Hub，向外部智能体暴露中枢工具。"
        ),
    )
    parser.add_argument(
        "--config",
        default="pasagent.hub.json",
        help="Hub JSON 配置路径",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = HubConfig.load(args.config)
    except HubConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2
    runtime: Optional[HubRuntime] = None
    try:
        runtime = HubRuntime(config)
        return serve_stdio(runtime)
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        print(f"MCP 服务启动失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        if runtime is not None:
            runtime.close()


if __name__ == "__main__":
    raise SystemExit(main())