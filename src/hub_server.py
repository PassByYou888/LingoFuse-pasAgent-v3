#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Local HTTP API + Web console server for the pasAgent application hub.

Uses only the Python standard library.  Each authenticated token belongs to a
role (viewer / operator / admin) and a tenant; each tenant maps to an isolated
HubRuntime built from its own Hub config file.
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from hub_auth import AuthError, AuthPrincipal, HubAuthManager
    from hub_checkpoint import CheckpointError
    from hub_config import HubConfig, HubConfigError
    from hub_eval import (
        EvalError,
        build_compat_matrix,
        build_metrics,
        read_trace,
        replay_task,
    )
    from hub_orchestrator import OrchestrationError, WorkflowError
    from hub_mcp_server import HubMCPHandler
    from hub_runtime import HubRuntime
    from hub_sessions import ChatSessionError
    from hub_triggers import TriggerError
except ImportError:  # pragma: no cover - package import fallback
    from .hub_auth import AuthError, AuthPrincipal, HubAuthManager  # type: ignore
    from .hub_checkpoint import CheckpointError  # type: ignore
    from .hub_config import HubConfig, HubConfigError  # type: ignore
    from .hub_eval import (  # type: ignore
        EvalError,
        build_compat_matrix,
        build_metrics,
        read_trace,
        replay_task,
    )
    from .hub_orchestrator import OrchestrationError, WorkflowError  # type: ignore
    from .hub_mcp_server import HubMCPHandler  # type: ignore
    from .hub_runtime import HubRuntime  # type: ignore
    from .hub_sessions import ChatSessionError  # type: ignore
    from .hub_triggers import TriggerError  # type: ignore


MAX_BODY_BYTES = 2 * 1024 * 1024
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
STREAM_TERMINAL_STATUSES = ("succeeded", "failed", "cancelled")


class HubServerError(RuntimeError):
    """Raised for server startup or request handling errors."""


