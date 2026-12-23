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
    from hub_orchestrator import OrchestrationError
    from hub_runtime import HubRuntime
    from hub_sessions import ChatSessionError
except ImportError:  # pragma: no cover - package import fallback
    from .hub_config import HubConfig, HubConfigError  # type: ignore
    from .hub_contracts import HUB_VERSION  # type: ignore
    from .hub_orchestrator import OrchestrationError  # type: ignore
    from .hub_runtime import HubRuntime  # type: ignore
    from .hub_sessions import ChatSessionError  # type: ignore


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

    def resource_definitions(self) -> List[Dict[str, Any]]:
        """Return fixed Hub resources exposed through MCP resources/list."""
        return [
            {
                "uri": "hub://manifest",
                "name": "Hub capability manifest",
                "description": "当前中枢能力清单、连接器、权限与版本信息",
                "mimeType": "application/json",
            },
            {
                "uri": "hub://health",
                "name": "Hub health",
                "description": "连接器健康、任务、会话与安全状态",
                "mimeType": "application/json",
            },
            {
                "uri": "hub://tools",
                "name": "Hub tools",
                "description": "当前注册的内置、LingoFuse、MCP 与编排工具定义",
                "mimeType": "application/json",
            },
            {
                "uri": "hub://workflows",
                "name": "Hub workflows",
                "description": "已配置的工作流 DAG 摘要",
                "mimeType": "application/json",
            },
            {
                "uri": "hub://subagents",
                "name": "Hub subagents",
                "description": "默认智能体与命名子智能体清单",
                "mimeType": "application/json",
            },
            {
                "uri": "hub://sessions",
                "name": "Hub chat sessions",
                "description": "持久化多轮会话列表",
                "mimeType": "application/json",
            },
            {
                "uri": "hub://tasks",
                "name": "Hub tasks",
                "description": "最近的任务记录列表",
                "mimeType": "application/json",
            },
        ]

    def resource_template_definitions(self) -> List[Dict[str, Any]]:
        """Return parameterized resource templates accepted by resources/read."""
        return [
            {
                "uriTemplate": "hub://sessions/{session_id}",
                "name": "Hub chat session detail",
                "description": "按会话 ID 读取完整历史与元数据",
                "mimeType": "application/json",
            },
            {
                "uriTemplate": "hub://tasks/{task_id}",
                "name": "Hub task detail",
                "description": "按任务 ID 读取任务状态与结果",
                "mimeType": "application/json",
            },
            {
                "uriTemplate": "hub://tasks/{task_id}/events",
                "name": "Hub task events",
                "description": "读取任务事件总线中的当前事件快照",
                "mimeType": "application/json",
            },
            {
                "uriTemplate": "hub://traces/{task_id}",
                "name": "Hub task trace",
                "description": "读取任务的结构化追踪记录",
                "mimeType": "application/json",
            },
        ]

    def prompt_definitions(self) -> List[Dict[str, Any]]:
        """Return reusable MCP prompt templates for external agents."""
        return [
            {
                "name": "hub_subagent_task",
                "description": "生成调用 Hub 子智能体完成任务的提示词",
                "arguments": [
                    {
                        "name": "prompt",
                        "description": "要交给子智能体的任务描述",
                        "required": True,
                    },
                    {
                        "name": "agent",
                        "description": "子智能体名称，默认 default",
                        "required": False,
                    },
                ],
            },
            {
                "name": "hub_workflow_run",
                "description": "生成调用 Hub 工作流的提示词",
                "arguments": [
                    {
                        "name": "workflow",
                        "description": "工作流名称",
                        "required": True,
                    },
                    {
                        "name": "input",
                        "description": "工作流输入文本（可选）",
                        "required": False,
                    },
                ],
            },
            {
                "name": "hub_tool_use",
                "description": "生成通过 MCP tools/call 调用中枢工具的提示词",
                "arguments": [
                    {
                        "name": "tool",
                        "description": "要调用的工具名称",
                        "required": True,
                    },
                    {
                        "name": "arguments_json",
                        "description": "工具参数 JSON（可选）",
                        "required": False,
                    },
                ],
            },
        ]

    def _resource_value(self, uri: Any) -> Any:
        if not isinstance(uri, str) or not uri.startswith("hub://"):
            raise MCPDispatchError(-32602, "resources/read 需要 hub:// URI")
        rest = uri[len("hub://"):].strip("/")
        parts = [part for part in rest.split("/") if part]
        orchestrator = self.runtime.orchestrator
        if parts == ["manifest"]:
            return self.runtime.manifest()
        if parts == ["health"]:
            return self.runtime.health()
        if parts == ["tools"]:
            return {"tools": self.runtime.list_tools()}
        if parts == ["workflows"]:
            return {
                "workflows": (
                    orchestrator.workflows if orchestrator is not None else {}
                )
            }
        if parts == ["subagents"]:
            return {
                "subagents": (
                    orchestrator.list_subagents()
                    if orchestrator is not None
                    else {"default": {"name": "default", "description": "Hub 默认智能体"}}
                )
            }
        if parts == ["sessions"]:
            sessions = self.runtime.chat_sessions
            return {
                "sessions": sessions.list(limit=100) if sessions is not None else []
            }
        if parts == ["tasks"]:
            return {
                "tasks": (
                    orchestrator.list_tasks(limit=50)
                    if orchestrator is not None
                    else []
                )
            }
        if len(parts) == 2 and parts[0] == "sessions":
            sessions = self.runtime.chat_sessions
            if sessions is None:
                raise MCPDispatchError(-32002, f"资源不存在：{uri}")
            try:
                return sessions.get(parts[1])
            except ChatSessionError as exc:
                raise MCPDispatchError(-32002, str(exc)) from exc
        if len(parts) == 2 and parts[0] == "tasks":
            if orchestrator is None:
                raise MCPDispatchError(-32002, f"资源不存在：{uri}")
            try:
                return orchestrator.get_task(parts[1])
            except OrchestrationError as exc:
                raise MCPDispatchError(-32002, str(exc)) from exc
        if len(parts) == 3 and parts[0] == "tasks" and parts[2] == "events":
            if orchestrator is None:
                raise MCPDispatchError(-32002, f"资源不存在：{uri}")
            try:
                orchestrator.get_task(parts[1])
            except OrchestrationError as exc:
                raise MCPDispatchError(-32002, str(exc)) from exc
            events, closed = orchestrator.events.snapshot(parts[1], after=0)
            return {
                "task_id": parts[1],
                "closed": closed,
                "events": events,
            }
        if len(parts) == 2 and parts[0] == "traces":
            if orchestrator is None:
                raise MCPDispatchError(-32002, f"资源不存在：{uri}")
            try:
                orchestrator.get_task(parts[1])
            except OrchestrationError as exc:
                raise MCPDispatchError(-32002, str(exc)) from exc
            try:
                from hub_eval import read_trace
            except ImportError:  # pragma: no cover
                from .hub_eval import read_trace  # type: ignore
            return {
                "task_id": parts[1],
                "records": read_trace(self.runtime.config, parts[1], limit=0),
            }
        raise MCPDispatchError(-32002, f"资源不存在：{uri}")

    def _read_resource(self, uri: Any) -> Dict[str, Any]:
        value = self._resource_value(uri)
        return {
            "contents": [
                {
                    "uri": str(uri),
                    "mimeType": "application/json",
                    "text": json.dumps(
                        value,
                        ensure_ascii=False,
                        indent=2,
                        default=str,
                    ),
                }
            ]
        }

    def _get_prompt(self, name: Any, arguments: Any) -> Dict[str, Any]:
        if not isinstance(name, str) or not name.strip():
            raise MCPDispatchError(-32602, "prompts/get 需要非空 name")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise MCPDispatchError(-32602, "prompts/get 的 arguments 必须是 JSON 对象")
        prompt_name = name.strip()
        orchestrator = self.runtime.orchestrator

        def required_arg(key: str) -> str:
            value = str(arguments.get(key) or "").strip()
            if not value:
                raise MCPDispatchError(-32602, f"缺少必需参数：{key}")
            return value

        if prompt_name == "hub_subagent_task":
            prompt_text = required_arg("prompt")
            agent = str(arguments.get("agent") or "default").strip() or "default"
            if orchestrator is not None and agent not in orchestrator.list_subagents():
                raise MCPDispatchError(-32602, f"未知子智能体：{agent}")
            text = (
                f"请使用 pasAgent Hub 的子智能体 `{agent}` 完成任务：\n\n"
                f"{prompt_text}\n\n"
                "可调用 MCP 工具 spawn_subagent（参数 prompt 与 agent）提交任务，"
                "并用 get_orchestration_task 查询结果。"
            )
        elif prompt_name == "hub_workflow_run":
            workflow = required_arg("workflow")
            if orchestrator is None:
                raise MCPDispatchError(-32602, "工作流未启用")
            if workflow not in orchestrator.workflows:
                raise MCPDispatchError(-32602, f"未知工作流：{workflow}")
            workflow_input = str(arguments.get("input") or "").strip()
            text = (
                f"请运行 pasAgent Hub 工作流 `{workflow}`。\n\n"
                f"输入：{workflow_input or '（无额外输入）'}\n\n"
                "可调用 MCP 工具 run_workflow（参数 name 与 input）执行，"
                "并用 get_orchestration_task 查询结果。"
            )
        elif prompt_name == "hub_tool_use":
            tool = required_arg("tool")
            if tool not in self.runtime.registry.tools:
                raise MCPDispatchError(-32602, f"未知工具：{tool}")
            arguments_json = str(arguments.get("arguments_json") or "{}").strip() or "{}"
            text = (
                f"请通过 MCP `tools/call` 调用 pasAgent Hub 工具 `{tool}`。\n\n"
                f"参数 JSON：{arguments_json}\n\n"
                "调用后根据 structuredContent 判断 ok 字段并向用户解释结果。"
            )
        else:
            raise MCPDispatchError(
                -32602,
                f"未知 prompt：{prompt_name}",
                {"available": [item["name"] for item in self.prompt_definitions()]},
            )
        return {
            "description": f"pasAgent Hub prompt: {prompt_name}",
            "messages": [
                {
                    "role": "user",
                    "content": {"type": "text", "text": text},
                }
            ],
        }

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
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                        "prompts": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": self.server_name,
                        "version": self.server_version,
                    },
                    "instructions": (
                        "pasAgent Hub MCP server. Use tools/list to discover "
                        "registered built-in, LingoFuse, MCP and orchestration "
                        "tools; resources/list and prompts/list expose Hub state "
                        "and reusable prompt templates; tools/call and resource "
                        "reads go through the configured permission boundary "
                        "and audit trail."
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
                result = {"resources": self.resource_definitions()}
            elif method == "resources/templates/list":
                result = {"resourceTemplates": self.resource_template_definitions()}
            elif method == "resources/read":
                if not isinstance(params, dict):
                    raise MCPDispatchError(-32602, "resources/read params 必须是 JSON 对象")
                result = self._read_resource(params.get("uri"))
            elif method == "prompts/list":
                result = {"prompts": self.prompt_definitions()}
            elif method == "prompts/get":
                if not isinstance(params, dict):
                    raise MCPDispatchError(-32602, "prompts/get params 必须是 JSON 对象")
                result = self._get_prompt(params.get("name"), params.get("arguments"))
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