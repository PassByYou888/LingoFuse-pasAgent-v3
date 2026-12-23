#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Configuration loader and capability manifest builder for pasAgent hub."""

from __future__ import annotations

import json
import os
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional

from hub_context import MemoryStore, PlanStore
from hub_contracts import CapabilityManifest, ConnectorDescriptor
from hub_checkpoint import CheckpointStore
from hub_orchestrator import validate_workflow
from hub_policy import PermissionPolicy
from hub_secrets import SecretResolver
from hub_triggers import TriggerError, validate_triggers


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

        security = data.get("security")
        if security is None:
            security = {}
        if not isinstance(security, dict):
            raise HubConfigError("security 必须是 JSON 对象")
        raw_command_mode = str(security.get("command_mode") or "allowlist").strip().lower()
        if raw_command_mode in ("whitelist", "white", "allow"):
            raw_command_mode = "allowlist"
        if raw_command_mode in ("blacklist", "deny", "default"):
            raw_command_mode = "denylist"
        if raw_command_mode not in ("denylist", "allowlist"):
            raise HubConfigError(
                f"security.command_mode 不支持：{raw_command_mode}；可选 allowlist/denylist"
            )
        raw_allowlist = security.get("command_allowlist") or []
        if not isinstance(raw_allowlist, list):
            raise HubConfigError("security.command_allowlist 必须是字符串数组")
        raw_rules = security.get("approval_rules") or []
        if not isinstance(raw_rules, list):
            raise HubConfigError("security.approval_rules 必须是数组")
        for index, rule in enumerate(raw_rules):
            if not isinstance(rule, dict):
                raise HubConfigError(f"security.approval_rules[{index}] 必须是对象")
            action = str(rule.get("action") or "").strip().lower()
            if action not in ("allow", "ask", "deny"):
                raise HubConfigError(
                    f"security.approval_rules[{index}].action 必须是 allow/ask/deny"
                )
            if not any(
                key in rule
                for key in (
                    "tool", "risk", "path_prefix", "path_glob",
                    "command_prefix", "command_glob",
                )
            ):
                raise HubConfigError(
                    f"security.approval_rules[{index}] 至少需要 tool/risk/path/command 条件之一"
                )
        checkpoints_raw = security.get("checkpoints")
        if checkpoints_raw is None:
            checkpoints_raw = {}
        if not isinstance(checkpoints_raw, dict):
            raise HubConfigError("security.checkpoints 必须是 JSON 对象")
        try:
            max_entries = max(1, int(checkpoints_raw.get("max_entries", 50)))
        except (TypeError, ValueError) as exc:
            raise HubConfigError("security.checkpoints.max_entries 必须是正整数") from exc
        self.checkpoints: Dict[str, Any] = {
            "enabled": bool(checkpoints_raw.get("enabled", True)),
            "max_entries": max_entries,
            "auto_restore_on_failure": bool(
                checkpoints_raw.get("auto_restore_on_failure", True)
            ),
        }
        self.checkpoint_dir = _resolve_path(
            self.workspace, checkpoints_raw.get("dir") or ".pasagent/checkpoints"
        )
        execution_raw = security.get("execution")
        if execution_raw is None:
            execution_raw = {}
        if not isinstance(execution_raw, dict):
            raise HubConfigError("security.execution 必须是 JSON 对象")
        env_allowlist = execution_raw.get("env_allowlist")
        if env_allowlist is not None and not isinstance(env_allowlist, list):
            raise HubConfigError("security.execution.env_allowlist 必须是字符串数组")
        env_deny_patterns = execution_raw.get("env_deny_patterns")
        if env_deny_patterns is not None and not isinstance(env_deny_patterns, list):
            raise HubConfigError("security.execution.env_deny_patterns 必须是字符串数组")
        extra_env = execution_raw.get("env") or {}
        if not isinstance(extra_env, dict):
            raise HubConfigError("security.execution.env 必须是对象")
        self.execution: Dict[str, Any] = {
            "isolation": bool(execution_raw.get("isolation", True)),
            "inherit_env": bool(execution_raw.get("inherit_env", False)),
            "env_allowlist": list(env_allowlist) if env_allowlist is not None else None,
            "env_deny_patterns": (
                list(env_deny_patterns) if env_deny_patterns is not None else None
            ),
            "env": dict(extra_env),
        }
        secrets_raw = security.get("secrets")
        if secrets_raw is None:
            secrets_raw = {}
        if not isinstance(secrets_raw, dict):
            raise HubConfigError("security.secrets 必须是 JSON 对象")
        self.allow_outside_workspace = bool(security.get("allow_outside_workspace", False))
        self.command_mode = raw_command_mode
        self.command_allowlist = [str(item).strip() for item in raw_allowlist if str(item).strip()]
        self.approval_rules = [dict(rule) for rule in raw_rules]
        self.secret_allow_env = bool(secrets_raw.get("allow_env", True))
        self.secret_allow_file = bool(secrets_raw.get("allow_file", True))
        self.security: Dict[str, Any] = {
            "allow_outside_workspace": self.allow_outside_workspace,
            "command_mode": self.command_mode,
            "command_allowlist": list(self.command_allowlist),
            "approval_rules": [dict(rule) for rule in self.approval_rules],
        }

        orchestration = data.get("orchestration")
        if orchestration is None:
            orchestration = {}
        if not isinstance(orchestration, dict):
            raise HubConfigError("orchestration 必须是 JSON 对象")
        self.orchestration_enabled = bool(orchestration.get("enabled", True))
        self.auto_start_triggers = bool(orchestration.get("auto_start_triggers", False))
        self.tasks_dir = _resolve_path(
            self.workspace, orchestration.get("tasks_dir") or ".pasagent/tasks"
        )
        self.orchestration_audit_file = _resolve_path(
            self.workspace, orchestration.get("audit_file") or ".pasagent/orchestration.jsonl"
        )
        self.trigger_state_file = _resolve_path(
            self.workspace, orchestration.get("trigger_state_file") or ".pasagent/triggers.json"
        )
        self.chat_sessions_dir = _resolve_path(
            self.workspace, orchestration.get("sessions_dir") or ".pasagent/sessions"
        )
        try:
            self.max_parallel_tasks = max(
                1, int(orchestration.get("max_parallel_tasks", 4))
            )
            self.max_parallel_nodes = max(
                1, int(orchestration.get("max_parallel_nodes", 4))
            )
        except (TypeError, ValueError) as exc:
            raise HubConfigError(
                "orchestration.max_parallel_tasks / max_parallel_nodes 必须是正整数"
            ) from exc
        subagents_raw = orchestration.get("subagents")
        if subagents_raw is None:
            subagents_raw = {}
        if not isinstance(subagents_raw, dict):
            raise HubConfigError("orchestration.subagents 必须是对象")
        self.subagents: Dict[str, Dict[str, Any]] = {}
        for agent_name, spec in subagents_raw.items():
            name = str(agent_name or "").strip()
            if not name:
                raise HubConfigError("orchestration.subagents 名称不能为空")
            if not isinstance(spec, dict):
                raise HubConfigError(f"子智能体 {name} 配置必须是对象")
            normalized_spec = dict(spec)
            if "tools" in normalized_spec:
                tools = normalized_spec["tools"]
                if not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
                    raise HubConfigError(f"子智能体 {name}.tools 必须是字符串数组")
                normalized_spec["tools"] = [t for t in tools if t.strip()]
            self.subagents[name] = normalized_spec
        workflows_raw = orchestration.get("workflows")
        if workflows_raw is None:
            workflows_raw = {}
        if not isinstance(workflows_raw, dict):
            raise HubConfigError("orchestration.workflows 必须是对象")
        self.workflows: Dict[str, Dict[str, Any]] = {}
        for workflow_name, definition in workflows_raw.items():
            name = str(workflow_name or "").strip()
            if not name:
                raise HubConfigError("orchestration.workflows 名称不能为空")
            try:
                validate_workflow(name, definition)
            except Exception as exc:
                raise HubConfigError(f"orchestration.workflows.{name} 无效：{exc}") from exc
            self.workflows[name] = dict(definition)
        try:
            self.triggers = validate_triggers(orchestration.get("triggers") or [])
        except TriggerError as exc:
            raise HubConfigError(f"orchestration.triggers 无效：{exc}") from exc
        for trigger in self.triggers:
            action = trigger.get("action") or {}
            workflow_name = action.get("workflow")
            if workflow_name and workflow_name not in self.workflows:
                raise HubConfigError(
                    f"触发器 {trigger['id']} 引用了未知工作流：{workflow_name}"
                )
        self.orchestration: Dict[str, Any] = {
            "enabled": self.orchestration_enabled,
            "auto_start_triggers": self.auto_start_triggers,
            "tasks_dir": str(self.tasks_dir),
            "audit_file": str(self.orchestration_audit_file),
            "trigger_state_file": str(self.trigger_state_file),
            "sessions_dir": str(self.chat_sessions_dir),
            "max_parallel_tasks": self.max_parallel_tasks,
            "max_parallel_nodes": self.max_parallel_nodes,
            "subagents": sorted(self.subagents.keys()),
            "workflows": sorted(self.workflows.keys()),
            "triggers": len(self.triggers),
        }

        deployment = data.get("deployment")
        if deployment is None:
            deployment = {}
        if not isinstance(deployment, dict):
            raise HubConfigError("deployment 必须是 JSON 对象")
        self.deployment_host = str(deployment.get("host") or "127.0.0.1").strip() or "127.0.0.1"
        try:
            self.deployment_port = int(deployment.get("port", 19200))
        except (TypeError, ValueError) as exc:
            raise HubConfigError("deployment.port 必须是整数") from exc
        if not (0 <= self.deployment_port <= 65535):
            raise HubConfigError("deployment.port 必须在 0-65535 之间")
        auth_raw = deployment.get("auth")
        if auth_raw is None:
            auth_raw = {}
        if not isinstance(auth_raw, dict):
            raise HubConfigError("deployment.auth 必须是 JSON 对象")
        self.deployment_auth_enabled = bool(auth_raw.get("enabled", True))
        tokens_raw = auth_raw.get("tokens")
        if tokens_raw is None:
            tokens_raw = []
        if not isinstance(tokens_raw, list):
            raise HubConfigError("deployment.auth.tokens 必须是数组")
        self.deployment_tokens: List[Dict[str, Any]] = []
        for index, raw_token in enumerate(tokens_raw):
            if not isinstance(raw_token, dict):
                raise HubConfigError(f"deployment.auth.tokens[{index}] 必须是对象")
            token_value = raw_token.get("token")
            if not isinstance(token_value, str) or not token_value.strip():
                raise HubConfigError(f"deployment.auth.tokens[{index}].token 不能为空")
            role = str(raw_token.get("role") or "viewer").strip().lower()
            if role not in ("admin", "operator", "viewer"):
                raise HubConfigError(
                    f"deployment.auth.tokens[{index}].role 必须是 admin/operator/viewer"
                )
            entry = dict(raw_token)
            entry["token"] = token_value.strip()
            entry["role"] = role
            entry["user"] = str(entry.get("user") or f"user-{index + 1}").strip()
            entry["tenant"] = str(entry.get("tenant") or "default").strip() or "default"
            entry["enabled"] = bool(entry.get("enabled", True))
            self.deployment_tokens.append(entry)
        tenants_raw = deployment.get("tenants")
        if tenants_raw is None:
            tenants_raw = {}
        if not isinstance(tenants_raw, dict):
            raise HubConfigError("deployment.tenants 必须是对象")
        self.deployment_tenants: Dict[str, Path] = {
            "default": self.path,
        }
        for tenant_name, tenant_value in tenants_raw.items():
            name = str(tenant_name or "").strip()
            if not name:
                raise HubConfigError("deployment.tenants 名称不能为空")
            if isinstance(tenant_value, dict):
                path_value = tenant_value.get("config") or tenant_value.get("config_path")
            else:
                path_value = tenant_value
            if not isinstance(path_value, str) or not path_value.strip():
                raise HubConfigError(f"deployment.tenants.{name} 缺少 config 路径")
            resolved_tenant = _resolve_path(self.base_dir, path_value)
            if resolved_tenant is None:
                raise HubConfigError(f"deployment.tenants.{name} 路径为空")
            self.deployment_tenants[name] = resolved_tenant
        for entry in self.deployment_tokens:
            if entry["enabled"] and entry["tenant"] not in self.deployment_tenants:
                raise HubConfigError(
                    f"deployment.auth token 引用了未知租户：{entry['tenant']}"
                )
        self.deployment: Dict[str, Any] = {
            "host": self.deployment_host,
            "port": self.deployment_port,
            "auth_enabled": self.deployment_auth_enabled,
            "tokens": len([t for t in self.deployment_tokens if t.get("enabled", True)]),
            "roles": ["admin", "operator", "viewer"],
            "tenants": sorted(self.deployment_tenants.keys()),
        }

        evaluation = data.get("evaluation")
        if evaluation is None:
            evaluation = {}
        if not isinstance(evaluation, dict):
            raise HubConfigError("evaluation 必须是 JSON 对象")
        self.evaluation_enabled = bool(evaluation.get("enabled", True))
        self.evaluation_trace_file = _resolve_path(
            self.workspace, evaluation.get("trace_file") or ".pasagent/traces.jsonl"
        )
        self.evaluation_report_dir = _resolve_path(
            self.workspace, evaluation.get("report_dir") or ".pasagent/reports"
        )
        self.evaluation_benchmark_file = _resolve_path(
            self.workspace, evaluation.get("benchmark_file") or "benchmarks/hub_smoke.json"
        )
        self.evaluation_pricing: Dict[str, Dict[str, float]] = {}
        raw_pricing = evaluation.get("pricing")
        if raw_pricing is None:
            raw_pricing = {}
        if not isinstance(raw_pricing, dict):
            raise HubConfigError("evaluation.pricing 必须是 JSON 对象")
        for price_key, entry in raw_pricing.items():
            if not isinstance(entry, dict):
                raise HubConfigError(f"evaluation.pricing.{price_key} 必须是 JSON 对象")
            prompt_rate = entry.get("prompt_per_1k", entry.get("input_per_1k", 0.0))
            completion_rate = entry.get("completion_per_1k", entry.get("output_per_1k", 0.0))
            try:
                prompt_value = max(0.0, float(prompt_rate or 0.0))
                completion_value = max(0.0, float(completion_rate or 0.0))
            except (TypeError, ValueError) as exc:
                raise HubConfigError(
                    f"evaluation.pricing.{price_key} 的价格必须是数字"
                ) from exc
            self.evaluation_pricing[str(price_key)] = {
                "prompt_per_1k": prompt_value,
                "completion_per_1k": completion_value,
            }
        raw_gate = evaluation.get("gate")
        if raw_gate is None:
            raw_gate = {}
        if not isinstance(raw_gate, dict):
            raise HubConfigError("evaluation.gate 必须是 JSON 对象")
        try:
            min_success_rate = float(raw_gate.get("min_success_rate", 1.0))
            max_failures = int(raw_gate.get("max_failures", 0))
            max_avg_duration_ms = float(raw_gate.get("max_avg_duration_ms", 0.0) or 0.0)
            max_cost_usd = float(raw_gate.get("max_cost_usd", 0.0) or 0.0)
        except (TypeError, ValueError) as exc:
            raise HubConfigError("evaluation.gate 阈值必须是数字") from exc
        if not 0.0 <= min_success_rate <= 1.0:
            raise HubConfigError("evaluation.gate.min_success_rate 必须在 0 到 1 之间")
        if max_failures < 0 or max_avg_duration_ms < 0 or max_cost_usd < 0:
            raise HubConfigError("evaluation.gate 阈值不能为负数")
        self.evaluation_gate: Dict[str, Any] = {
            "min_success_rate": min_success_rate,
            "max_failures": max_failures,
            "max_avg_duration_ms": max_avg_duration_ms,
            "max_cost_usd": max_cost_usd,
            "no_regressions": bool(raw_gate.get("no_regressions", True)),
        }
        self.evaluation: Dict[str, Any] = {
            "enabled": self.evaluation_enabled,
            "trace_file": str(self.evaluation_trace_file),
            "report_dir": str(self.evaluation_report_dir),
            "benchmark_file": str(self.evaluation_benchmark_file),
            "pricing_keys": sorted(self.evaluation_pricing.keys()),
            "gate": dict(self.evaluation_gate),
        }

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

    def policy_kwargs(self) -> Dict[str, Any]:
        """Return PermissionPolicy keyword arguments derived from config."""
        return {
            "audit_file": self.audit_file,
            "workspace": self.workspace,
            "command_mode": self.command_mode,
            "command_allowlist": list(self.command_allowlist),
            "allow_outside_workspace": self.allow_outside_workspace,
            "approval_rules": [dict(rule) for rule in self.approval_rules],
        }

    def build_checkpoint_store(self) -> Optional[CheckpointStore]:
        if not self.checkpoints.get("enabled", True) or self.checkpoint_dir is None:
            return None
        return CheckpointStore(
            self.checkpoint_dir,
            workspace=self.workspace,
            max_entries=int(self.checkpoints.get("max_entries") or 50),
            auto_restore_on_failure=bool(
                self.checkpoints.get("auto_restore_on_failure", True)
            ),
        )

    def build_secret_resolver(self) -> SecretResolver:
        return SecretResolver(
            base_dir=self.base_dir,
            allow_env=self.secret_allow_env,
            allow_file=self.secret_allow_file,
        )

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
        if self.allow_outside_workspace:
            warnings.append(
                "已开启工作区外写入；每次仍需审批回调做二次确认，无回调时默认拒绝"
            )
        if self.builtin.get("allow_shell") and self.command_mode == "allowlist" and not self.command_allowlist:
            warnings.append("Shell 已启用但命令白名单为空，所有 Shell 命令都会被拒绝")
        if not self.orchestration_enabled and any(t.get("enabled") for t in self.triggers):
            warnings.append("orchestration 已禁用，已启用的触发器不会运行")
        if self.deployment_auth_enabled and not any(
            t.get("enabled", True) for t in self.deployment_tokens
        ):
            warnings.append("deployment.auth 已启用但未配置启用中的 token，hub_server 将拒绝启动")
        host = self.deployment_host.lower()
        if host not in ("127.0.0.1", "localhost", "::1"):
            if not self.deployment_auth_enabled:
                issues.append("非回环地址部署必须启用 deployment.auth")
            else:
                warnings.append(
                    "部署在非回环地址时请使用反向代理终止 TLS 或限制可信网络访问"
                )
        api_key = self.agent.get("api_key")
        if SecretResolver.is_reference(api_key) and str(api_key).strip().startswith("env:"):
            env_name = str(api_key).strip()[4:].strip()
            if env_name and env_name not in os.environ:
                warnings.append(f"agent.api_key 引用的环境变量未设置：{env_name}")
        return {
            "ok": not issues,
            "issues": issues,
            "warnings": warnings,
            "workspace": str(self.workspace),
            "enabled_mcp_servers": len(enabled_servers),
            "lingofuse_enabled": self.lingofuse_enabled(),
            "orchestration_enabled": self.orchestration_enabled,
            "workflows": len(self.workflows),
            "triggers": len(self.triggers),
            "deployment_host": self.deployment_host,
            "deployment_port": self.deployment_port,
            "deployment_auth_enabled": self.deployment_auth_enabled,
            "deployment_tenants": sorted(self.deployment_tenants.keys()),
            "evaluation_enabled": self.evaluation_enabled,
            "benchmark_file": str(self.evaluation_benchmark_file),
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
            "command_mode": self.command_mode,
            "command_allowlist": list(self.command_allowlist),
            "allow_outside_workspace": self.allow_outside_workspace,
            "approval_rules": [dict(rule) for rule in self.approval_rules],
            "approval_callback": False,
        }
        original_key = self.agent.get("api_key")
        key_ref = SecretResolver.describe(original_key) if str(original_key or "").strip() else ""
        manifest = CapabilityManifest(
            workspace=str(self.workspace),
            connectors=connectors,
            permission=permission,
            model={
                "provider": str(self.agent.get("provider") or "local"),
                "model": str(self.agent.get("model") or ""),
                "api_key_ref": key_ref,
            },
            context={
                "rules": list(self.rules),
                "memory_enabled": bool(self.memory_file),
                "plan_enabled": bool(self.plan_file),
                "audit_enabled": bool(self.audit_file),
                "checkpoints_enabled": bool(self.checkpoints.get("enabled", True)),
                "checkpoint_max_entries": int(self.checkpoints.get("max_entries") or 50),
                "execution_isolation": bool(self.execution.get("isolation", True)),
            },
            orchestration={
                "enabled": self.orchestration_enabled,
                "auto_start_triggers": self.auto_start_triggers,
                "subagents": sorted(self.subagents.keys()),
                "workflows": sorted(self.workflows.keys()),
                "triggers": len(self.triggers),
                "max_parallel_tasks": self.max_parallel_tasks,
                "max_parallel_nodes": self.max_parallel_nodes,
                "audit_enabled": bool(self.orchestration_audit_file),
                "chat_sessions": True,
            },
            chat_sessions={
                "enabled": self.orchestration_enabled,
                "persistent": True,
                "api_prefix": "/api/sessions",
                "storage": "json",
                "streaming": "sse",
                "events_path": "/api/tasks/{task_id}/events",
            },
            deployment={
                "host": self.deployment_host,
                "port": self.deployment_port,
                "auth_enabled": self.deployment_auth_enabled,
                "token_count": len([
                    t for t in self.deployment_tokens if t.get("enabled", True)
                ]),
                "roles": ["admin", "operator", "viewer"],
                "tenants": sorted(self.deployment_tenants.keys()),
            },
            evaluation=dict(self.evaluation),
            mcp_server={
                "enabled": True,
                "transports": ["stdio", "http"],
                "http_path": "/mcp",
                "protocol_version": "2025-06-18",
                "supported_protocol_versions": [
                    "2025-06-18",
                    "2025-03-26",
                    "2024-11-05",
                ],
                "http_auth_enabled": self.deployment_auth_enabled,
                "policy_enforced": True,
                "tool_source": "HubRuntime.registry",
                "resources": True,
                "resource_templates": True,
                "prompts": True,
            },
        )
        return manifest.to_dict()

    def build_context_objects(self):
        memory = MemoryStore(self.memory_file) if self.memory_file else None
        plan = PlanStore(self.plan_file) if self.plan_file else None
        return memory, plan