#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Python-native tool registry for the pasAgent local agent core.

The registry is deliberately independent of LingoFuse at import time so the
local agent can run as a plain Python program against any OpenAI-compatible
local backend (LM Studio, llama.cpp server, vLLM, ...).  The optional MCP
bridge lazily imports ``language_middleware`` only when requested.
"""

from __future__ import annotations

import ast
import contextlib
import io
import fnmatch
import json
import math
import os
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from hub_execution import (
    ExecutionError,
    build_isolated_env,
    parse_command,
    run_isolated_process,
)

MAX_LIST_ENTRIES = 200
MAX_READ_FILE_BYTES = 2 * 1024 * 1024
MAX_READ_CHARS = 60_000
MAX_SEARCH_FILE_BYTES = 512 * 1024
MAX_SEARCH_RESULTS = 50
MAX_SEARCH_LINE_CHARS = 300
MAX_TOOL_OUTPUT_CHARS = 12_000
MAX_CALC_EXPONENT = 1000

SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
    ".idea",
    ".vscode",
    ".pytest_cache",
    ".mypy_cache",
}


class ToolError(RuntimeError):
    """Raised when a tool call is invalid or its action is blocked."""


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: Dict[str, Any]
    handler: Callable[[Dict[str, Any]], Any]
    source: str = "builtin"
    risk: str = "read"
    connector: str = "builtin"
    language: str = ""
    requires_approval: bool = False


def _json_schema(properties: Optional[Dict[str, Any]] = None,
                 required: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        "type": "object",
        "properties": properties or {},
        "required": required or [],
    }


def _truncate(text: str, limit: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "\n...(truncated)"


def resolve_workspace_path(
    workspace: Path,
    raw_path: str,
    *,
    allow_outside: bool = False,
) -> Path:
    """Resolve a user/model supplied path, confined to the workspace by default.

    ``allow_outside`` must only be enabled when an explicit policy has already
    authorized an outside-workspace operation (for example after a second
    confirmation for writes).
    """
    if not isinstance(raw_path, str) or not raw_path.strip():
        raw_path = "."
    candidate = Path(raw_path).expanduser()
    if not candidate.is_absolute():
        candidate = workspace / candidate
    resolved = candidate.resolve()
    workspace_resolved = workspace.resolve()
    try:
        resolved.relative_to(workspace_resolved)
    except ValueError as exc:
        if allow_outside:
            return resolved
        raise ToolError(
            f"路径超出工作区范围：{raw_path}（工作区：{workspace_resolved}）"
        ) from exc
    return resolved


def _relative_to_workspace(workspace: Path, path: Path) -> str:
    try:
        return str(path.resolve().relative_to(workspace.resolve())).replace("\\", "/")
    except ValueError:
        return str(path)


def _is_probably_binary(data: bytes) -> bool:
    return b"\x00" in data[:4096]


class ToolRegistry:
    """Registry of JSON-schema tools exposed to an OpenAI-compatible model."""

    def __init__(self, checkpoint_store: Any = None) -> None:
        self._tools: Dict[str, ToolSpec] = {}
        self.checkpoint_store = checkpoint_store

    @property
    def tools(self) -> Dict[str, ToolSpec]:
        return dict(self._tools)

    def names(self) -> List[str]:
        return list(self._tools.keys())

    def register(self, spec: ToolSpec) -> None:
        if not spec.name:
            raise ToolError("tool name is empty")
        self._tools[spec.name] = spec

    def openai_tools(self) -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        for name in sorted(self._tools):
            spec = self._tools[name]
            result.append({
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.parameters,
                },
            })
        return result

    def call(
        self,
        name: str,
        arguments: Dict[str, Any],
        *,
        policy: Any = None,
    ) -> Any:
        spec = self._tools.get(name)
        if spec is None:
            return {"ok": False, "error": f"未知工具：{name}"}
        if not isinstance(arguments, dict):
            return {"ok": False, "error": "工具参数必须是 JSON 对象"}
        if policy is not None:
            decision = policy.authorize_tool(spec, arguments)
            if not decision.allowed:
                return {
                    "ok": False,
                    "error": decision.reason,
                    "permission_action": decision.action,
                    "risk": decision.risk,
                }
        checkpoint_id: Optional[str] = None
        if (
            self.checkpoint_store is not None
            and spec.risk == "write"
            and name == "write_text_file"
        ):
            try:
                checkpoint_id = self.checkpoint_store.capture_write(name, arguments)
            except Exception as exc:
                return {
                    "ok": False,
                    "error": f"检查点创建失败，已拒绝写入：{type(exc).__name__}: {exc}",
                }
        try:
            result = spec.handler(arguments)
        except Exception as exc:
            error_result: Dict[str, Any] = {
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
            if checkpoint_id:
                error_result["checkpoint_id"] = checkpoint_id
                try:
                    self.checkpoint_store.mark_failed(checkpoint_id, str(exc))
                    restored = self.checkpoint_store.rollback(checkpoint_id)
                    error_result["rolled_back"] = bool(restored.get("ok"))
                except Exception:
                    error_result["rolled_back"] = False
            return error_result
        if checkpoint_id:
            if isinstance(result, dict):
                if result.get("ok", True):
                    try:
                        self.checkpoint_store.mark_applied(checkpoint_id, result)
                    except Exception:
                        pass
                else:
                    try:
                        self.checkpoint_store.mark_failed(
                            checkpoint_id, str(result.get("error") or "")
                        )
                        if getattr(self.checkpoint_store, "auto_restore_on_failure", True):
                            restored = self.checkpoint_store.rollback(checkpoint_id)
                            result["rolled_back"] = bool(restored.get("ok"))
                    except Exception:
                        pass
                result.setdefault("checkpoint_id", checkpoint_id)
            else:
                try:
                    self.checkpoint_store.mark_applied(checkpoint_id, result)
                except Exception:
                    pass
        if isinstance(result, dict):
            return result
        return {"ok": True, "result": result}


def register_builtin_tools(
    registry: ToolRegistry,
    workspace: Path,
    *,
    allow_write: bool = True,
    allow_python: bool = False,
    allow_shell: bool = False,
    allow_outside_write: bool = False,
    isolated_execution: bool = False,
    execution_env: Optional[Dict[str, str]] = None,
) -> None:
    """Register the default safe local tools.

    Read/list/search/time/calculate are always available.  Workspace-confined
    writes are enabled by default and can be disabled with ``allow_write=False``.
    Python execution and shell execution are opt-in for explicit trust.
    ``allow_outside_write`` must only be enabled together with a policy that
    requires a second confirmation for out-of-workspace writes.  When
    ``isolated_execution`` is true, child processes receive a sanitized
    environment and shell commands run as argv without a shell.
    """
    workspace = workspace.resolve()
    child_env = execution_env if execution_env is not None else build_isolated_env()

    def get_current_time(args: Dict[str, Any]) -> Dict[str, Any]:
        tz_name = str(args.get("timezone") or "").strip()
        if tz_name:
            fallback_offsets = {
                "UTC": 0,
                "Etc/UTC": 0,
                "Asia/Shanghai": 8,
                "Asia/Chongqing": 8,
                "Asia/Hong_Kong": 8,
                "Asia/Taipei": 8,
                "Asia/Singapore": 8,
                "Asia/Tokyo": 9,
                "Asia/Seoul": 9,
            }
            try:
                tz = ZoneInfo(tz_name)
            except ZoneInfoNotFoundError:
                if tz_name in fallback_offsets:
                    tz = timezone(timedelta(hours=fallback_offsets[tz_name]), name=tz_name)
                else:
                    raise ToolError(
                        f"未知时区或系统缺少 tzdata：{tz_name}；"
                        "可用不传 timezone 获取本机时间"
                    )
            now = datetime.now(tz)
            return {
                "ok": True,
                "time": now.isoformat(timespec="seconds"),
                "timezone": tz_name,
                "timestamp": now.timestamp(),
            }
        now = datetime.now().astimezone()
        return {
            "ok": True,
            "time": now.isoformat(timespec="seconds"),
            "timezone": now.tzname() or "local",
            "timestamp": now.timestamp(),
        }

    def list_directory(args: Dict[str, Any]) -> Dict[str, Any]:
        raw_path = str(args.get("path") or ".")
        recursive = bool(args.get("recursive", False))
        target = resolve_workspace_path(workspace, raw_path)
        if not target.exists():
            raise ToolError(f"目录不存在：{raw_path}")
        if not target.is_dir():
            raise ToolError(f"不是目录：{raw_path}")
        entries: List[Dict[str, Any]] = []
        truncated = False
        if recursive:
            for root, dirs, files in os.walk(target):
                dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
                for name in sorted(files) + sorted(dirs):
                    path = Path(root) / name
                    if path.is_dir() and path in [Path(root) / d for d in dirs]:
                        kind = "dir"
                    else:
                        kind = "dir" if path.is_dir() else "file"
                    rel = _relative_to_workspace(workspace, path)
                    item: Dict[str, Any] = {"name": rel, "type": kind}
                    if kind == "file":
                        try:
                            item["size"] = path.stat().st_size
                        except OSError:
                            item["size"] = None
                    entries.append(item)
                    if len(entries) >= MAX_LIST_ENTRIES:
                        truncated = True
                        break
                if truncated:
                    break
        else:
            for path in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
                rel = _relative_to_workspace(workspace, path)
                item = {"name": rel, "type": "dir" if path.is_dir() else "file"}
                if path.is_file():
                    try:
                        item["size"] = path.stat().st_size
                    except OSError:
                        item["size"] = None
                entries.append(item)
                if len(entries) >= MAX_LIST_ENTRIES:
                    truncated = True
                    break
        return {
            "ok": True,
            "path": _relative_to_workspace(workspace, target),
            "entries": entries,
            "truncated": truncated,
        }

    def read_text_file(args: Dict[str, Any]) -> Dict[str, Any]:
        raw_path = str(args.get("path") or "")
        target = resolve_workspace_path(workspace, raw_path)
        if not target.exists() or not target.is_file():
            raise ToolError(f"文件不存在：{raw_path}")
        size = target.stat().st_size
        if size > MAX_READ_FILE_BYTES:
            raise ToolError(f"文件过大（{size} B），上限 {MAX_READ_FILE_BYTES} B")
        data = target.read_bytes()
        if _is_probably_binary(data):
            raise ToolError("看起来是二进制文件，无法按文本读取")
        text = data.decode("utf-8", errors="replace")
        lines = text.splitlines()
        try:
            start_line = max(1, int(args.get("start_line", 1)))
        except (TypeError, ValueError):
            start_line = 1
        end_line_raw = args.get("end_line")
        if end_line_raw is None:
            end_line = len(lines)
        else:
            try:
                end_line = int(end_line_raw)
            except (TypeError, ValueError):
                end_line = len(lines)
            end_line = min(max(end_line, start_line), len(lines))
        max_chars = args.get("max_chars", 8000)
        try:
            max_chars = max(200, min(int(max_chars), MAX_READ_CHARS))
        except (TypeError, ValueError):
            max_chars = 8000
        selected = "\n".join(lines[start_line - 1:end_line])
        content = _truncate(selected, max_chars)
        return {
            "ok": True,
            "path": _relative_to_workspace(workspace, target),
            "size": size,
            "start_line": start_line,
            "end_line": end_line if end_line >= start_line else start_line,
            "total_lines": len(lines),
            "truncated": len(content) < len(selected) or (end_line < len(lines)),
            "content": content,
        }

    def write_text_file(args: Dict[str, Any]) -> Dict[str, Any]:
        if not allow_write:
            raise ToolError("写文件工具已禁用（当前为只读模式）")
        raw_path = str(args.get("path") or "").strip()
        if not raw_path:
            raise ToolError("path 不能为空")
        content = args.get("content")
        if not isinstance(content, str):
            raise ToolError("content 必须是字符串")
        append = bool(args.get("append", False))
        target = resolve_workspace_path(workspace, raw_path, allow_outside=allow_outside_write)
        if target.exists() and target.is_dir():
            raise ToolError(f"目标是目录，不能写入：{raw_path}")
        existed = target.exists()
        target.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if append else "w"
        with target.open(mode, encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        return {
            "ok": True,
            "path": _relative_to_workspace(workspace, target),
            "created": not existed,
            "appended": append,
            "bytes_written": len(content.encode("utf-8")),
        }

    def search_text(args: Dict[str, Any]) -> Dict[str, Any]:
        query = str(args.get("query") or "")
        if not query:
            raise ToolError("query 不能为空")
        raw_path = str(args.get("path") or ".")
        root = resolve_workspace_path(workspace, raw_path)
        if not root.exists():
            raise ToolError(f"路径不存在：{raw_path}")
        file_glob = str(args.get("file_glob") or "*")
        case_sensitive = bool(args.get("case_sensitive", False))
        try:
            max_results = max(1, min(int(args.get("max_results", 20)), MAX_SEARCH_RESULTS))
        except (TypeError, ValueError):
            max_results = 20
        needle = query if case_sensitive else query.lower()
        matches: List[Dict[str, Any]] = []
        truncated = False
        files_to_check: List[Path] = []
        if root.is_file():
            files_to_check = [root]
        else:
            for current, dirs, files in os.walk(root):
                dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
                for name in sorted(files):
                    path = Path(current) / name
                    if file_glob and not fnmatch.fnmatch(name, file_glob):
                        continue
                    files_to_check.append(path)
        for path in files_to_check:
            try:
                if path.stat().st_size > MAX_SEARCH_FILE_BYTES:
                    continue
                data = path.read_bytes()
            except OSError:
                continue
            if _is_probably_binary(data):
                continue
            text = data.decode("utf-8", errors="replace")
            for line_no, line in enumerate(text.splitlines(), 1):
                haystack = line if case_sensitive else line.lower()
                if needle in haystack:
                    matches.append({
                        "file": _relative_to_workspace(workspace, path),
                        "line": line_no,
                        "text": line[:MAX_SEARCH_LINE_CHARS],
                    })
                    if len(matches) >= max_results:
                        truncated = True
                        break
            if truncated:
                break
        return {
            "ok": True,
            "query": query,
            "matches": matches,
            "truncated": truncated,
        }

    def calculate(args: Dict[str, Any]) -> Dict[str, Any]:
        expression = args.get("expression")
        if not isinstance(expression, str) or not expression.strip():
            raise ToolError("expression 不能为空")
        result = _safe_eval_math(expression)
        return {"ok": True, "expression": expression, "result": result}

    def run_python(args: Dict[str, Any]) -> Dict[str, Any]:
        if not allow_python:
            raise ToolError("Python 执行工具未启用（需要 --allow-python）")
        code = args.get("code")
        if not isinstance(code, str) or not code.strip():
            raise ToolError("code 不能为空")
        try:
            timeout = max(1, min(int(args.get("timeout_sec", 30)), 120))
        except (TypeError, ValueError):
            timeout = 30
        try:
            if isolated_execution:
                proc = subprocess.run(
                    [sys.executable, "-I", "-c", code],
                    cwd=str(workspace),
                    env=child_env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                )
            else:
                proc = subprocess.run(
                    [sys.executable, "-I", "-c", code],
                    cwd=str(workspace),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                )
            return {
                "ok": proc.returncode == 0,
                "exit_code": proc.returncode,
                "stdout": _truncate(proc.stdout),
                "stderr": _truncate(proc.stderr),
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"Python 执行超时（{timeout}s）"}
        except OSError as exc:
            return {"ok": False, "error": f"Python 进程启动失败：{type(exc).__name__}: {exc}"}

    def run_command(args: Dict[str, Any]) -> Dict[str, Any]:
        if not allow_shell:
            raise ToolError("Shell 执行工具未启用（需要 --allow-shell）")
        command = args.get("command")
        if not isinstance(command, str) or not command.strip():
            raise ToolError("command 不能为空")
        try:
            timeout = max(1, min(int(args.get("timeout_sec", 30)), 120))
        except (TypeError, ValueError):
            timeout = 30
        if isolated_execution:
            try:
                argv = parse_command(command)
            except ExecutionError as exc:
                return {"ok": False, "error": str(exc)}
            return run_isolated_process(
                argv,
                cwd=workspace,
                timeout=timeout,
                env=child_env,
                output_limit=MAX_TOOL_OUTPUT_CHARS,
            )
        try:
            proc = subprocess.run(
                command,
                cwd=str(workspace),
                shell=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
            return {
                "ok": proc.returncode == 0,
                "exit_code": proc.returncode,
                "stdout": _truncate(proc.stdout),
                "stderr": _truncate(proc.stderr),
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"命令执行超时（{timeout}s）"}
        except OSError as exc:
            return {"ok": False, "error": f"命令进程启动失败：{type(exc).__name__}: {exc}"}

    registry.register(ToolSpec(
        name="get_current_time",
        description="获取当前本机时间；可传 IANA 时区名（如 Asia/Shanghai）。",
        parameters=_json_schema({
            "timezone": {"type": "string", "description": "可选 IANA 时区名"},
        }),
        handler=get_current_time,
    ))
    registry.register(ToolSpec(
        name="list_directory",
        description="列出工作区内目录内容；recursive=true 时递归列出（自动跳过 .git 等）。",
        parameters=_json_schema({
            "path": {"type": "string", "description": "相对工作区的目录路径，默认 ."},
            "recursive": {"type": "boolean", "description": "是否递归，默认 false"},
        }),
        handler=list_directory,
    ))
    registry.register(ToolSpec(
        name="read_text_file",
        description="读取工作区内的 UTF-8 文本文件，可按行号范围读取；大文件会截断。",
        parameters=_json_schema({
            "path": {"type": "string", "description": "相对工作区的文件路径"},
            "start_line": {"type": "integer", "description": "起始行，1 开始，默认 1"},
            "end_line": {"type": "integer", "description": "结束行，包含"},
            "max_chars": {"type": "integer", "description": "最多返回字符数，默认 8000"},
        }, ["path"]),
        handler=read_text_file,
    ))
    if allow_write:
        registry.register(ToolSpec(
            name="write_text_file",
            description="在工作区内写入 UTF-8 文本文件；可选追加模式；工作区外写入默认拒绝，显式开启并经二次确认后才允许。",
            parameters=_json_schema({
                "path": {"type": "string", "description": "相对工作区的文件路径"},
                "content": {"type": "string", "description": "写入内容"},
                "append": {"type": "boolean", "description": "是否追加，默认 false"},
            }, ["path", "content"]),
            handler=write_text_file,
            risk="write",
            connector="builtin",
            language="python",
        ))
    registry.register(ToolSpec(
        name="search_text",
        description="在工作区文本文件中搜索关键字，返回文件、行号与匹配行。",
        parameters=_json_schema({
            "query": {"type": "string", "description": "搜索关键字"},
            "path": {"type": "string", "description": "搜索起点，默认 ."},
            "file_glob": {"type": "string", "description": "文件名通配符，如 *.py"},
            "case_sensitive": {"type": "boolean", "description": "是否区分大小写"},
            "max_results": {"type": "integer", "description": "最多返回条数，默认 20"},
        }, ["query"]),
        handler=search_text,
    ))
    registry.register(ToolSpec(
        name="calculate",
        description="用安全数学表达式求值，例如 (123*45)+7 或 sqrt(2)。",
        parameters=_json_schema({
            "expression": {"type": "string", "description": "数学表达式"},
        }, ["expression"]),
        handler=calculate,
    ))
    if allow_python:
        registry.register(ToolSpec(
            name="run_python",
            description="在工作区以隔离 Python 子进程执行代码并返回 stdout/stderr（需显式开启）。",
            parameters=_json_schema({
                "code": {"type": "string", "description": "要执行的 Python 代码"},
                "timeout_sec": {"type": "integer", "description": "超时秒数，默认 30"},
            }, ["code"]),
            handler=run_python,
            risk="execute",
            connector="builtin",
            language="python",
            requires_approval=True,
        ))
    if allow_shell:
        registry.register(ToolSpec(
            name="run_command",
            description="在工作区执行 Shell/命令行并返回输出（需显式开启，慎用）。",
            parameters=_json_schema({
                "command": {"type": "string", "description": "命令行文本"},
                "timeout_sec": {"type": "integer", "description": "超时秒数，默认 30"},
            }, ["command"]),
            handler=run_command,
            risk="execute",
            connector="builtin",
            language="python",
            requires_approval=True,
        ))


@contextlib.contextmanager
def _silence_native_stdout():
    """Silence both Python prints and native DLL writes to stdout fd 1.

    LingoFuse native logs write directly to the C stdout handle, bypassing
    ``contextlib.redirect_stdout``.  Suppressing the fd keeps CLI ``--json``
    output parseable while the optional MCP bridge connects and runs tools.
    """
    try:
        sys.stdout.flush()
        fd = sys.stdout.fileno()
    except Exception:
        with contextlib.redirect_stdout(io.StringIO()):
            yield
        return
    saved_fd = os.dup(fd)
    devnull_fd = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(devnull_fd, fd)
        with contextlib.redirect_stdout(io.StringIO()):
            yield
    finally:
        try:
            sys.stdout.flush()
        except Exception:
            pass
        os.dup2(saved_fd, fd)
        os.close(saved_fd)
        os.close(devnull_fd)


def _permanently_silence_native_stdout() -> None:
    """Redirect fd 1 to devnull for process teardown.

    LingoFuse's native DLL prints a thread-exit line after Python has already
    emitted its final JSON.  Called by the CLI only after all user output has
    been flushed, this keeps machine-readable output parseable.
    """
    try:
        sys.stdout.flush()
    except Exception:
        pass
    try:
        fd = sys.stdout.fileno()
        devnull_fd = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull_fd, fd)
        os.close(devnull_fd)
    except Exception:
        pass


def add_mcp_tools(
    registry: ToolRegistry,
    *,
    endpoint: str = "ipc:agent",
    timeout_ms: int = 5000,
    reg_agent_app_name: str = "llm_proxy_agent",
    tool_provider_app: str = "agent_main_app",
    agent_main_api: str = "agent_main",
    agent_log_api: str = "agent_log",
    language: str = "pascal",
    connector: str = "",
    risk: str = "execute",
) -> Dict[str, Any]:
    """Attach existing LingoFuse/Pascal tools through LanguageMiddleware.

    Returns metadata about the middleware and registered tools.  The import is
    lazy so runs without ``--enable-mcp`` never require the LingoFuse runtime.
    """
    try:
        with _silence_native_stdout():
            from language_middleware import LanguageMiddleware
    except Exception as exc:  # pragma: no cover - depends on native runtime
        raise ToolError(f"无法加载 language_middleware：{exc}") from exc
    try:
        with _silence_native_stdout():
            mw = LanguageMiddleware.get_instance(
                endpoint=endpoint,
                timeout_ms=timeout_ms,
                reg_agent_app_name=reg_agent_app_name,
                tool_provider_app=tool_provider_app,
                agent_main_api=agent_main_api,
                agent_log_api=agent_log_api,
            )
            tools = mw.get_tools() or []
            connected = bool(mw.is_connected())
    except Exception as exc:
        raise ToolError(f"连接 LingoFuse MCP 工具提供者失败：{exc}") from exc
    registered: List[str] = []
    skipped: List[str] = []
    existing = set(registry.names())
    for item in tools:
        if not isinstance(item, dict):
            continue
        raw_name = str(item.get("name") or "").strip()
        if not raw_name:
            continue
        name = raw_name
        if name in existing:
            name = f"mcp_{raw_name}"
        if name in existing:
            skipped.append(raw_name)
            continue
        params = item.get("parameters")
        if not isinstance(params, dict) or not params:
            params = {"type": "object", "properties": {}, "required": []}
        elif "type" not in params:
            params = {"type": "object", **params}
        description = str(item.get("description") or "")
        description = f"[MCP/{language}] {description}".strip()

        def make_handler(raw: str):
            def handler(args: Dict[str, Any]) -> Any:
                with _silence_native_stdout():
                    result = mw.call_tool(raw, args)
                if isinstance(result, dict):
                    return result
                return {"ok": True, "result": result}
            return handler

        registry.register(ToolSpec(
            name=name,
            description=description,
            parameters=params,
            handler=make_handler(raw_name),
            source="mcp",
            risk=risk,
            connector=connector or f"lingofuse:{language}",
            language=language,
        ))
        existing.add(name)
        registered.append(name)
    return {
        "ok": bool(connected or registered),
        "connected": connected,
        "middleware": mw,
        "registered": registered,
        "skipped": skipped,
        "warning": "" if connected else (
            "未连接 LingoFuse/Pascal MCP 工具提供者，当前仅使用内置 Python 工具"
        ),
    }


def _safe_eval_math(expression: str) -> Any:
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise ToolError(f"表达式语法错误：{exc.msg}") from exc

    allowed_binops = {
        ast.Add: lambda a, b: a + b,
        ast.Sub: lambda a, b: a - b,
        ast.Mult: lambda a, b: a * b,
        ast.Div: lambda a, b: a / b,
        ast.FloorDiv: lambda a, b: a // b,
        ast.Mod: lambda a, b: a % b,
    }
    allowed_unary = {
        ast.UAdd: lambda a: +a,
        ast.USub: lambda a: -a,
    }
    allowed_funcs: Dict[str, Callable[..., Any]] = {
        "sqrt": math.sqrt,
        "sin": math.sin,
        "cos": math.cos,
        "tan": math.tan,
        "log": math.log,
        "log10": math.log10,
        "exp": math.exp,
        "fabs": math.fabs,
        "floor": math.floor,
        "ceil": math.ceil,
        "abs": abs,
        "round": round,
    }
    allowed_names = {
        "pi": math.pi,
        "e": math.e,
    }

    def eval_node(node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return eval_node(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise ToolError("只允许数字常量")
            return node.value
        if isinstance(node, ast.Name):
            if node.id in allowed_names:
                return allowed_names[node.id]
            raise ToolError(f"不支持的名称：{node.id}")
        if isinstance(node, ast.UnaryOp):
            op = allowed_unary.get(type(node.op))
            if op is None:
                raise ToolError("不支持的一元运算符")
            return op(eval_node(node.operand))
        if isinstance(node, ast.BinOp):
            left = eval_node(node.left)
            right = eval_node(node.right)
            if isinstance(node.op, ast.Pow):
                if abs(right) > MAX_CALC_EXPONENT:
                    raise ToolError("指数过大")
                return left ** right
            op = allowed_binops.get(type(node.op))
            if op is None:
                raise ToolError("不支持的运算符")
            return op(left, right)
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in allowed_funcs:
                raise ToolError("只允许调用内置数学函数")
            if node.keywords:
                raise ToolError("不支持关键字参数")
            args = [eval_node(arg) for arg in node.args]
            return allowed_funcs[node.func.id](*args)
        raise ToolError(f"表达式包含不允许的语法：{type(node).__name__}")

    value = eval_node(tree)
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        raise ToolError("计算结果不是有限数值")
    return value


def tool_result_to_text(result: Any, max_chars: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    if isinstance(result, str):
        text = result
    else:
        try:
            text = json.dumps(result, ensure_ascii=False, default=str)
        except Exception:
            text = repr(result)
    return _truncate(text, max_chars)