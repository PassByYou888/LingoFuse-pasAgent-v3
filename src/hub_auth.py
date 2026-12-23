#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Token authentication and role checks for the pasAgent Hub Web console."""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

try:
    from hub_secrets import SecretError, SecretResolver
except ImportError:  # pragma: no cover - package import fallback
    from .hub_secrets import SecretError, SecretResolver  # type: ignore


ROLE_LEVELS = {"viewer": 1, "operator": 2, "admin": 3}
VALID_ROLES = tuple(ROLE_LEVELS.keys())


class AuthError(RuntimeError):
    """Authentication or authorization failure with an HTTP status hint."""

    def __init__(self, message: str, *, status: int = 401) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class AuthPrincipal:
    user: str
    role: str
    tenant: str
    anonymous: bool = False

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "user": self.user,
            "role": self.role,
            "tenant": self.tenant,
            "anonymous": self.anonymous,
        }


class HubAuthManager:
    """Resolve configured token references and authenticate bearer tokens."""

    def __init__(
        self,
        tokens: Sequence[Dict[str, Any]],
        *,
        resolver: SecretResolver,
        enabled: bool = True,
        default_tenant: str = "default",
    ) -> None:
        self.enabled = bool(enabled)
        self.default_tenant = default_tenant
        self._entries: List[Dict[str, Any]] = []
        if not self.enabled:
            return
        if not tokens:
            raise AuthError(
                "鉴权已启用但没有配置任何 deployment.auth.tokens；"
                "请在配置中增加 token，或在本地回环地址使用 --no-auth",
                status=500,
            )
        for index, raw in enumerate(tokens):
            if not isinstance(raw, dict):
                raise AuthError(f"deployment.auth.tokens[{index}] 必须是对象", status=500)
            if not raw.get("enabled", True):
                continue
            token_ref = raw.get("token")
            if not isinstance(token_ref, str) or not token_ref.strip():
                raise AuthError(
                    f"deployment.auth.tokens[{index}].token 不能为空", status=500
                )
            try:
                resolved = resolver.resolve(
                    token_ref.strip(),
                    field=f"deployment.auth.tokens[{index}].token",
                )
            except SecretError as exc:
                raise AuthError(
                    f"deployment.auth.tokens[{index}] token 解析失败：{exc}",
                    status=500,
                ) from exc
            if not resolved:
                raise AuthError(
                    f"deployment.auth.tokens[{index}] token 解析为空", status=500
                )
            user = str(raw.get("user") or f"user-{index + 1}").strip() or f"user-{index + 1}"
            role = str(raw.get("role") or "viewer").strip().lower()
            if role not in ROLE_LEVELS:
                raise AuthError(
                    f"deployment.auth.tokens[{index}].role 不支持：{role}；"
                    "可选 admin/operator/viewer",
                    status=500,
                )
            tenant = str(raw.get("tenant") or default_tenant).strip() or default_tenant
            self._entries.append({
                "token": resolved,
                "user": user,
                "role": role,
                "tenant": tenant,
            })

    def authenticate(self, token: Optional[str]) -> AuthPrincipal:
        if not self.enabled:
            return AuthPrincipal(
                user="anonymous",
                role="admin",
                tenant=self.default_tenant,
                anonymous=True,
            )
        if not token:
            raise AuthError("缺少访问令牌", status=401)
        for entry in self._entries:
            if hmac.compare_digest(str(token), str(entry["token"])):
                return AuthPrincipal(
                    user=str(entry["user"]),
                    role=str(entry["role"]),
                    tenant=str(entry["tenant"]),
                )
        raise AuthError("访问令牌无效", status=401)

    @staticmethod
    def require(principal: AuthPrincipal, minimum_role: str) -> None:
        needed = ROLE_LEVELS.get(minimum_role)
        if needed is None:
            raise AuthError(f"未知角色要求：{minimum_role}", status=500)
        actual = ROLE_LEVELS.get(principal.role, 0)
        if actual < needed:
            raise AuthError(
                f"当前角色 {principal.role} 无权执行该操作（需要 {minimum_role}）",
                status=403,
            )

    def public_summary(self) -> Dict[str, Any]:
        return {
            "enabled": self.enabled,
            "roles": list(VALID_ROLES),
            "token_count": len(self._entries),
            "default_tenant": self.default_tenant,
        }