class HubServerApp:
    """Tenant runtime registry + JSON API dispatcher."""

    def __init__(
        self,
        config_path: str | Path,
        *,
        no_auth: bool = False,
        host: Optional[str] = None,
        port: Optional[int] = None,
    ) -> None:
        self.config_path = Path(config_path).expanduser().resolve()
        base_config = HubConfig.load(self.config_path)
        self.base_config = base_config
        self.host = (host or base_config.deployment_host or "127.0.0.1").strip()
        self.port = int(port if port is not None else base_config.deployment_port)
        self.no_auth = bool(no_auth)
        self.auth_enabled = bool(base_config.deployment_auth_enabled and not self.no_auth)
        loopback = self.host.lower() in LOOPBACK_HOSTS
        if self.no_auth and not loopback:
            raise HubServerError("--no-auth 仅允许绑定回环地址（127.0.0.1/localhost/::1）")
        if not loopback and (self.no_auth or not base_config.deployment_auth_enabled):
            raise HubServerError("非回环地址部署必须启用 deployment.auth")
        enabled_tokens = [
            token for token in base_config.deployment_tokens if token.get("enabled", True)
        ]
        if self.auth_enabled and not enabled_tokens:
            raise HubServerError(
                "鉴权已启用但没有启用中的 token；请配置 deployment.auth.tokens，"
                "或在本地回环地址使用 --no-auth"
            )
        self.auth = HubAuthManager(
            base_config.deployment_tokens,
            resolver=base_config.build_secret_resolver(),
            enabled=self.auth_enabled,
            default_tenant="default",
        )
        self.tenants: Dict[str, Path] = dict(base_config.deployment_tenants)
        self.runtimes: Dict[str, HubRuntime] = {}
        self.assets_dir = Path(__file__).resolve().parent / "console_assets"
        try:
            for tenant, tenant_path in self.tenants.items():
                resolved = Path(tenant_path).expanduser().resolve()
                cfg = base_config if resolved == self.config_path else HubConfig.load(resolved)
                self.runtimes[tenant] = HubRuntime(cfg)
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        for runtime in list(self.runtimes.values()):
            try:
                runtime.close()
            except Exception:
                pass
        self.runtimes.clear()

    def deployment_summary(self) -> Dict[str, Any]:
        bound_port = self.port
        return {
            "host": self.host,
            "port": bound_port,
            "auth_enabled": self.auth_enabled,
            "anonymous": self.no_auth,
            "tenants": sorted(self.runtimes.keys()),
            "default_tenant": "default",
            "roles": ["admin", "operator", "viewer"],
        }

    def _runtime_for(self, principal: AuthPrincipal) -> HubRuntime:
        runtime = self.runtimes.get(principal.tenant)
        if runtime is None:
            raise AuthError(f"租户不存在：{principal.tenant}", status=403)
        return runtime

    @staticmethod
    def _json_body(body: Any) -> Dict[str, Any]:
        if body is None:
            return {}
        if not isinstance(body, dict):
            raise HubServerError("请求体必须是 JSON 对象")
        return body

    def dispatch_api(
        self,
        method: str,
        raw_path: str,
        body: Any = None,
        token: Optional[str] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        try:
            principal = self.auth.authenticate(token)
        except AuthError as exc:
            return exc.status, {"ok": False, "error": str(exc)}
        try:
            return self._route(method.upper(), raw_path, body, principal)
        except AuthError as exc:
            return exc.status, {"ok": False, "error": str(exc)}
        except (
            HubServerError,
            OrchestrationError,
            WorkflowError,
            TriggerError,
            CheckpointError,
            EvalError,
            ChatSessionError,
        ) as exc:
            message = str(exc)
            status = 404 if ("不存在" in message or "未知工作流" in message) else 400
            return status, {"ok": False, "error": message}
        except Exception as exc:  # pragma: no cover - defensive boundary
            return 500, {"ok": False, "error": f"服务内部错误：{type(exc).__name__}: {exc}"}

    def dispatch_mcp(
        self,
        body: Any,
        token: Optional[str] = None,
    ) -> Tuple[int, Optional[Dict[str, Any]]]:
        """Dispatch one MCP JSON-RPC message over the HTTP transport."""
        request_id = body.get("id") if isinstance(body, dict) else None

        def mcp_error(code: int, message: str) -> Tuple[int, Optional[Dict[str, Any]]]:
            return 200, {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": code, "message": message},
            }

        try:
            principal = self.auth.authenticate(token)
        except AuthError as exc:
            status_code = 401 if exc.status == 401 else exc.status
            return status_code, {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32001, "message": str(exc)},
            }
        runtime = self.runtimes.get(principal.tenant)
        if runtime is None:
            return 403, {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32001, "message": f"租户不存在：{principal.tenant}"},
            }
        method = body.get("method") if isinstance(body, dict) else None
        is_notification = (
            isinstance(body, dict)
            and ("id" not in body or body.get("id") is None)
        )
        if isinstance(method, str) and method.startswith("notifications/"):
            return 202, None
        required_role = "operator" if method == "tools/call" else "viewer"
        try:
            self.auth.require(principal, required_role)
        except AuthError as exc:
            if is_notification:
                return 202, None
            return 403, {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32001, "message": str(exc)},
            }
        handler = HubMCPHandler(runtime)
        response = handler.handle(body)
        if response is None:
            return 202, None
        return 200, response

    def _route(
        self,
        method: str,
        raw_path: str,
        body: Any,
        principal: AuthPrincipal,
    ) -> Tuple[int, Dict[str, Any]]:
        parsed = urllib.parse.urlsplit(raw_path)
        path = parsed.path.rstrip("/") or "/"
        query = urllib.parse.parse_qs(parsed.query)
        segments = [
            urllib.parse.unquote(part)
            for part in path.strip("/").split("/")
            if part
        ]
        if not segments or segments[0] != "api":
            return 404, {"ok": False, "error": "接口不存在"}
        parts = segments[1:]
        if method == "GET" and parts == ["whoami"]:
            return 200, {
                "ok": True,
                **principal.to_public_dict(),
                "auth_enabled": self.auth_enabled,
                "tenants": sorted(self.runtimes.keys()),
            }
        runtime = self._runtime_for(principal)
        orchestrator = runtime.orchestrator
        triggers = runtime.triggers
        sessions = runtime.chat_sessions

        if method == "GET" and parts == ["health"]:
            return 200, runtime.health()
        if method == "GET" and parts == ["manifest"]:
            return 200, runtime.manifest()
        if method == "GET" and parts == ["tools"]:
            return 200, {"tools": runtime.list_tools()}
        if method == "GET" and parts == ["workflows"]:
            if orchestrator is None:
                return 200, {"workflows": {}}
            workflows: Dict[str, Any] = {}
            for name, definition in orchestrator.workflows.items():
                workflows[name] = {
                    "name": name,
                    "description": str(definition.get("description") or ""),
                    "nodes": definition.get("nodes") or [],
                    "output": str(definition.get("output") or ""),
                }
            return 200, {"workflows": workflows}
        if method == "GET" and parts == ["subagents"]:
            return 200, {
                "subagents": orchestrator.list_subagents() if orchestrator is not None else {}
            }
        if method == "GET" and parts == ["metrics"]:
            HubAuthManager.require(principal, "viewer")
            return 200, build_metrics(runtime)
        if method == "GET" and parts == ["compat-matrix"]:
            HubAuthManager.require(principal, "viewer")
            return 200, build_compat_matrix(runtime)
        if method == "GET" and len(parts) == 3 and parts[0] == "tasks" and parts[2] == "replay":
            HubAuthManager.require(principal, "viewer")
            if orchestrator is None:
                raise HubServerError("编排功能未启用")
            return 200, replay_task(runtime, parts[1])
        if method == "GET" and len(parts) == 2 and parts[0] == "traces":
            HubAuthManager.require(principal, "viewer")
            if orchestrator is None:
                raise HubServerError("编排功能未启用")
            orchestrator.get_task(parts[1])
            records = read_trace(runtime.config, parts[1], limit=0)
            return 200, {
                "ok": True,
                "task_id": parts[1],
                "count": len(records),
                "records": records,
            }
        if method == "GET" and parts == ["sessions"]:
            HubAuthManager.require(principal, "viewer")
            if sessions is None:
                return 200, {"sessions": [], "count": 0}
            raw_limit = (query.get("limit") or [""])[0]
            limit: Optional[int] = None
            if raw_limit:
                try:
                    limit = max(1, min(200, int(raw_limit)))
                except ValueError:
                    limit = None
            listed = sessions.list(limit=limit)
            return 200, {"sessions": listed, "count": len(listed)}
        if method == "POST" and parts == ["sessions"]:
            HubAuthManager.require(principal, "operator")
            if sessions is None or orchestrator is None:
                raise HubServerError("多轮会话未启用")
            payload = self._json_body(body)
            agent = str(payload.get("agent") or "default").strip() or "default"
            if agent != "default" and agent not in orchestrator.subagents:
                raise OrchestrationError(f"未知子智能体：{agent}")
            session = sessions.create(
                title=str(payload.get("title") or ""),
                agent=agent,
                metadata={
                    "source": "web-api",
                    "user": principal.user,
                },
            )
            return 200, {"ok": True, "session": session}
        if method == "POST" and len(parts) == 3 and parts[0] == "sessions" and parts[2] == "clear":
            HubAuthManager.require(principal, "operator")
            if sessions is None:
                raise HubServerError("多轮会话未启用")
            return 200, {"ok": True, "session": sessions.clear(parts[1])}
        if method == "POST" and len(parts) == 3 and parts[0] == "sessions" and parts[2] == "messages":
            HubAuthManager.require(principal, "operator")
            if sessions is None or orchestrator is None:
                raise HubServerError("多轮会话未启用")
            payload = self._json_body(body)
            message = str(payload.get("message") or payload.get("prompt") or "").strip()
            if not message:
                raise HubServerError("message 不能为空")
            current = sessions.get(parts[1])
            agent = str(payload.get("agent") or current.get("agent") or "default").strip() or "default"
            task = orchestrator.submit_chat(
                parts[1],
                message,
                agent=agent,
                metadata={"source": "web-chat", "user": principal.user},
                wait=bool(payload.get("wait", True)),
            )
            return 200, {
                "ok": True,
                "session_id": parts[1],
                "task": task,
                "task_id": task["id"],
            }
        if len(parts) == 2 and parts[0] == "sessions":
            if method == "GET":
                HubAuthManager.require(principal, "viewer")
                if sessions is None:
                    raise HubServerError("多轮会话未启用")
                return 200, {"ok": True, "session": sessions.get(parts[1])}
            if method == "PATCH":
                HubAuthManager.require(principal, "operator")
                if sessions is None:
                    raise HubServerError("多轮会话未启用")
                payload = self._json_body(body)
                return 200, {
                    "ok": True,
                    "session": sessions.rename(parts[1], str(payload.get("title") or "")),
                }
            if method == "DELETE":
                HubAuthManager.require(principal, "operator")
                if sessions is None:
                    raise HubServerError("多轮会话未启用")
                sessions.delete(parts[1])
                return 200, {"ok": True, "session_id": parts[1]}
        if method == "GET" and parts == ["tasks"]:
            if orchestrator is None:
                return 200, {"tasks": [], "count": 0}
            raw_limit = (query.get("limit") or ["50"])[0]
            try:
                limit = max(1, min(200, int(raw_limit)))
            except ValueError:
                limit = 50
            status_filter = (query.get("status") or [""])[0].strip() or None
            tasks = orchestrator.list_tasks(limit=limit, status=status_filter)
            return 200, {"tasks": tasks, "count": len(tasks)}
        if method == "GET" and len(parts) == 2 and parts[0] == "tasks":
            HubAuthManager.require(principal, "viewer")
            if orchestrator is None:
                raise HubServerError("编排功能未启用")
            return 200, orchestrator.get_task(parts[1])
        if method == "POST" and parts == ["tasks"]:
            HubAuthManager.require(principal, "operator")
            if orchestrator is None:
                raise HubServerError("编排功能未启用")
            payload = self._json_body(body)
            prompt = str(payload.get("prompt") or payload.get("message") or "").strip()
            if not prompt:
                raise HubServerError("prompt 不能为空")
            agent = str(payload.get("agent") or "default").strip() or "default"
            wait = bool(payload.get("wait", False))
            task = orchestrator.submit_agent(
                name=str(payload.get("name") or "web-task"),
                prompt=prompt,
                agent=agent,
                metadata={"source": "web-api", "user": principal.user},
                wait=wait,
            )
            return 200, {"ok": True, "task": task, "task_id": task["id"]}
        if method == "POST" and len(parts) == 3 and parts[0] == "tasks" and parts[2] == "cancel":
            HubAuthManager.require(principal, "operator")
            if orchestrator is None:
                raise HubServerError("编排功能未启用")
            result = orchestrator.cancel_task(parts[1])
            return 200, result
        if method == "POST" and len(parts) == 3 and parts[0] == "tasks" and parts[2] == "resume":
            HubAuthManager.require(principal, "operator")
            if orchestrator is None:
                raise HubServerError("编排功能未启用")
            payload = self._json_body(body)
            wait = bool(payload.get("wait", False))
            return 200, {"ok": True, "task": orchestrator.resume_task(parts[1], wait=wait)}
        if method == "POST" and parts == ["chat"]:
            HubAuthManager.require(principal, "operator")
            if orchestrator is None:
                raise HubServerError("编排功能未启用")
            payload = self._json_body(body)
            message = str(payload.get("message") or payload.get("prompt") or "").strip()
            if not message:
                raise HubServerError("message 不能为空")
            agent = str(payload.get("agent") or "default").strip() or "default"
            wait = bool(payload.get("wait", True))
            session_id = str(payload.get("session_id") or "").strip()
            if session_id:
                if sessions is None:
                    raise HubServerError("多轮会话未启用")
                current = sessions.get(session_id)
                if not str(payload.get("agent") or "").strip():
                    agent = str(current.get("agent") or "default")
                task = orchestrator.submit_chat(
                    session_id,
                    message,
                    agent=agent,
                    metadata={"source": "web-chat", "user": principal.user},
                    wait=wait,
                )
                return 200, {
                    "ok": True,
                    "session_id": session_id,
                    "task": task,
                    "task_id": task["id"],
                }
            task = orchestrator.submit_agent(
                name="web-chat",
                prompt=message,
                agent=agent,
                metadata={"source": "web-chat", "user": principal.user},
                wait=wait,
            )
            return 200, {"ok": True, "task": task, "task_id": task["id"]}
        if method == "POST" and len(parts) == 3 and parts[0] == "workflows" and parts[2] == "run":
            HubAuthManager.require(principal, "operator")
            if orchestrator is None:
                raise HubServerError("编排功能未启用")
            payload = self._json_body(body)
            variables = payload.get("variables")
            if variables is not None and not isinstance(variables, dict):
                raise HubServerError("variables 必须是 JSON 对象")
            task = orchestrator.run_workflow(
                parts[1],
                str(payload.get("input") or ""),
                variables=variables or {},
                wait=bool(payload.get("wait", False)),
                metadata={"source": "web-api", "user": principal.user},
            )
            return 200, {"ok": True, "task": task, "task_id": task["id"]}
        if method == "GET" and parts == ["triggers"]:
            return 200, {
                "triggers": triggers.list_triggers() if triggers is not None else []
            }
        if method == "POST" and parts == ["triggers", "run-due"]:
            HubAuthManager.require(principal, "operator")
            results = triggers.run_due(wait=False) if triggers is not None else []
            return 200, {"ok": True, "results": results}
        if method == "POST" and parts == ["events"]:
            HubAuthManager.require(principal, "operator")
            if triggers is None:
                raise HubServerError("触发器未启用")
            payload = self._json_body(body)
            event_name = str(payload.get("event") or "").strip()
            if not event_name:
                raise HubServerError("event 不能为空")
            event_payload = payload.get("payload")
            if event_payload is None:
                event_payload = {}
            results = triggers.emit_event(event_name, event_payload, wait=False)
            return 200, {"ok": True, "results": results}
        if method == "GET" and parts == ["checkpoints"]:
            HubAuthManager.require(principal, "operator")
            store = runtime.checkpoints
            if store is None:
                return 200, {"enabled": False, "count": 0, "checkpoints": []}
            raw_limit = (query.get("limit") or ["50"])[0]
            try:
                limit = max(1, min(200, int(raw_limit)))
            except ValueError:
                limit = 50
            return 200, {
                "enabled": True,
                "count": store.count(),
                "checkpoints": store.list(limit=limit),
            }
        if method == "POST" and parts == ["checkpoints", "rollback"]:
            HubAuthManager.require(principal, "admin")
            store = runtime.checkpoints
            if store is None:
                raise HubServerError("检查点功能未启用")
            payload = self._json_body(body)
            checkpoint_id = str(payload.get("checkpoint_id") or "").strip()
            if not checkpoint_id:
                raise HubServerError("checkpoint_id 不能为空")
            return 200, store.rollback(checkpoint_id)
        if method == "POST" and parts == ["reload"]:
            HubAuthManager.require(principal, "admin")
            health = runtime.reload()
            return 200, {"ok": True, "health": health}
        return 404, {"ok": False, "error": "接口不存在"}


class HubHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class HubRequestHandler(BaseHTTPRequestHandler):
    server_version = "pasAgentHub/0.11"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        if getattr(self.server, "quiet", False):
            return
        sys.stderr.write("[hub_server] %s - %s\n" % (self.address_string(), fmt % args))

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(
            status,
            data,
            "application/json; charset=utf-8",
            {"Cache-Control": "no-store"},
        )

    def _serve_static(self, name: str) -> None:
        assets: Path = self.server.app.assets_dir
        if name == "":
            name = "index.html"
        allowed = {"index.html", "app.js", "styles.css", "favicon.svg"}
        if name not in allowed:
            self._send_json(404, {"ok": False, "error": "资源不存在"})
            return
        target = assets / name
        if not target.exists():
            self._send_json(404, {"ok": False, "error": "资源不存在"})
            return
        content_types = {
            ".html": "text/html; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".svg": "image/svg+xml",
        }
        body = target.read_bytes()
        headers = {}
        if name == "index.html":
            headers["Content-Security-Policy"] = (
                "default-src 'self'; style-src 'self'; script-src 'self'; "
                "connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; "
                "base-uri 'none'; form-action 'self'"
            )
            headers["Cache-Control"] = "no-cache"
        self._send_bytes(
            200,
            body,
            content_types.get(target.suffix.lower(), "application/octet-stream"),
            headers,
        )

    def _read_body(self) -> Tuple[Optional[bytes], Optional[Tuple[int, Dict[str, Any]]]]:
        raw_length = self.headers.get("Content-Length")
        if not raw_length:
            return b"", None
        try:
            length = int(raw_length)
        except ValueError:
            return None, (400, {"ok": False, "error": "Content-Length 非法"})
        if length < 0:
            return None, (400, {"ok": False, "error": "Content-Length 非法"})
        if length > MAX_BODY_BYTES:
            return None, (413, {"ok": False, "error": "请求体过大"})
        return self.rfile.read(length) if length else b"", None

    def _bearer_token(self) -> Optional[str]:
        header = self.headers.get("Authorization") or ""
        if header.lower().startswith("bearer "):
            return header[7:].strip() or None
        alt = self.headers.get("X-Hub-Token")
        return alt.strip() if alt and alt.strip() else None

    @staticmethod
    def _sse_frame(event: Dict[str, Any]) -> bytes:
        event_type = str(event.get("type") or "message").replace("\r", " ").replace("\n", " ")
        payload = json.dumps(event, ensure_ascii=False, default=str)
        lines = []
        if event.get("seq") is not None:
            lines.append(f"id: {event.get('seq')}")
        lines.append(f"event: {event_type}")
        lines.append("data: " + payload)
        return ("\n".join(lines) + "\n\n").encode("utf-8")

    def _stream_error(self, status: int, message: str) -> None:
        self._send_json(status, {"ok": False, "error": message})

    def _stream_task_events(self, task_id: str) -> None:
        """Serve ``GET /api/tasks/<id>/events`` as a Server-Sent Events stream."""
        app: HubServerApp = self.server.app
        try:
            principal = app.auth.authenticate(self._bearer_token())
        except AuthError as exc:
            self._stream_error(exc.status, str(exc))
            return
        try:
            app.auth.require(principal, "viewer")
        except AuthError as exc:
            self._stream_error(exc.status, str(exc))
            return
        runtime = app.runtimes.get(principal.tenant)
        if runtime is None:
            self._stream_error(403, f"租户不存在：{principal.tenant}")
            return
        orchestrator = runtime.orchestrator
        if orchestrator is None:
            self._stream_error(400, "编排功能未启用")
            return
        try:
            task = orchestrator.get_task(task_id)
        except OrchestrationError as exc:
            message = str(exc)
            self._stream_error(404 if "不存在" in message else 400, message)
            return
        parsed = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        raw_after = (query.get("after") or ["0"])[0]
        try:
            after = max(0, int(raw_after or 0))
        except ValueError:
            self._stream_error(400, "after 必须是整数")
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.close_connection = True

        def write_bytes(data: bytes) -> bool:
            try:
                self.wfile.write(data)
                self.wfile.flush()
                return True
            except (BrokenPipeError, ConnectionResetError, OSError):
                return False

        def terminal_event(current: Dict[str, Any]) -> Dict[str, Any]:
            result = current.get("result")
            if not isinstance(result, dict):
                result = {}
            return {
                "type": "task_finished",
                "task_id": task_id,
                "status": str(current.get("status") or ""),
                "error": str(current.get("error") or ""),
                "steps": int(result.get("steps") or 0),
                "answer": str(result.get("answer") or ""),
            }

        if not write_bytes(self._sse_frame({
            "type": "open",
            "task_id": task_id,
            "status": str(task.get("status") or ""),
        })):
            return

        last_seq = after
        sent_terminal = False
        while True:
            events, closed = orchestrator.events.wait(
                task_id, after=last_seq, timeout=15.0
            )
            for event in events:
                if not write_bytes(self._sse_frame(event)):
                    return
                try:
                    last_seq = max(last_seq, int(event.get("seq") or 0))
                except (TypeError, ValueError):
                    pass
                if event.get("type") in ("task_finished", "task_error"):
                    sent_terminal = True
            if closed:
                try:
                    task = orchestrator.get_task(task_id)
                except OrchestrationError:
                    task = task or {}
                if not sent_terminal and task.get("status") in STREAM_TERMINAL_STATUSES:
                    if not write_bytes(self._sse_frame(terminal_event(task))):
                        return
                    sent_terminal = True
                if not write_bytes(self._sse_frame({
                    "type": "stream_end",
                    "task_id": task_id,
                    "status": str(task.get("status") or ""),
                    "seq": last_seq,
                })):
                    return
                return
            if events:
                continue
            try:
                task = orchestrator.get_task(task_id)
            except OrchestrationError:
                return
            status = str(task.get("status") or "")
            if status in STREAM_TERMINAL_STATUSES:
                remaining, closed_now = orchestrator.events.snapshot(task_id, after=last_seq)
                for event in remaining:
                    if not write_bytes(self._sse_frame(event)):
                        return
                    last_seq = max(last_seq, int(event.get("seq") or last_seq))
                    if event.get("type") in ("task_finished", "task_error"):
                        sent_terminal = True
                if not sent_terminal and not closed_now:
                    if not write_bytes(self._sse_frame(terminal_event(task))):
                        return
                    sent_terminal = True
                if not write_bytes(self._sse_frame({
                    "type": "stream_end",
                    "task_id": task_id,
                    "status": status,
                    "seq": last_seq,
                })):
                    return
                return
            if not write_bytes(b": keep-alive\n\n"):
                return

    def _handle(self, method: str) -> None:
        app: HubServerApp = self.server.app
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if method == "GET" and path == "/healthz":
            self._send_json(200, {"ok": True, "service": "pasagent-hub"})
            return
        if method == "GET" and path in ("/", "/index.html"):
            self._serve_static("index.html")
            return
        if method == "GET" and path.startswith("/static/"):
            self._serve_static(path[len("/static/"):])
            return
        if method == "GET" and path.startswith("/api/tasks/"):
            segments = [
                urllib.parse.unquote(part)
                for part in path.strip("/").split("/")
                if part
            ]
            if (
                len(segments) == 4
                and segments[0] == "api"
                and segments[1] == "tasks"
                and segments[3] == "events"
            ):
                self._stream_task_events(segments[2])
                return
        is_mcp = path.rstrip("/") == "/mcp"
        if is_mcp and method != "POST":
            self._send_bytes(
                405,
                '{"ok": false, "error": "MCP 端点仅支持 POST"}'.encode("utf-8"),
                "application/json; charset=utf-8",
                {"Allow": "POST", "Cache-Control": "no-store"},
            )
            return
        if not is_mcp and not path.startswith("/api/"):
            self._send_json(404, {"ok": False, "error": "路径不存在"})
            return
        body: Any = None
        if method in ("POST", "PUT", "PATCH"):
            raw_body, error = self._read_body()
            if error is not None:
                self._send_json(error[0], error[1])
                return
            if raw_body:
                try:
                    body = json.loads(raw_body.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    if is_mcp:
                        self._send_json(
                            400,
                            {
                                "jsonrpc": "2.0",
                                "id": None,
                                "error": {"code": -32700, "message": "Parse error"},
                            },
                        )
                    else:
                        self._send_json(400, {"ok": False, "error": "请求体不是合法 JSON"})
                    return
            else:
                body = {}
        if is_mcp:
            status, payload = app.dispatch_mcp(body, self._bearer_token())
            if payload is None:
                self._send_bytes(
                    status,
                    b"",
                    "application/json; charset=utf-8",
                    {"Cache-Control": "no-store"},
                )
            else:
                self._send_json(status, payload)
            return
        status, payload = app.dispatch_api(method, self.path, body, self._bearer_token())
        self._send_json(status, payload)

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler name
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler name
        self._handle("POST")

    def do_PATCH(self) -> None:  # noqa: N802 - stdlib handler name
        self._handle("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802 - stdlib handler name
        self._handle("DELETE")


def create_http_server(
    app: HubServerApp,
    *,
    host: Optional[str] = None,
    port: Optional[int] = None,
    quiet: bool = False,
) -> HubHTTPServer:
    bind_host = host or app.host
    bind_port = int(port if port is not None else app.port)
    server_cls: Any = HubHTTPServer
    if ":" in bind_host:
        class HubHTTPServerV6(HubHTTPServer):
            address_family = socket.AF_INET6
        server_cls = HubHTTPServerV6
    httpd = server_cls((bind_host, bind_port), HubRequestHandler)
    httpd.app = app
    httpd.quiet = quiet
    return httpd


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hub_server",
        description="pasAgent Hub 本地 Web 控制台与 JSON API 服务。",
    )
    parser.add_argument("--config", default="pasagent.hub.json", help="Hub JSON 配置路径")
    parser.add_argument("--host", default=None, help="监听地址（覆盖 deployment.host）")
    parser.add_argument("--port", type=int, default=None, help="监听端口（覆盖 deployment.port）")
    parser.add_argument(
        "--no-auth",
        action="store_true",
        help="关闭令牌鉴权，仅允许绑定回环地址，适合本机调试",
    )
    parser.add_argument("--check", action="store_true", help="校验配置并输出部署摘要")
    parser.add_argument("--quiet", action="store_true", help="不打印访问日志")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = HubConfig.load(args.config)
    except HubConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2
    if args.check:
        report = config.check()
        report["deployment_manifest"] = config.manifest().get("deployment", {})
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1
    try:
        app = HubServerApp(
            args.config,
            no_auth=args.no_auth,
            host=args.host,
            port=args.port,
        )
    except (AuthError, HubConfigError, HubServerError) as exc:
        print(f"启动失败：{exc}", file=sys.stderr)
        return 2
    try:
        httpd = create_http_server(app, host=app.host, port=app.port, quiet=args.quiet)
    except OSError as exc:
        app.close()
        print(f"监听失败：{exc}", file=sys.stderr)
        return 2
    bound_host, bound_port = httpd.server_address[0], httpd.server_address[1]
    if ":" in str(bound_host):
        url_host = f"[{bound_host}]"
    else:
        url_host = str(bound_host)
    print(f"pasAgent Hub 控制台已启动：http://{url_host}:{bound_port}/")
    if app.no_auth:
        print("警告：已启用 --no-auth，仅限本机调试使用。", file=sys.stderr)
    try:
        httpd.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print()
    finally:
        httpd.server_close()
        app.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())