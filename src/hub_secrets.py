#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Secret reference resolver for pasAgent hub configuration.

Secrets are never written into manifests or audit logs.  Configuration fields
may use ``env:NAME`` for an environment variable or ``file:path`` for a local
secret file whose first non-empty line is the secret value.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, Mapping, Optional


class SecretError(RuntimeError):
    """Raised when a configured secret reference cannot be resolved."""


class SecretResolver:
    """Resolve ``env:`` and ``file:`` secret references on demand."""

    def __init__(
        self,
        *,
        base_dir: Optional[Path] = None,
        environ: Optional[Mapping[str, str]] = None,
        allow_env: bool = True,
        allow_file: bool = True,
    ) -> None:
        self.base_dir = Path(base_dir).expanduser().resolve() if base_dir else Path.cwd()
        self.environ = dict(os.environ if environ is None else environ)
        self.allow_env = bool(allow_env)
        self.allow_file = bool(allow_file)

    @staticmethod
    def is_reference(value: Any) -> bool:
        if not isinstance(value, str):
            return False
        text = value.strip()
        return text.startswith("env:") or text.startswith("file:")

    @staticmethod
    def describe(value: Any) -> str:
        """Return a safe reference label that never contains a secret value."""
        if not isinstance(value, str):
            return "<inline>"
        text = value.strip()
        if text.startswith("env:"):
            return f"env:{text[4:].strip()}"
        if text.startswith("file:"):
            raw = text[5:].strip()
            name = Path(raw.replace("\\", "/")).name or "<file>"
            return f"file:{name}"
        return "<inline>"

    def resolve(self, value: Any, *, field: str = "secret") -> Any:
        if not isinstance(value, str):
            return value
        text = value.strip()
        if text.startswith("env:"):
            if not self.allow_env:
                raise SecretError(f"{field} 使用了被禁用的 env: 密钥引用")
            name = text[4:].strip()
            if not name:
                raise SecretError(f"{field} 的 env: 密钥引用缺少变量名")
            if name not in self.environ:
                raise SecretError(
                    f"{field} 引用的环境变量 {name} 未设置（引用：env:{name}）"
                )
            resolved = self.environ[name]
            if not resolved:
                raise SecretError(f"{field} 引用的环境变量 {name} 为空")
            return resolved
        if text.startswith("file:"):
            if not self.allow_file:
                raise SecretError(f"{field} 使用了被禁用的 file: 密钥引用")
            raw_path = text[5:].strip()
            if not raw_path:
                raise SecretError(f"{field} 的 file: 密钥引用缺少文件路径")
            path = Path(raw_path).expanduser()
            if not path.is_absolute():
                path = self.base_dir / path
            try:
                content = path.read_text(encoding="utf-8")
            except OSError as exc:
                raise SecretError(
                    f"{field} 引用的密钥文件不可读：{path.name}（{type(exc).__name__}）"
                ) from exc
            for line in content.splitlines():
                candidate = line.strip()
                if candidate:
                    return candidate
            raise SecretError(f"{field} 引用的密钥文件为空：{path.name}")
        return value

    def resolve_mapping(self, mapping: Any, *, field: str = "mapping") -> Dict[str, Any]:
        if not isinstance(mapping, Mapping):
            return {}
        result: Dict[str, Any] = {}
        for key, value in mapping.items():
            result[str(key)] = self.resolve(value, field=f"{field}.{key}")
        return result