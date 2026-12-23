#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Configuration loader and capability manifest builder for pasAgent hub."""

from __future__ import annotations

import json
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional

from hub_context import MemoryStore, PlanStore
from hub_contracts import CapabilityManifest, ConnectorDescriptor
from hub_policy import PermissionPolicy


class HubConfigError(ValueError):
    """Raised when pasagent.hub.json is missing or malformed."""


def _resolve_path(base: Path, value: Any) -> Optional[Path]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = base / path
    return path


class HubConfig:
    """Normalized hub configuration loaded from a single JSON file."""

    def __init__(self, data: Dict[str, Any], *, path: Path) -> None:
        if not isinstance(data, dict):
            raise HubConfigError("Hub 配置根节点必须是 JSON 对象")
        version = data.get("version", 1)
        if version != 1:
            raise HubConfigError(f"不支持的 Hub 配置版本：{version}")
        self.raw = data
        self.path = Path(path).expanduser().resolve()
        self.base_dir = self.path.parent
        self.source_path = str(self.path)

        workspace_raw = str(data.get("workspace") or ".").strip() or "."
        workspace = Path(workspace_raw).expanduser()
        if not workspace.is_absolute():
            workspace = self.base_dir / workspace
        self.workspace = workspace.resolve()

        agent = data.get("agent")
        if agent is None:
            agent = {}
        if not isinstance(agent, dict):
            raise HubConfigError("agent 必须是 JSON 对象")
        self.agent: Dict[str, Any] = dict(agent)
        self.agent.setdefault("provider", "local")
        self.agent.setdefault("model", "")
        self.agent.setdefault("permission_mode", "standard")
        self.agent.setdefault("profile", "general")

        context = data.get("context")
        if context is None:
            context = {}
        if not isinstance(context, dict):
            raise HubConfigError("context 必须是 JSON 对象")
        self.context_settings = dict(context)
        rules = context.get("rules", ["PASAGENT.md", "AGENTS.md"])
        if not isinstance(rules, list):
            raise HubConfigError("context.rules 必须是字符串数组")
        self.rules: List[str] = [str(r) for r in rules if str(r).strip()]
        self.memory_file = _resolve_path(
            self.workspace, context.get("memory_file") or ".pasagent/memory.jsonl"
        )
        self.plan_file = _resolve_path(
            self.workspace, context.get("plan_file") or ".pasagent/plan.json"
        )
        self.audit_file = _resolve_path(
            self.workspace, context.get("audit_file") or ".pasagent/audit.jsonl"
        )

        sources = data.get("sources")
        if sources is None:
            sources = {}
        if not isinstance(sources, dict):
            raise HubConfigError("sources 必须是 JSON 对象")

        builtin_raw = sources.get("builtin") if isinstance(sources.get("builtin"), dict) else {}
        builtin_enabled = bool(builtin_raw.get("enabled", True))
        self.builtin: Dict[str, Any] = {
            "enabled": builtin_enabled,
            "allow_write": bool(builtin_raw.get(
                "allow_write", not bool(self.agent.get("read_only", False))
            )),
            "allow_python": bool(builtin_raw.get(
                "allow_python", self.agent.get("allow_python", False)
            )),
            "allow_shell": bool(builtin_raw.get(
                "allow_shell", self.agent.get("allow_shell", False)
            )),
        }

        lf_raw = sources.get("lingofuse") if isinstance(sources.get("lingofuse"), dict) else {}
        self.lingofuse: Dict[str, Any] = dict(lf_raw)
        self.lingofuse.setdefault("enabled", False)
        self.lingofuse.setdefault("mode", "auto")
        self.lingofuse.setdefault("endpoint", "ipc:agent")
        self.lingofuse.setdefault("language", "pascal")
        self.lingofuse.setdefault("risk", "execute")
        self.lingofuse.setdefault("timeout_ms", 5000)
        self.lingofuse.setdefault("reg_agent_app", "local_agent")
        self.lingofuse.setdefault("tool_provider_app", "agent_main_app")
        self.lingofuse.setdefault("agent_main_api", "agent_main")
        self.lingofuse.setdefault("agent_log_api", "agent_log")

        raw_servers = sources.get("mcp_servers", [])
        if not isinstance(raw_servers, list):
            raise HubConfigError("sources.mcp_servers 必须是数组")
        self.mcp_servers: List[Dict[str, Any]] = []
        seen_ids = set()
        for index, item in enumerate(raw_servers):
            if not isinstance(item, dict):
                raise HubConfigError(f"mcp_servers[{index}] 必须是对象")
            server = dict(item)
            server_id = str(server.get("id") or server.get("name") or f"server-{index + 1}").strip()
            if not server_id:
                raise HubConfigError(f"mcp_servers[{index}] 缺少 id")
            if server_id in seen_ids:
                raise HubConfigError(f"mcp_servers 存在重复 id：{server_id}")
            seen_ids.add(server_id)
            server["id"] = server_id
            if "enabled" not in server:
                server["enabled"] = True
            raw_transport = str(server.get("transport") or "").lower().strip()
            if not raw_transport:
                raw_transport = "http" if server.get("url") and not server.get("command") else "stdio"
            if raw_transport in ("streamable-http", "mcp-http", "http-sse", "sse"):
                raw_transport = "http"
            if raw_transport not in ("stdio", "http"):
                raise HubConfigError(
                    f"mcp_servers[{index}] 不支持 transport：{raw_transport}；可选 stdio/http"
                )
            server["transport"] = raw_transport
            if server.get("enabled", True):
                if raw_transport == "stdio" and not server.get("command"):
                    raise HubConfigError(f"mcp_servers[{index}] 缺少 command")
                if raw_transport == "http" and not str(server.get("url") or "").strip():
                    raise HubConfigError(f"mcp_servers[{index}] 缺少 url")
            self.mcp_servers.append(server)

    @classmethod
    def load(cls, path: str | Path) -> "HubConfig":
        config_path = Path(path).expanduser()
        if not config_path.exists():
            raise HubConfigError(f"Hub 配置文件不存在：{config_path}")
        try:
            data = json.loads(config_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise HubConfigError(f"Hub 配置 JSON 解析失败：{exc}") from exc
        except OSError as exc:
            raise HubConfigError(f"读取 Hub 配置失败：{exc}") from exc
        return cls(data, path=config_path)

    def lingofuse_enabled(self) -> bool:
        value = self.lingofuse.get("enabled", False)
        if isinstance(value, str):
            return value.strip().lower() not in ("", "false", "off", "no", "none", "0")
        return bool(value)

    def check(self) -> Dict[str, Any]:
        issues: List[str] = []
        warnings: List[str] = []
        if not self.workspace.exists():
            issues.append(f"工作区不存在：{self.workspace}")
        elif not self.workspace.is_dir():
            issues.append(f"工作区不是目录：{self.workspace}")
        enabled_servers = [s for s in self.mcp_servers if s.get("enabled", True)]
        for server in enabled_servers:
            transport = str(server.get("transport") or "stdio")
            if transport == "http":
                if not str(server.get("url") or "").strip():
                    issues.append(f"MCP server {server.get('id')} 缺少 url")
                continue
            command = server.get("command")
            if not command:
                issues.append(f"MCP server {server.get('id')} 缺少 command")
            elif isinstance(command, list) and not command:
                issues.append(f"MCP server {server.get('id')} 的 command 数组为空")
        if self.lingofuse_enabled() and not str(self.lingofuse.get("endpoint") or "").strip():
            warnings.append("lingofuse 已启用但 endpoint 为空")
        mode = str(self.agent.get("permission_mode") or "standard")
        if mode not in ("readonly", "standard", "ask", "trusted"):
            issues.append(f"无效 permission_mode：{mode}")
        return {
            "ok": not issues,
            "issues": issues,
            "warnings": warnings,
            "workspace": str(self.workspace),
            "enabled_mcp_servers": len(enabled_servers),
            "lingofuse_enabled": self.lingofuse_enabled(),
        }

    def manifest(self, policy: Optional[PermissionPolicy] = None) -> Dict[str, Any]:
        connectors: List[ConnectorDescriptor] = [
            ConnectorDescriptor(
                id="builtin",
                kind="builtin",
                language="python",
                transport="in-process",
                enabled=bool(self.builtin.get("enabled", True)),
                risk="execute",
                capabilities=["tools", "filesystem", "python", "shell"],
                details={
                    "allow_write": bool(self.builtin.get("allow_write")),
                    "allow_python": bool(self.builtin.get("allow_python")),
                    "allow_shell": bool(self.builtin.get("allow_shell")),
                },
            )
        ]
        lf = self.lingofuse
        lf_language = str(lf.get("language") or "pascal")
        connectors.append(ConnectorDescriptor(
            id=f"lingofuse:{lf_language}",
            kind="lingofuse",
            language=lf_language,
            transport="lingofuse-ipc",
            enabled=self.lingofuse_enabled(),
            risk=str(lf.get("risk") or "execute"),
            capabilities=["mcp-tools", "language-bridge"],
            details={
                "endpoint": str(lf.get("endpoint") or ""),
                "mode": str(lf.get("mode") or "auto"),
                "timeout_ms": int(lf.get("timeout_ms") or 5000),
            },
        ))
        for server in self.mcp_servers:
            transport = str(server.get("transport") or "stdio")
            if transport == "http":
                parsed = urllib.parse.urlparse(str(server.get("url") or ""))
                safe_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
                details = {
                    "url": safe_url,
                    "headers_count": len(server.get("headers") or {}),
                    "timeout_s": float(server.get("timeout_s") or 30),
                }
                kind = "mcp-http"
                transport_name = "mcp-http"
            else:
                command = server.get("command")
                if isinstance(command, list) and command:
                    command_name = Path(str(command[0])).name
                elif isinstance(command, str):
                    command_name = Path(command.split()[0]).name if command.strip() else ""
                else:
                    command_name = ""
                details = {
                    "command": command_name,
                    "args_count": len(server.get("args") or []),
                    "timeout_s": float(server.get("timeout_s") or 30),
                }
                kind = "mcp-stdio"
                transport_name = "mcp-stdio"
            connectors.append(ConnectorDescriptor(
                id=str(server.get("id")),
                kind=kind,
                language=str(server.get("language") or "agnostic"),
                transport=transport_name,
                enabled=bool(server.get("enabled", True)),
                risk=str(server.get("risk") or "execute"),
                capabilities=["mcp-tools"],
                details=details,
            ))
        permission = policy.describe() if policy else {
            "mode": str(self.agent.get("permission_mode") or "standard"),
            "audit_enabled": bool(self.audit_file),
            "approval_callback": False,
        }
        manifest = CapabilityManifest(
            workspace=str(self.workspace),
            connectors=connectors,
            permission=permission,
            model={
                "provider": str(self.agent.get("provider") or "local"),
                "model": str(self.agent.get("model") or ""),
            },
            context={
                "rules": list(self.rules),
                "memory_enabled": bool(self.memory_file),
                "plan_enabled": bool(self.plan_file),
                "audit_enabled": bool(self.audit_file),
            },
        )
        return manifest.to_dict()

    def build_context_objects(self):
        memory = MemoryStore(self.memory_file) if self.memory_file else None
        plan = PlanStore(self.plan_file) if self.plan_file else None
        return memory, plan