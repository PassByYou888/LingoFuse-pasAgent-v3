#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Permission policy and audit trail for pasAgent hub tool execution."""

from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from hub_contracts import RISK_LEVELS
from hub_execution import ExecutionError, executable_name, has_shell_metacharacters, parse_command

PERMISSION_MODES = ("readonly", "standard", "ask", "trusted")
COMMAND_MODES = ("denylist", "allowlist")
APPROVAL_ACTIONS = ("allow", "ask", "deny")

DEFAULT_DENY_COMMAND_PATTERNS = [
    r"(?i)\brm\s+-[a-z]*r[a-z]*f",
    r"(?i)\bformat(\.com)?\b",
    r"(?i)\bdel\s+/[a-z]*[sqf]",
    r"(?i)\bremove-item\b.*\b-recurse\b.*\b-force\b",
    r"(?i)\bshutdown\b",
    r"(?i)\breboot\b",
    r"(?i)\bmkfs\b",
    r"(?i)\bdd\s+if=",
    r"(?i)\breg\s+delete\b",
    r"(?i)\bdiskpart\b",
]


@dataclass
class PermissionDecision:
    allowed: bool
    action: str
    reason: str
    risk: str


def _safe_args_preview(arguments: Dict[str, Any], limit: int = 200) -> Dict[str, Any]:
    preview: Dict[str, Any] = {}
    if not isinstance(arguments, dict):
        return {"value": str(arguments)[:limit]}
    for key in ("path", "command", "query", "name", "url"):
        if key in arguments:
            preview[key] = str(arguments[key])[:limit]
    for key, value in arguments.items():
        if key in preview:
            continue
        if isinstance(value, str):
            preview[key] = f"<str:{len(value)}>"
        elif isinstance(value, (int, float, bool)) or value is None:
            preview[key] = value
        else:
            preview[key] = f"<{type(value).__name__}>"
    return preview


def _normalize_command_mode(value: Any) -> str:
    mode = str(value or "denylist").strip().lower()
    if mode in ("whitelist", "white", "allow"):
        mode = "allowlist"
    if mode in ("blacklist", "deny", "default"):
        mode = "denylist"
    if mode not in COMMAND_MODES:
        raise ValueError(
            f"未知命令策略：{mode}；可选 {', '.join(COMMAND_MODES)}"
        )
    return mode


