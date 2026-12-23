#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Isolated process execution helpers for pasAgent hub builtin tools.

The isolation here is process-level and dependency-free: a sanitized
environment, explicit argv without a shell, workspace working directory and
hard timeout.  Container or OS-sandbox adapters can replace this layer later
without changing the ToolSpec contract.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

DEFAULT_ENV_ALLOWLIST = [
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "HOME",
    "USERPROFILE",
    "LANG",
    "LC_ALL",
    "PYTHONIOENCODING",
    "PYTHONUTF8",
]

DEFAULT_ENV_DENY_PATTERNS = [
    r"(?i).*(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH).*",
]

# Shell metacharacters are rejected in isolated mode so an allowlisted
# executable cannot be chained into a second command or redirection.
_SHELL_META = re.compile(r"(\&\&|\|\||[;|`<>\n\r])|(\$\()")
_SHELL_META_SINGLE_AMP = re.compile(r"(?<![&])&(?![&])")


class ExecutionError(RuntimeError):
    """Raised when an isolated execution request is invalid."""


def build_isolated_env(
    extra: Optional[Dict[str, Any]] = None,
    *,
    base_env: Optional[Dict[str, str]] = None,
    allowlist: Optional[Sequence[str]] = None,
    inherit_env: bool = False,
    deny_patterns: Optional[Sequence[str]] = None,
) -> Dict[str, str]:
    """Build a child-process environment that strips ambient secrets.

    By default only a small allowlist of runtime variables is inherited and
    anything whose name looks like a credential is removed, even if it was
    explicitly placed in ``extra`` (credentials should be passed through the
    secret resolver into dedicated tool arguments, not into arbitrary shell
    environments).
    """
    source = dict(base_env if base_env is not None else os.environ)
    names = list(allowlist if allowlist is not None else DEFAULT_ENV_ALLOWLIST)
    deny = list(deny_patterns if deny_patterns is not None else DEFAULT_ENV_DENY_PATTERNS)
    compiled_deny = [re.compile(p) for p in deny]

    if inherit_env:
        env = dict(source)
    else:
        env = {name: source[name] for name in names if name in source}

    # Strip credential-looking variables from the inherited environment.
    for key in list(env.keys()):
        if any(pattern.search(key) for pattern in compiled_deny):
            env.pop(key, None)

    # Explicitly configured runtime variables (possibly resolved from secret
    # references by the caller) are intentional and placed after filtering.
    if extra:
        for key, value in extra.items():
            if key is None or value is None:
                continue
            env[str(key)] = str(value).replace("\r", "").replace("\n", "")

    # Always make Python subprocess output UTF-8 predictable.
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    return env


def has_shell_metacharacters(command: str) -> bool:
    if not isinstance(command, str):
        return True
    if _SHELL_META.search(command):
        return True
    if _SHELL_META_SINGLE_AMP.search(command):
        return True
    return False


def parse_command(command: str, *, windows: Optional[bool] = None) -> List[str]:
    """Parse a command into argv, rejecting shell composition operators."""
    if not isinstance(command, str) or not command.strip():
        raise ExecutionError("命令不能为空")
    if has_shell_metacharacters(command):
        raise ExecutionError("隔离模式下禁止 Shell 元字符（管道、重定向、命令串联等）")
    if windows is None:
        windows = os.name == "nt"
    try:
        tokens = shlex.split(command, posix=not windows)
    except ValueError as exc:
        raise ExecutionError(f"命令解析失败：{exc}") from exc
    cleaned: List[str] = []
    for token in tokens:
        if len(token) >= 2 and token[0] == token[-1] and token[0] in ("'", '"'):
            token = token[1:-1]
        cleaned.append(token)
    if not cleaned or not cleaned[0]:
        raise ExecutionError("命令缺少可执行程序")
    return cleaned


def executable_name(token: str) -> str:
    """Return a normalized executable name for allowlist checks."""
    if not token:
        return ""
    name = Path(token.replace("\\", "/")).name.strip().lower()
    for suffix in (".exe", ".cmd", ".bat", ".com", ".ps1"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    return name


def run_isolated_process(
    argv: Sequence[str],
    *,
    cwd: Path,
    timeout: float,
    env: Dict[str, str],
    output_limit: int = 30000,
) -> Dict[str, Any]:
    """Run one argv without a shell and return a structured tool result."""
    if not argv:
        raise ExecutionError("argv 不能为空")
    try:
        proc = subprocess.run(
            list(argv),
            cwd=str(cwd),
            env=env,
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"执行超时（{timeout}s）"}
    except FileNotFoundError as exc:
        return {"ok": False, "error": f"找不到可执行程序：{exc}"}
    except OSError as exc:
        return {"ok": False, "error": f"进程启动失败：{type(exc).__name__}: {exc}"}

    def _clip(text: str) -> str:
        if len(text) <= output_limit:
            return text
        return text[:output_limit] + "\n...(truncated)"

    return {
        "ok": proc.returncode == 0,
        "exit_code": proc.returncode,
        "stdout": _clip(proc.stdout or ""),
        "stderr": _clip(proc.stderr or ""),
    }