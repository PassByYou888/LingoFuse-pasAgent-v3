#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Runtime assembler for the pasAgent application hub.

HubRuntime turns a declarative HubConfig into a runnable LocalAgent with
permission policy, project rules, memory, plan tools, LingoFuse language
connectors and generic MCP stdio servers.  Future language connectors plug in
through the same ToolSpec/ConnectorDescriptor contracts.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from agent_tools import (
    ToolRegistry,
    add_mcp_tools,
    register_builtin_tools,
)
from hub_config import HubConfig
from hub_context import HubContext
from hub_execution import build_isolated_env
from hub_mcp import add_http_mcp_tools, add_stdio_mcp_tools
from hub_orchestrator import OrchestrationError, Orchestrator
from hub_policy import PermissionPolicy
from hub_sessions import ChatSessionManager
from hub_triggers import TriggerManager
from local_agent import AgentConfig, AgentSession, LocalAgent


class HubRuntime:
    """Build and own all hub components for one configuration."""

    def __init__(
        self,
        config: HubConfig,
        *,
        policy: Optional[PermissionPolicy] = None,
        registry: Optional[ToolRegistry] = None,
        client: Optional[Any] = None,
        approval_callback: Optional[Callable[[str, str, Dict[str, Any]], bool]] = None,
    ) -> None:
        self.config = config
        self.secrets = config.build_secret_resolver()
        self.checkpoints = config.build_checkpoint_store()
        self.policy = policy or PermissionPolicy(
            str(config.agent.get("permission_mode") or "standard"),
            approval_callback=approval_callback,
            **config.policy_kwargs(),
        )
        self.memory, self.plan = config.build_context_objects()
        self.context = HubContext(
            config.workspace,
            rule_names=config.rules,
            memory=self.memory,
            plan=self.plan,
            max_rule_chars=int(config.context_settings.get("max_rule_chars") or 12000),
        )
        self.client = client
        self.mcp_infos: List[Dict[str, Any]] = []
        self.lingofuse_info: Optional[Dict[str, Any]] = None
        self.agent: Optional[LocalAgent] = None
        self.registry = registry if registry is not None else self._build_registry()
        self.orchestrator: Optional[Orchestrator] = None
        self.triggers: Optional[TriggerManager] = None
        self.chat_sessions: Optional[ChatSessionManager] = None
        if self.config.orchestration_enabled:
            self.chat_sessions = ChatSessionManager(self.config.chat_sessions_dir)
            self.orchestrator = Orchestrator(
                self.config.workspace,
                agent_factory=self.build_child_agent,
                tool_registry=self.registry,
                policy=self.policy,
                tasks_dir=self.config.tasks_dir,
                audit_file=self.config.orchestration_audit_file,
                subagents=self.config.subagents,
                workflows=self.config.workflows,
                max_parallel_tasks=self.config.max_parallel_tasks,
                max_parallel_nodes=self.config.max_parallel_nodes,
                chat_sessions=self.chat_sessions,
                trace_file=(
                    self.config.evaluation_trace_file
                    if self.config.evaluation_enabled
                    else None
                ),
            )
            self.orchestrator.register_tools(self.registry)
            self.triggers = TriggerManager(
                self.orchestrator,
                triggers=self.config.triggers,
                state_file=self.config.trigger_state_file,
            )
            self.triggers.register_tools(self.registry)
            if self.config.auto_start_triggers and any(
                t.get("enabled") for t in self.config.triggers
            ):
                self.triggers.start_scheduler()

    def _build_execution_env(self) -> Dict[str, str]:
        extras = self.secrets.resolve_mapping(
            self.config.execution.get("env") or {},
            field="security.execution.env",
        )
        execution = self.config.execution
        return build_isolated_env(
            extra=extras,
            inherit_env=bool(execution.get("inherit_env", False)),
            allowlist=execution.get("env_allowlist"),
            deny_patterns=execution.get("env_deny_patterns"),
        )

    def _resolve_server_secrets(self, server: Dict[str, Any]) -> Dict[str, Any]:
        resolved = dict(server)
        server_id = str(server.get("id") or "server")
        if isinstance(server.get("headers"), dict):
            resolved["headers"] = self.secrets.resolve_mapping(
                server["headers"], field=f"mcp_servers.{server_id}.headers"
            )
        if isinstance(server.get("env"), dict):
            resolved["env"] = self.secrets.resolve_mapping(
                server["env"], field=f"mcp_servers.{server_id}.env"
            )
        return resolved

    def _build_registry(self) -> ToolRegistry:
        registry = ToolRegistry(checkpoint_store=self.checkpoints)
        builtin = self.config.builtin
        if builtin.get("enabled", True):
            register_builtin_tools(
                registry,
                self.config.workspace,
                allow_write=bool(builtin.get("allow_write", True)),
                allow_python=bool(builtin.get("allow_python", False)),
                allow_shell=bool(builtin.get("allow_shell", False)),
                allow_outside_write=self.config.allow_outside_workspace,
                isolated_execution=bool(self.config.execution.get("isolation", True)),
                execution_env=self._build_execution_env(),
            )
        if self.plan is not None:
            self.plan.plan_tools(registry)
        if self.memory is not None:
            self.memory.memory_tools(registry)

        if self.config.lingofuse_enabled():
            lf = self.config.lingofuse
            timeout_ms = int(lf.get("timeout_ms") or 5000)
            if str(lf.get("mode") or "auto").lower() == "auto":
                timeout_ms = min(timeout_ms, 1500)
            language = str(lf.get("language") or "pascal")
            try:
                info = add_mcp_tools(
                    registry,
                    endpoint=str(lf.get("endpoint") or "ipc:agent"),
                    timeout_ms=timeout_ms,
                    reg_agent_app_name=str(lf.get("reg_agent_app") or "local_agent"),
                    tool_provider_app=str(lf.get("tool_provider_app") or "agent_main_app"),
                    agent_main_api=str(lf.get("agent_main_api") or "agent_main"),
                    agent_log_api=str(lf.get("agent_log_api") or "agent_log"),
                    language=language,
                    connector=f"lingofuse:{language}",
                    risk=str(lf.get("risk") or "execute"),
                )
            except Exception as exc:
                info = {
                    "ok": False,
                    "connected": False,
                    "middleware": None,
                    "registered": [],
                    "skipped": [],
                    "warning": f"未连接 LingoFuse 工具提供者：{exc}",
                }
            self.lingofuse_info = info

        for server in self.config.mcp_servers:
            if not server.get("enabled", True):
                continue
            resolved_server = self._resolve_server_secrets(server)
            transport = str(server.get("transport") or "stdio").lower()
            if transport == "http":
                info = add_http_mcp_tools(registry, resolved_server)
            else:
                info = add_stdio_mcp_tools(
                    registry, resolved_server, base_dir=self.config.base_dir
                )
            self.mcp_infos.append(info)
        return registry

    def build_agent(self) -> LocalAgent:
        if self.agent is not None:
            return self.agent
        cfg = self.config
        agent = cfg.agent
        session_file = agent.get("session_file") or ""
        trace_file = agent.get("trace_file") or ""
        if session_file and not Path(session_file).expanduser().is_absolute():
            session_file = str((cfg.workspace / session_file).resolve())
        if trace_file and not Path(trace_file).expanduser().is_absolute():
            trace_file = str((cfg.workspace / trace_file).resolve())
        response_format = agent.get("response_format")
        if not isinstance(response_format, dict):
            response_format = None
        api_key = self.secrets.resolve(
                agent.get("api_key") or "", field="agent.api_key"
            )
        agent_config = AgentConfig(
            backend_url=str(agent.get("backend_url") or ""),
            model=str(agent.get("model") or ""),
            api_key=str(api_key or ""),
            provider=str(agent.get("provider") or "local"),
            vision_override=agent.get("vision_override"),
            timeout=int(agent.get("timeout") or 300),
            profile=str(agent.get("profile") or "general"),
            system_prompt=str(agent.get("system_prompt") or ""),
            workspace=str(cfg.workspace),
            enable_tools=bool(agent.get("enable_tools", True)),
            read_only=not bool(cfg.builtin.get("allow_write", True)),
            allow_python=bool(cfg.builtin.get("allow_python", False)),
            allow_shell=bool(cfg.builtin.get("allow_shell", False)),
            enable_mcp=False,
            mcp_mode="off",
            max_steps=int(agent.get("max_steps") or 8),
            max_tool_calls=int(agent.get("max_tool_calls") or 30),
            max_tool_result_chars=int(agent.get("max_tool_result_chars") or 12000),
            max_history_chars=int(agent.get("max_history_chars") or 180000),
            parallel_tool_calls=bool(agent.get("parallel_tool_calls", False)),
            max_parallel_tool_calls=max(1, int(agent.get("max_parallel_tool_calls") or 4)),
            temperature=agent.get("temperature"),
            max_tokens=agent.get("max_tokens"),
            response_format=response_format,
            image_detail=str(agent.get("image_detail") or "auto"),
            session_file=str(session_file),
            persist_images=bool(agent.get("persist_images", False)),
            trace_file=str(trace_file),
            json_output=bool(agent.get("json_output", False)),
            show_thinking=bool(agent.get("show_thinking", False)),
        )
        self.agent = LocalAgent(
            agent_config,
            client=self.client,
            registry=self.registry,
            policy=self.policy,
            context=self.context,
        )
        if self.lingofuse_info is not None:
            self.agent.mcp_info = self.lingofuse_info
        return self.agent

    def build_child_agent(
        self,
        agent_name: str = "default",
        *,
        session: Optional[AgentSession] = None,
    ) -> LocalAgent:
        """Create an isolated agent instance for an orchestration task.

        Sub-agents share the configured model gateway, policy, context and
        checkpoint store, but always get a fresh in-memory session/trace so
        concurrent background tasks cannot interleave conversation state.
        A persistent chat session may opt in by passing its ``AgentSession``.
        """
        name = (agent_name or "default").strip() or "default"
        if name != "default" and name not in self.config.subagents:
            raise OrchestrationError(f"未知子智能体：{name}")
        spec = dict(self.config.subagents.get(name) or {})
        base_agent = self.agent if self.agent is not None else self.build_agent()
        overrides: Dict[str, Any] = {
            "session_file": "",
            "trace_file": "",
            "persist_images": False,
        }
        for key in ("profile", "model", "system_prompt", "image_detail"):
            if spec.get(key) is not None and str(spec.get(key)).strip():
                overrides[key] = str(spec[key])
        for key in ("max_steps", "max_tool_calls", "max_tool_result_chars"):
            if spec.get(key) is not None:
                try:
                    overrides[key] = max(1, int(spec[key]))
                except (TypeError, ValueError) as exc:
                    raise OrchestrationError(
                        f"子智能体 {name}.{key} 必须是正整数"
                    ) from exc
        if spec.get("temperature") is not None:
            try:
                overrides["temperature"] = float(spec["temperature"])
            except (TypeError, ValueError) as exc:
                raise OrchestrationError(f"子智能体 {name}.temperature 必须是数字") from exc
        if spec.get("max_tokens") is not None:
            try:
                overrides["max_tokens"] = max(1, int(spec["max_tokens"]))
            except (TypeError, ValueError) as exc:
                raise OrchestrationError(f"子智能体 {name}.max_tokens 必须是正整数") from exc
        if "enable_tools" in spec:
            overrides["enable_tools"] = bool(spec["enable_tools"])
        if "parallel_tool_calls" in spec:
            overrides["parallel_tool_calls"] = bool(spec["parallel_tool_calls"])
        if spec.get("max_parallel_tool_calls") is not None:
            try:
                overrides["max_parallel_tool_calls"] = max(
                    1, int(spec["max_parallel_tool_calls"])
                )
            except (TypeError, ValueError) as exc:
                raise OrchestrationError(
                    f"子智能体 {name}.max_parallel_tool_calls 必须是正整数"
                ) from exc
        if "json_output" in spec:
            overrides["json_output"] = bool(spec["json_output"])
        if isinstance(spec.get("response_format"), dict):
            overrides["response_format"] = dict(spec["response_format"])
        child_config = replace(base_agent.config, **overrides)
        child_registry = self.registry
        if spec.get("tools") is not None:
            child_registry = ToolRegistry(checkpoint_store=self.checkpoints)
            available = self.registry.tools
            for tool_name in spec.get("tools") or []:
                if tool_name not in available:
                    raise OrchestrationError(
                        f"子智能体 {name} 引用了未知工具：{tool_name}"
                    )
                child_registry.register(available[tool_name])
        child = LocalAgent(
            child_config,
            client=self.client,
            registry=child_registry,
            session=session,
            policy=self.policy,
            context=self.context,
        )
        if self.lingofuse_info is not None:
            child.mcp_info = self.lingofuse_info
        return child

    def manifest(self) -> Dict[str, Any]:
        data = self.config.manifest(self.policy)
        data["diagnostics"] = {
            "lingofuse": {
                "ok": bool((self.lingofuse_info or {}).get("ok")) if self.lingofuse_info else False,
                "connected": bool((self.lingofuse_info or {}).get("connected")) if self.lingofuse_info else False,
                "warning": (self.lingofuse_info or {}).get("warning", ""),
                "registered": list((self.lingofuse_info or {}).get("registered") or []),
            } if self.lingofuse_info is not None else None,
            "mcp_servers": [
                {
                    "id": info.get("id"),
                    "transport": info.get("transport", "mcp-stdio"),
                    "ok": info.get("ok"),
                    "connected": info.get("connected"),
                    "registered": list(info.get("registered") or []),
                    "error": info.get("error", ""),
                }
                for info in self.mcp_infos
            ],
            "orchestration": (
                self.orchestrator.summary() if self.orchestrator is not None else {
                    "enabled": False,
                }
            ),
        }
        return data

    def health(self) -> Dict[str, Any]:
        """Return per-connector health for builtin, LingoFuse and MCP servers."""
        connectors: List[Dict[str, Any]] = []
        failures = 0
        builtin_enabled = bool(self.config.builtin.get("enabled", True))
        connectors.append({
            "id": "builtin",
            "kind": "builtin",
            "language": "python",
            "enabled": builtin_enabled,
            "status": "up" if builtin_enabled else "disabled",
            "ok": True,
            "registered": sorted(
                name for name, spec in self.registry.tools.items()
                if spec.source == "builtin"
            ),
        })
        lf_language = str(self.config.lingofuse.get("language") or "pascal")
        if self.config.lingofuse_enabled():
            info = self.lingofuse_info or {}
            ok = bool(info.get("ok") or info.get("connected"))
            if not ok:
                failures += 1
            connectors.append({
                "id": f"lingofuse:{lf_language}",
                "kind": "lingofuse",
                "language": lf_language,
                "enabled": True,
                "status": "up" if ok else "down",
                "ok": ok,
                "connected": bool(info.get("connected")),
                "registered": list(info.get("registered") or []),
                "error": str(info.get("warning") or info.get("error") or ""),
            })
        else:
            connectors.append({
                "id": f"lingofuse:{lf_language}",
                "kind": "lingofuse",
                "language": lf_language,
                "enabled": False,
                "status": "disabled",
                "ok": True,
                "registered": [],
            })
        info_by_id = {str(i.get("id")): i for i in self.mcp_infos}
        for server in self.config.mcp_servers:
            server_id = str(server.get("id"))
            enabled = bool(server.get("enabled", True))
            transport = str(server.get("transport") or "stdio")
            kind = "mcp-http" if transport == "http" else "mcp-stdio"
            language = str(server.get("language") or "agnostic")
            if not enabled:
                connectors.append({
                    "id": server_id,
                    "kind": kind,
                    "language": language,
                    "enabled": False,
                    "status": "disabled",
                    "ok": True,
                    "registered": [],
                })
                continue
            info = info_by_id.get(server_id)
            if info is None:
                connectors.append({
                    "id": server_id,
                    "kind": kind,
                    "language": language,
                    "enabled": True,
                    "status": "unknown",
                    "ok": True,
                    "registered": [],
                })
                continue
            ok = bool(info.get("ok"))
            if not ok:
                failures += 1
            connectors.append({
                "id": server_id,
                "kind": kind,
                "language": language,
                "enabled": True,
                "status": "up" if ok else "down",
                "ok": ok,
                "connected": bool(info.get("connected")),
                "registered": list(info.get("registered") or []),
                "error": str(info.get("error") or ""),
            })
        return {
            "ok": failures == 0,
            "connectors": connectors,
            "tools": len(self.registry.names()),
            "security": {
                "command_mode": self.policy.command_mode,
                "command_allowlist_count": len(self.policy.command_allowlist),
                "allow_outside_workspace": self.policy.allow_outside_workspace,
                "approval_rules_count": len(self.policy.approval_rules),
                "execution_isolation": bool(self.config.execution.get("isolation", True)),
            },
            "checkpoints": {
                "enabled": self.checkpoints is not None,
                "count": self.checkpoints.count() if self.checkpoints is not None else 0,
            },
            "chat_sessions": {
                "enabled": self.chat_sessions is not None,
                "count": self.chat_sessions.count() if self.chat_sessions is not None else 0,
                "dir": str(self.config.chat_sessions_dir),
            },
            "orchestration": (
                {
                    **self.orchestrator.summary(),
                    "enabled": True,
                    "triggers": (
                        len(self.triggers.triggers) if self.triggers is not None else 0
                    ),
                    "scheduler_running": bool(
                        self.triggers is not None
                        and self.triggers._thread is not None
                        and self.triggers._thread.is_alive()
                    ),
                }
                if self.orchestrator is not None
                else {"enabled": False}
            ),
            "manifest": self.config.manifest(self.policy),
        }

    @staticmethod
    def _shutdown_components(
        agent: Optional[LocalAgent],
        mcp_infos: List[Dict[str, Any]],
        lingofuse_info: Optional[Dict[str, Any]],
    ) -> None:
        if agent is not None:
            try:
                agent.close()
            except Exception:
                pass
        for info in mcp_infos or []:
            client = info.get("client")
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
        mw = (lingofuse_info or {}).get("middleware")
        if mw is not None:
            try:
                mw.shutdown()
            except Exception:
                pass

    def reload(self) -> Dict[str, Any]:
        """Reload HubConfig from disk, rebuild connectors and return health."""
        new_config = HubConfig.load(self.config.path)
        new_runtime = HubRuntime(
            new_config,
            approval_callback=self.policy.approval_callback,
            client=self.client,
        )
        old_agent = self.agent
        old_infos = self.mcp_infos
        old_lf = self.lingofuse_info
        old_triggers = self.triggers
        self.config = new_runtime.config
        self.secrets = new_runtime.secrets
        self.checkpoints = new_runtime.checkpoints
        self.policy = new_runtime.policy
        self.memory = new_runtime.memory
        self.plan = new_runtime.plan
        self.context = new_runtime.context
        self.registry = new_runtime.registry
        self.mcp_infos = new_runtime.mcp_infos
        self.lingofuse_info = new_runtime.lingofuse_info
        self.orchestrator = new_runtime.orchestrator
        self.triggers = new_runtime.triggers
        self.agent = None
        if old_triggers is not None:
            try:
                old_triggers.stop_scheduler()
            except Exception:
                pass
        self._shutdown_components(old_agent, old_infos, old_lf)
        return self.health()

    def list_tools(self) -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        for name, spec in sorted(self.registry.tools.items()):
            result.append({
                "name": name,
                "description": spec.description,
                "source": spec.source,
                "risk": spec.risk,
                "connector": spec.connector,
                "language": spec.language,
                "requires_approval": bool(spec.requires_approval),
            })
        return result

    def close(self) -> None:
        if self.triggers is not None:
            try:
                self.triggers.close()
            except Exception:
                pass
        self._shutdown_components(self.agent, self.mcp_infos, self.lingofuse_info)