def _normalize_path_text(value: Any) -> str:
    text = str(value or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    if len(text) > 1 and text.endswith("/"):
        text = text.rstrip("/")
    return text


class PermissionPolicy:
    """Classifies tools by risk and enforces an explicit permission mode."""

    def __init__(
        self,
        mode: str = "standard",
        *,
        audit_file: Optional[Path] = None,
        approval_callback: Optional[Callable[[str, str, Dict[str, Any]], bool]] = None,
        deny_patterns: Optional[List[str]] = None,
        allow_patterns: Optional[List[str]] = None,
        workspace: Optional[Path] = None,
        command_mode: str = "denylist",
        command_allowlist: Optional[List[str]] = None,
        allow_outside_workspace: bool = False,
        approval_rules: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        mode = (mode or "standard").lower()
        if mode not in PERMISSION_MODES:
            raise ValueError(
                f"未知权限模式：{mode}；可选 {', '.join(PERMISSION_MODES)}"
            )
        self.mode = mode
        self.audit_file = Path(audit_file).expanduser() if audit_file else None
        self.approval_callback = approval_callback
        self.workspace = Path(workspace).expanduser().resolve() if workspace else None
        self.deny_patterns = list(DEFAULT_DENY_COMMAND_PATTERNS)
        if deny_patterns:
            self.deny_patterns = [
                p for p in deny_patterns if isinstance(p, str) and p.strip()
            ]
        self.allow_patterns = [
            p for p in (allow_patterns or []) if isinstance(p, str) and p.strip()
        ]
        self._compiled_deny = [re.compile(p) for p in self.deny_patterns]
        self.command_mode = _normalize_command_mode(command_mode)
        self.command_allowlist = [
            str(item).strip() for item in (command_allowlist or []) if str(item).strip()
        ]
        self._allowlist_names = {
            executable_name(item) or item.lower() for item in self.command_allowlist
        }
        self.allow_outside_workspace = bool(allow_outside_workspace)
        self.approval_rules: List[Dict[str, Any]] = []
        for index, rule in enumerate(approval_rules or []):
            if not isinstance(rule, dict):
                raise ValueError(f"approval_rules[{index}] 必须是对象")
            action = str(rule.get("action") or "").strip().lower()
            if action not in APPROVAL_ACTIONS:
                raise ValueError(
                    f"approval_rules[{index}] action 必须是 allow/ask/deny 之一"
                )
            if not any(key in rule for key in ("tool", "risk", "path_prefix", "path_glob", "command_prefix", "command_glob")):
                raise ValueError(
                    f"approval_rules[{index}] 至少需要 tool/risk/path/command 条件之一"
                )
            self.approval_rules.append(dict(rule))

    def describe(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "audit_enabled": bool(self.audit_file),
            "deny_command_patterns": len(self.deny_patterns),
            "command_mode": self.command_mode,
            "command_allowlist": list(self.command_allowlist),
            "allow_outside_workspace": self.allow_outside_workspace,
            "approval_rules": [dict(rule) for rule in self.approval_rules],
            "approval_callback": self.approval_callback is not None,
        }

    def _is_command_denied(self, command: str) -> bool:
        if not command:
            return False
        for pattern in self.allow_patterns:
            if re.search(pattern, command):
                return False
        return any(regex.search(command) for regex in self._compiled_deny)

    def _check_command_allowlist(self, command: str) -> tuple[bool, str]:
        if not self.command_allowlist:
            return False, "命令白名单为空，当前策略默认拒绝所有 Shell 命令"
        if not command.strip():
            return False, "命令不能为空"
        if has_shell_metacharacters(command):
            return False, "命令包含 Shell 元字符（管道、重定向、命令串联等），命中隔离策略拒绝"
        try:
            tokens = parse_command(command)
        except ExecutionError as exc:
            return False, f"命令解析被拒绝：{exc}"
        name = executable_name(tokens[0])
        if not name:
            return False, "命令缺少可执行程序名"
        for allowed in self._allowlist_names:
            if allowed == name or fnmatch.fnmatch(name, allowed):
                return True, f"命令程序 {name} 在白名单内"
        return False, f"命令程序 {name} 不在白名单内（允许：{', '.join(self.command_allowlist)}）"

    def _resolve_maybe_relative(self, raw_path: str) -> Optional[Path]:
        if not raw_path:
            return None
        candidate = Path(raw_path).expanduser()
        if not candidate.is_absolute():
            if self.workspace is None:
                return None
            candidate = self.workspace / candidate
        try:
            return candidate.resolve()
        except OSError:
            return candidate

    def _path_outside_workspace(self, raw_path: str) -> bool:
        if self.workspace is None or not raw_path:
            return False
        resolved = self._resolve_maybe_relative(raw_path)
        if resolved is None:
            return False
        try:
            resolved.relative_to(self.workspace)
            return False
        except ValueError:
            return True

    def _rule_matches(
        self,
        rule: Dict[str, Any],
        spec: Any,
        risk: str,
        arguments: Dict[str, Any],
    ) -> bool:
        tool_pattern = rule.get("tool")
        if tool_pattern:
            patterns = tool_pattern if isinstance(tool_pattern, list) else [tool_pattern]
            tool_name = str(getattr(spec, "name", "") or "")
            if not any(fnmatch.fnmatch(tool_name, str(p)) for p in patterns if str(p)):
                return False

        rule_risk = rule.get("risk")
        if rule_risk:
            risks = rule_risk if isinstance(rule_risk, list) else [rule_risk]
            if risk not in [str(item).strip().lower() for item in risks]:
                return False

        path_prefix = rule.get("path_prefix")
        path_glob = rule.get("path_glob")
        if path_prefix or path_glob:
            raw_path = ""
            for key in ("path", "file", "target", "directory"):
                value = arguments.get(key)
                if isinstance(value, str) and value.strip():
                    raw_path = value.strip()
                    break
            if not raw_path:
                return False
            normalized = _normalize_path_text(raw_path)
            resolved = self._resolve_maybe_relative(raw_path)
            absolute = _normalize_path_text(str(resolved)) if resolved is not None else normalized
            if path_prefix:
                prefix = _normalize_path_text(path_prefix)
                if not prefix:
                    return False
                matched = False
                for candidate in (normalized, absolute):
                    if candidate == prefix or candidate.startswith(prefix.rstrip("/") + "/"):
                        matched = True
                        break
                if not matched:
                    return False
            if path_glob:
                globs = path_glob if isinstance(path_glob, list) else [path_glob]
                if not any(
                    fnmatch.fnmatch(normalized, str(pattern))
                    or fnmatch.fnmatch(absolute, str(pattern))
                    or fnmatch.fnmatch(Path(normalized).name, str(pattern))
                    for pattern in globs if str(pattern)
                ):
                    return False

        command_prefix = rule.get("command_prefix")
        command_glob = rule.get("command_glob")
        if command_prefix or command_glob:
            command = str(arguments.get("command") or "")
            if not command:
                return False
            if command_prefix and not command.startswith(str(command_prefix)):
                return False
            if command_glob:
                globs = command_glob if isinstance(command_glob, list) else [command_glob]
                if not any(fnmatch.fnmatch(command, str(p)) for p in globs if str(p)):
                    return False
        return True

    def _find_rule(
        self,
        spec: Any,
        risk: str,
        arguments: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        for rule in self.approval_rules:
            if self._rule_matches(rule, spec, risk, arguments):
                return rule
        return None

    def _ask(self, spec: Any, risk: str, arguments: Dict[str, Any]) -> PermissionDecision:
        if self.approval_callback is None:
            return PermissionDecision(
                allowed=False,
                action="deny",
                reason=f"工具 {spec.name}（风险：{risk}）需要人工审批，但当前没有审批回调",
                risk=risk,
            )
        try:
            approved = bool(self.approval_callback(spec.name, risk, arguments))
        except Exception as exc:
            return PermissionDecision(
                allowed=False,
                action="deny",
                reason=f"人工审批回调失败：{type(exc).__name__}: {exc}",
                risk=risk,
            )
        if approved:
            return PermissionDecision(True, "allow", "人工审批通过", risk)
        return PermissionDecision(False, "deny", "人工审批拒绝", risk)

    def authorize_tool(self, spec: Any, arguments: Dict[str, Any]) -> PermissionDecision:
        risk = getattr(spec, "risk", "read") or "read"
        if risk not in RISK_LEVELS:
            risk = "execute"
        decision = self._decide(spec, risk, arguments if isinstance(arguments, dict) else {})
        self._record(spec, arguments if isinstance(arguments, dict) else {}, decision)
        return decision

    def _decide(self, spec: Any, risk: str, arguments: Dict[str, Any]) -> PermissionDecision:
        rule = self._find_rule(spec, risk, arguments)
        if rule is not None and str(rule.get("action")).lower() == "deny":
            return PermissionDecision(
                False,
                "deny",
                f"命中细粒度审批规则拒绝：{json.dumps(rule, ensure_ascii=False)}",
                risk,
            )

        if risk == "read":
            if rule is not None and str(rule.get("action")).lower() == "ask":
                return self._ask(spec, risk, arguments)
            return PermissionDecision(True, "allow", "只读工具允许执行", risk)

        if self.mode == "readonly":
            return PermissionDecision(
                False, "deny", f"只读模式禁止 {risk} 工具：{spec.name}", risk
            )

        # Hard command safety applies in every mode, including trusted and
        # explicit allow rules; approval rules cannot bypass allowlist checks.
        if getattr(spec, "name", "") == "run_command":
            command = str(arguments.get("command") or "")
            if self._is_command_denied(command):
                return PermissionDecision(
                    False, "deny", "命令命中高危操作拒绝规则，已阻止执行", risk
                )
            if self.command_mode == "allowlist":
                allowed, reason = self._check_command_allowlist(command)
                if not allowed:
                    return PermissionDecision(False, "deny", reason, risk)

        # Writes outside the workspace are denied by default.  Enabling them
        # requires both explicit configuration and a second confirmation via
        # the approval callback; configuration alone is not enough.
        if risk == "write":
            raw_path = str(arguments.get("path") or "").strip()
            if raw_path and self._path_outside_workspace(raw_path):
                if not self.allow_outside_workspace:
                    return PermissionDecision(
                        False,
                        "deny",
                        "工作区外写入默认拒绝；请显式开启 security.allow_outside_workspace 并完成二次确认",
                        risk,
                    )
                decision = self._ask(spec, risk, arguments)
                if not decision.allowed:
                    return PermissionDecision(
                        False,
                        "deny",
                        "工作区外写入需要二次确认，当前确认未通过",
                        risk,
                    )
                return PermissionDecision(
                    True, "allow", "工作区外写入二次确认通过", risk
                )

        if rule is not None:
            action = str(rule.get("action")).lower()
            if action == "allow":
                return PermissionDecision(True, "allow", "命中细粒度审批规则允许", risk)
            if action == "ask":
                return self._ask(spec, risk, arguments)

        if self.mode == "trusted":
            return PermissionDecision(True, "allow", "完全信任模式允许执行", risk)
        if self.mode == "ask":
            return self._ask(spec, risk, arguments)

        # standard: allow registered read/write/execute tools, but tools that
        # explicitly require approval need a callback (or an allow rule above).
        if getattr(spec, "requires_approval", False):
            if self.approval_callback is not None:
                return self._ask(spec, risk, arguments)
            return PermissionDecision(
                False,
                "deny",
                f"工具 {spec.name} 需要显式审批；请在配置中使用审批回调、细粒度 allow 规则或 trusted 模式",
                risk,
            )
        return PermissionDecision(True, "allow", "标准模式允许执行", risk)

    def _record(
        self,
        spec: Any,
        arguments: Dict[str, Any],
        decision: PermissionDecision,
    ) -> None:
        if not self.audit_file:
            return
        event = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "tool": getattr(spec, "name", ""),
            "source": getattr(spec, "source", ""),
            "connector": getattr(spec, "connector", ""),
            "language": getattr(spec, "language", ""),
            "risk": decision.risk,
            "mode": self.mode,
            "action": decision.action,
            "allowed": decision.allowed,
            "reason": decision.reason,
            "args_preview": _safe_args_preview(arguments),
        }
        try:
            self.audit_file.parent.mkdir(parents=True, exist_ok=True)
            with self.audit_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        except OSError:
            # Audit failure must not crash a tool call; callers can inspect the
            # returned permission decision and runtime diagnostics.
            pass