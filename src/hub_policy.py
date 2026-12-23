#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Permission policy and audit trail for pasAgent hub tool execution."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from hub_contracts import RISK_LEVELS

PERMISSION_MODES = ("readonly", "standard", "ask", "trusted")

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

    def describe(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "audit_enabled": bool(self.audit_file),
            "deny_command_patterns": len(self.deny_patterns),
            "approval_callback": self.approval_callback is not None,
        }

    def _is_command_denied(self, command: str) -> bool:
        if not command:
            return False
        for pattern in self.allow_patterns:
            if re.search(pattern, command):
                return False
        return any(regex.search(command) for regex in self._compiled_deny)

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
        if risk == "read":
            return PermissionDecision(True, "allow", "只读工具允许执行", risk)
        if self.mode == "readonly":
            return PermissionDecision(
                False, "deny", f"只读模式禁止 {risk} 工具：{spec.name}", risk
            )
        if self.mode == "trusted":
            return PermissionDecision(True, "allow", "完全信任模式允许执行", risk)
        if self.mode == "ask":
            return self._ask(spec, risk, arguments)
        # standard: allow registered read/write/execute tools, but block known
        # destructive shell commands and tools that explicitly require approval.
        if getattr(spec, "name", "") == "run_command":
            command = str(arguments.get("command") or "")
            if self._is_command_denied(command):
                return PermissionDecision(
                    False, "deny", "命令命中高危操作拒绝规则，已阻止执行", risk
                )
        if getattr(spec, "requires_approval", False):
            if self.approval_callback is not None:
                return self._ask(spec, risk, arguments)
            return PermissionDecision(
                False,
                "deny",
                f"工具 {spec.name} 需要显式审批；请在配置中使用 trusted 模式或提供审批回调",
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