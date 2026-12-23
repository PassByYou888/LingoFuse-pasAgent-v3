#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pasAgent local Python agent core.

This module turns the Python side of pasAgent into a standalone local agent
runtime.  It runs the agent loop itself (not inside the model), talks to any
OpenAI-compatible local backend such as LM Studio, supports multimodal image
input, exposes Python tools, and can optionally attach existing LingoFuse /
Pascal tools through the MCP middleware.

Typical use:
    python src/local_agent.py --model qwen3-4b-instruct-2507
    python src/local_agent.py --prompt "计算 (123*45)+7 并解释" --json
    python src/local_agent.py --image screenshot.png --prompt "描述图片"
"""

from __future__ import annotations

import argparse
import base64
import http.client
import json
import logging
import mimetypes
import os
import shlex
import socket
import ssl
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

try:
    from agent_tools import (
        ToolError,
        _silence_native_stdout,
        _permanently_silence_native_stdout,
        ToolRegistry,
        add_mcp_tools,
        register_builtin_tools,
        tool_result_to_text,
    )
except ImportError:  # pragma: no cover - script execution fallback
    from .agent_tools import (  # type: ignore
        ToolError,
        _silence_native_stdout,
        _permanently_silence_native_stdout,
        ToolRegistry,
        add_mcp_tools,
        register_builtin_tools,
        tool_result_to_text,
    )

try:
    from providers import (
        Capabilities,
        ProviderConfigError,
        ResolvedProvider,
        count_image_parts,
        normalize_response_format,
        parse_response_format_arg,
        provider_env_status,
        resolve_provider,
        resolve_capabilities,
        validate_structured_content,
    )
except ImportError:  # pragma: no cover - package import fallback
    from .providers import (  # type: ignore
        Capabilities,
        ProviderConfigError,
        ResolvedProvider,
        count_image_parts,
        normalize_response_format,
        parse_response_format_arg,
        provider_env_status,
        resolve_provider,
        resolve_capabilities,
        validate_structured_content,
    )


VERSION = "0.2.0"

DEFAULT_BACKEND_URL = "http://127.0.0.1:1234/v1"
DEFAULT_API_KEY = "lm-studio"
DEFAULT_TIMEOUT = 300
DEFAULT_MAX_STEPS = 8
DEFAULT_MAX_TOOL_CALLS = 30
DEFAULT_MAX_TOOL_RESULT_CHARS = 12_000
DEFAULT_MAX_HISTORY_CHARS = 180_000
DEFAULT_IMAGE_DETAIL = "auto"
DEFAULT_IMAGE_MAX_BYTES = 20 * 1024 * 1024

SUPPORTED_IMAGE_SUFFIXES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

PROFILES: Dict[str, str] = {
    "general": (
        "你是 pasAgent 本地智能体核心，运行在用户的本地 Python 环境中。"
        "你可以进行多步推理并按需调用工具完成真实任务。"
        "默认使用中文回答；用户使用其他语言时跟随用户语言。"
    ),
    "coding": (
        "你是 pasAgent 本地编程智能体。擅长阅读代码、定位问题、修改文件、"
        "运行检查并验证结果。涉及文件改动时优先使用工作区工具，遵循最小改动原则；"
        "不要声称执行过未执行的检查或命令。默认使用中文回答。"
    ),
    "office": (
        "你是 pasAgent 本地办公智能体。擅长整理会议内容、文档、邮件、计划与"
        "结构化信息。需要读取或生成文本时使用可用工具，保持事实准确，默认使用中文回答。"
    ),
    "speech": (
        "你是 pasAgent 本地语音转写与中文润色智能体。熟悉普通话转写纠错、"
        "上下文专名校正、数字时间规范化与保守润色。不得编造用户没说过的事实，默认使用中文回答。"
    ),
    "vision": (
        "你是 pasAgent 本地多模态智能体。用户可能提供本地图片，请认真观察图片内容，"
        "结合用户问题回答；看不清的地方要明确说明，不得凭空猜造。默认使用中文回答。"
    ),
}

logger = logging.getLogger("local_agent")


class AgentError(RuntimeError):
    """User-facing agent error."""


class BackendError(AgentError):
    """Local model backend returned an error or could not be reached."""

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        retryable: Optional[bool] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


# ---------------------------------------------------------------------------
# OpenAI-compatible local backend client (standard library only)
# ---------------------------------------------------------------------------


class OpenAICompatibleClient:
    """Minimal streaming client for OpenAI-compatible local servers."""

    def __init__(
        self,
        base_url: str = DEFAULT_BACKEND_URL,
        api_key: str = DEFAULT_API_KEY,
        *,
        timeout: int = DEFAULT_TIMEOUT,
        auth_header: str = "Authorization",
        auth_scheme: str = "Bearer",
    ) -> None:
        parsed = urlparse(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise AgentError(f"无效的后端 URL：{base_url}")
        self.base_url = base_url.rstrip("/")
        self.parsed = parsed
        self.api_key = api_key or ""
        self.auth_header = auth_header or "Authorization"
        self.auth_scheme = auth_scheme or ""
        self.timeout = int(timeout)

    def _path(self, suffix: str) -> str:
        base_path = self.parsed.path.rstrip("/")
        if not base_path:
            base_path = ""
        return f"{base_path}{suffix}"

    def _headers(self, accept: str) -> Dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": accept,
        }
        if self.api_key:
            token = (
                f"{self.auth_scheme} {self.api_key}".strip()
                if self.auth_scheme else self.api_key
            )
            headers[self.auth_header] = token
        return headers

    def _connect(self, timeout: Optional[int] = None) -> http.client.HTTPConnection:
        timeout_val = int(timeout or self.timeout)
        if self.parsed.scheme == "https":
            context = ssl.create_default_context()
            return http.client.HTTPSConnection(
                self.parsed.hostname,
                self.parsed.port or 443,
                timeout=timeout_val,
                context=context,
            )
        return http.client.HTTPConnection(
            self.parsed.hostname,
            self.parsed.port or 80,
            timeout=timeout_val,
        )

    def list_model_records(self) -> List[Dict[str, Any]]:
        conn = self._connect(timeout=15)
        try:
            conn.request(
                "GET",
                self._path("/models"),
                headers=self._headers("application/json"),
            )
            resp = conn.getresponse()
            body = resp.read().decode("utf-8", errors="replace")
            if resp.status < 200 or resp.status >= 300:
                raise BackendError(
                    f"后端 /models 返回 HTTP {resp.status}：{body[:500]}"
                )
            try:
                payload = json.loads(body)
            except json.JSONDecodeError as exc:
                raise BackendError(f"后端 /models 返回非 JSON：{body[:300]}") from exc
            data = payload.get("data") if isinstance(payload, dict) else None
            records: List[Dict[str, Any]] = []
            if isinstance(data, list):
                for item in data:
                    if isinstance(item, dict) and isinstance(item.get("id"), str):
                        records.append(item)
            return records
        except (OSError, socket.timeout) as exc:
            raise BackendError(f"无法连接模型后端 {self.base_url}：{exc}") from exc
        finally:
            conn.close()

    def list_models(self) -> List[str]:
        records = self.list_model_records()
        models = [str(r.get("id")) for r in records if isinstance(r.get("id"), str)]
        return sorted(set(models))

    def _build_payload(
        self,
        model: str,
        messages: List[Dict[str, Any]],
        *,
        stream: bool,
        tools: Optional[List[Dict[str, Any]]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        tool_choice: Optional[str] = None,
        response_format: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": stream,
        }
        if tools:
            payload["tools"] = tools
            if tool_choice:
                payload["tool_choice"] = tool_choice
        if temperature is not None:
            payload["temperature"] = float(temperature)
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)
        if response_format:
            payload["response_format"] = response_format
        return payload

    def chat_completion(
        self,
        model: str,
        messages: List[Dict[str, Any]],
        *,
        tools: Optional[List[Dict[str, Any]]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        tool_choice: Optional[str] = None,
        response_format: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Non-streaming chat completion returning message/finish_reason/usage."""
        payload = self._build_payload(
            model,
            messages,
            stream=False,
            tools=tools,
            temperature=temperature,
            max_tokens=max_tokens,
            tool_choice=tool_choice,
            response_format=response_format,
        )
        raw_body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        conn = self._connect()
        try:
            conn.request(
                "POST",
                self._path("/chat/completions"),
                body=raw_body,
                headers=self._headers("application/json"),
            )
            resp = conn.getresponse()
            body = resp.read().decode("utf-8", errors="replace")
            if resp.status < 200 or resp.status >= 300:
                raise BackendError(
                    f"后端 /chat/completions 返回 HTTP {resp.status}：{body[:800]}",
                    status_code=resp.status,
                )
            try:
                parsed = json.loads(body)
            except json.JSONDecodeError as exc:
                raise BackendError(f"后端返回非 JSON：{body[:300]}", retryable=False) from exc
            if isinstance(parsed, dict) and parsed.get("error"):
                raise BackendError(
                    f"模型后端错误：{parsed.get('error')}",
                    retryable=False,
                )
            choices = parsed.get("choices") if isinstance(parsed, dict) else None
            if not isinstance(choices, list) or not choices:
                raise BackendError(
                    f"后端响应缺少 choices：{body[:300]}",
                    retryable=False,
                )
            choice = choices[0] if isinstance(choices[0], dict) else {}
            message = choice.get("message")
            if not isinstance(message, dict):
                message = {}
            return {
                "message": message,
                "finish_reason": choice.get("finish_reason") or "stop",
                "usage": parsed.get("usage") if isinstance(parsed, dict) else None,
            }
        except (OSError, socket.timeout) as exc:
            raise BackendError(f"连接模型后端失败：{exc}", status_code=0, retryable=True) from exc
        finally:
            conn.close()

    def stream_chat(
        self,
        model: str,
        messages: List[Dict[str, Any]],
        *,
        tools: Optional[List[Dict[str, Any]]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        tool_choice: Optional[str] = None,
        response_format: Optional[Dict[str, Any]] = None,
    ) -> Iterable[Dict[str, Any]]:
        payload = self._build_payload(
            model,
            messages,
            stream=True,
            tools=tools,
            temperature=temperature,
            max_tokens=max_tokens,
            tool_choice=tool_choice,
            response_format=response_format,
        )

        raw_body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        conn = self._connect()
        try:
            conn.request(
                "POST",
                self._path("/chat/completions"),
                body=raw_body,
                headers=self._headers("text/event-stream"),
            )
            resp = conn.getresponse()
            content_type = (resp.getheader("Content-Type") or "").lower()
            if resp.status < 200 or resp.status >= 300:
                body = resp.read().decode("utf-8", errors="replace")
                raise BackendError(
                    f"后端 /chat/completions 返回 HTTP {resp.status}：{body[:800]}",
                    status_code=resp.status,
                )

            if "text/event-stream" not in content_type:
                body = resp.read().decode("utf-8", errors="replace")
                yield from self._parse_non_stream_response(body)
                return

            tool_acc: Dict[int, Dict[str, Any]] = {}
            usage: Optional[Dict[str, Any]] = None
            while True:
                raw_line = resp.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or line.startswith(":") or line.startswith("event:"):
                    continue
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data:
                    continue
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    logger.debug("忽略无法解析的 SSE 行：%s", data[:200])
                    continue
                if isinstance(chunk, dict) and chunk.get("error"):
                    raise BackendError(f"模型后端错误：{chunk.get('error')}", retryable=False)
                if isinstance(chunk, dict) and isinstance(chunk.get("usage"), dict):
                    usage = chunk["usage"]
                choices = chunk.get("choices") if isinstance(chunk, dict) else None
                if not isinstance(choices, list) or not choices:
                    continue
                choice = choices[0]
                delta = choice.get("delta") if isinstance(choice, dict) else None
                if not isinstance(delta, dict):
                    delta = choice.get("message") if isinstance(choice, dict) else None
                if not isinstance(delta, dict):
                    continue
                reasoning = delta.get("reasoning_content")
                if reasoning is None:
                    reasoning = delta.get("reasoning")
                if isinstance(reasoning, str) and reasoning:
                    yield {"type": "reasoning", "text": reasoning}
                content = delta.get("content")
                if isinstance(content, str) and content:
                    yield {"type": "content", "text": content}
                for tc in delta.get("tool_calls") or []:
                    if isinstance(tc, dict):
                        _accumulate_tool_call(tool_acc, tc)
            if tool_acc:
                calls = [tool_acc[i] for i in sorted(tool_acc)]
                yield {"type": "tool_calls", "calls": calls}
            if usage is not None:
                yield {"type": "usage", "usage": usage}
        except (OSError, socket.timeout) as exc:
            raise BackendError(f"连接本地模型后端失败：{exc}", status_code=0, retryable=True) from exc
        finally:
            conn.close()

    def _parse_non_stream_response(self, body: str) -> Iterable[Dict[str, Any]]:
        try:
            payload = json.loads(body)
        except json.JSONDecodeError as exc:
            raise BackendError(f"后端返回非 JSON：{body[:300]}") from exc
        if isinstance(payload, dict) and payload.get("error"):
            raise BackendError(f"模型后端错误：{payload.get('error')}")
        choices = payload.get("choices") if isinstance(payload, dict) else None
        if not isinstance(choices, list) or not choices:
            raise BackendError(f"后端响应缺少 choices：{body[:300]}")
        message = choices[0].get("message") or {}
        reasoning = message.get("reasoning_content") or message.get("reasoning")
        if isinstance(reasoning, str) and reasoning:
            yield {"type": "reasoning", "text": reasoning}
        content = message.get("content")
        if isinstance(content, str) and content:
            yield {"type": "content", "text": content}
        calls = message.get("tool_calls")
        if isinstance(calls, list) and calls:
            yield {"type": "tool_calls", "calls": calls}
        usage = payload.get("usage") if isinstance(payload, dict) else None
        if isinstance(usage, dict):
            yield {"type": "usage", "usage": usage}


def _accumulate_tool_call(
    acc: Dict[int, Dict[str, Any]],
    fragment: Dict[str, Any],
) -> None:
    try:
        index = int(fragment.get("index", 0))
    except (TypeError, ValueError):
        index = 0
    entry = acc.setdefault(index, {
        "id": "",
        "type": "function",
        "function": {"name": "", "arguments": ""},
    })
    if fragment.get("id"):
        entry["id"] = str(fragment["id"])
    fn = fragment.get("function")
    if isinstance(fn, dict):
        name = fn.get("name")
        if isinstance(name, str) and name:
            if not entry["function"]["name"]:
                entry["function"]["name"] = name
            elif not entry["function"]["name"].endswith(name):
                entry["function"]["name"] += name
        arguments = fn.get("arguments")
        if isinstance(arguments, str):
            entry["function"]["arguments"] += arguments


# ---------------------------------------------------------------------------
# Multimodal image helpers and session state
# ---------------------------------------------------------------------------


def encode_image_data_url(
    workspace: Path,
    raw_path: str,
    *,
    max_bytes: int = DEFAULT_IMAGE_MAX_BYTES,
) -> str:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise AgentError("图片路径不能为空")
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = workspace / path
    path = path.resolve()
    if not path.exists() or not path.is_file():
        raise AgentError(f"图片文件不存在：{raw_path}")
    suffix = path.suffix.lower()
    mime = SUPPORTED_IMAGE_SUFFIXES.get(suffix)
    if mime is None:
        guessed, _ = mimetypes.guess_type(str(path))
        if guessed in ("image/png", "image/jpeg", "image/webp"):
            mime = guessed
        else:
            raise AgentError(
                f"不支持的图片格式：{suffix or '(无扩展名)'}，支持 png/jpg/jpeg/webp"
            )
    size = path.stat().st_size
    if size > max_bytes:
        raise AgentError(f"图片过大（{size} B），上限 {max_bytes} B")
    data = path.read_bytes()
    b64 = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{b64}"


def build_user_content(
    workspace: Path,
    text: str,
    image_paths: Optional[List[str]] = None,
    *,
    detail: str = DEFAULT_IMAGE_DETAIL,
) -> Any:
    images = [p for p in (image_paths or []) if p]
    if not images:
        return text
    parts: List[Dict[str, Any]] = []
    if text:
        parts.append({"type": "text", "text": text})
    for raw_path in images:
        url = encode_image_data_url(workspace, raw_path)
        image_url: Dict[str, Any] = {"url": url}
        if detail:
            image_url["detail"] = detail
        parts.append({"type": "image_url", "image_url": image_url})
    return parts


def _message_chars(messages: List[Dict[str, Any]]) -> int:
    try:
        return len(json.dumps(messages, ensure_ascii=False, default=str))
    except Exception:
        return sum(len(str(m)) for m in messages)


def _strip_images_for_storage(content: Any) -> Any:
    if not isinstance(content, list):
        return content
    stripped: List[Any] = []
    for part in content:
        if not isinstance(part, dict):
            stripped.append(part)
            continue
        if part.get("type") == "image_url":
            stripped.append({"type": "text", "text": "[image omitted from saved session]"})
        else:
            stripped.append(part)
    return stripped


class AgentSession:
    """In-memory multi-turn message state with optional JSON persistence."""

    def __init__(self, messages: Optional[List[Dict[str, Any]]] = None) -> None:
        self.messages: List[Dict[str, Any]] = list(messages or [])

    def clear(self) -> None:
        self.messages.clear()

    def add_user(self, content: Any) -> None:
        self.messages.append({"role": "user", "content": content})

    def add_assistant(
        self,
        content: Optional[str],
        tool_calls: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        message: Dict[str, Any] = {"role": "assistant", "content": content}
        if tool_calls:
            message["tool_calls"] = tool_calls
        self.messages.append(message)

    def add_tool_result(self, tool_call_id: str, name: str, content: str) -> None:
        self.messages.append({
            "role": "tool",
            "tool_call_id": tool_call_id,
            "name": name,
            "content": content,
        })

    def trim(self, max_chars: int) -> None:
        if max_chars <= 0:
            return
        while len(self.messages) > 2 and _message_chars(self.messages) > max_chars:
            # Keep a valid tool-call sequence: drop oldest non-system message.
            self.messages.pop(0)

    def to_dict(
        self,
        *,
        model: str = "",
        profile: str = "",
        persist_images: bool = False,
    ) -> Dict[str, Any]:
        messages = self.messages if persist_images else [
            {**m, "content": _strip_images_for_storage(m.get("content"))}
            for m in self.messages
        ]
        return {
            "version": 1,
            "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "model": model,
            "profile": profile,
            "messages": messages,
        }

    def save(
        self,
        path: Path,
        *,
        model: str = "",
        profile: str = "",
        persist_images: bool = False,
    ) -> None:
        path = path.expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(
                self.to_dict(
                    model=model,
                    profile=profile,
                    persist_images=persist_images,
                ),
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path) -> "AgentSession":
        data = json.loads(path.expanduser().read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
            raise AgentError(f"会话文件格式无效：{path}")
        return cls(data["messages"])


# ---------------------------------------------------------------------------
# Agent configuration and runner
# ---------------------------------------------------------------------------


@dataclass
class AgentConfig:
    backend_url: str = ""
    model: str = ""
    api_key: str = ""
    provider: str = "local"
    vision_override: Optional[bool] = None
    timeout: int = DEFAULT_TIMEOUT
    profile: str = "general"
    system_prompt: str = ""
    workspace: str = "."
    enable_tools: bool = True
    read_only: bool = False
    allow_python: bool = False
    allow_shell: bool = False
    enable_mcp: bool = False
    mcp_mode: str = "off"
    mcp_endpoint: str = "ipc:agent"
    mcp_timeout_ms: int = 5000
    mcp_reg_agent_app: str = "local_agent"
    mcp_tool_provider_app: str = "agent_main_app"
    mcp_agent_main_api: str = "agent_main"
    mcp_agent_log_api: str = "agent_log"
    max_steps: int = DEFAULT_MAX_STEPS
    max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS
    max_tool_result_chars: int = DEFAULT_MAX_TOOL_RESULT_CHARS
    max_history_chars: int = DEFAULT_MAX_HISTORY_CHARS
    parallel_tool_calls: bool = False
    max_parallel_tool_calls: int = 4
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    response_format: Optional[Dict[str, Any]] = None
    image_detail: str = DEFAULT_IMAGE_DETAIL
    session_file: str = ""
    persist_images: bool = False
    trace_file: str = ""
    json_output: bool = False
    show_thinking: bool = False


def _accumulate_usage(total: Dict[str, int], usage: Any) -> None:
    """Add one model call's token usage into an aggregate counter."""
    if not isinstance(usage, dict):
        return
    prompt = usage.get("prompt_tokens", usage.get("input_tokens", 0))
    completion = usage.get("completion_tokens", usage.get("output_tokens", 0))
    try:
        prompt_int = max(0, int(prompt or 0))
        completion_int = max(0, int(completion or 0))
        total_int = int(usage.get("total_tokens") or 0)
    except (TypeError, ValueError):
        return
    if total_int <= 0:
        total_int = prompt_int + completion_int
    total["prompt_tokens"] = int(total.get("prompt_tokens") or 0) + prompt_int
    total["completion_tokens"] = int(total.get("completion_tokens") or 0) + completion_int
    total["total_tokens"] = int(total.get("total_tokens") or 0) + total_int


@dataclass
class AgentResult:
    ok: bool
    answer: str
    model: str
    provider: str = ""
    steps: int = 0
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    error: str = ""
    structured_ok: Optional[bool] = None
    structured_error: str = ""
    capabilities: Optional[Dict[str, Any]] = None
    usage: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "ok": self.ok,
            "answer": self.answer,
            "model": self.model,
            "provider": self.provider,
            "steps": self.steps,
            "tool_calls": self.tool_calls,
            "error": self.error,
        }
        if self.structured_ok is not None:
            out["structured_ok"] = self.structured_ok
        if self.structured_error:
            out["structured_error"] = self.structured_error
        if self.capabilities:
            out["capabilities"] = self.capabilities
        if self.usage:
            out["usage"] = dict(self.usage)
        return out


def build_system_prompt(config: AgentConfig, workspace: Path) -> str:
    profile_text = PROFILES.get(config.profile, PROFILES["general"])
    lines = [
        profile_text.strip(),
        f"当前工作区：{workspace}",
        "你可以使用工具读取、搜索、写入工作区文件、获取时间、计算表达式等；"
        "仅在确实需要时调用工具，调用前先理解参数，工具返回后基于真实结果回答。",
        "不要编造工具执行结果；工具报错时如实说明原因。",
        "涉及文件写入时只能写工作区内的路径；不要绕过工具安全限制。",
    ]
    if config.profile == "vision":
        lines.append("用户消息中的图片是本地图片附件，请先观察再回答。")
    if not config.enable_tools:
        lines.append("当前工具已关闭，请只基于对话内容回答，不要声称调用过工具。")
    elif config.enable_mcp:
        lines.append("除内置 Python 工具外，还挂载了 MCP/Pascal 工具，按工具名称与 schema 调用。")
    if config.system_prompt.strip():
        lines.append("\n[用户附加系统指令]\n" + config.system_prompt.strip())
    return "\n".join(lines)


class LocalAgent:
    """Run a local multi-step agent loop over an OpenAI-compatible backend."""

    def __init__(
        self,
        config: AgentConfig,
        *,
        client: Optional[OpenAICompatibleClient] = None,
        registry: Optional[ToolRegistry] = None,
        session: Optional[AgentSession] = None,
        policy: Optional[Any] = None,
        context: Optional[Any] = None,
    ) -> None:
        self.config = config
        self.policy = policy
        self.context = context
        self.workspace = Path(config.workspace).expanduser().resolve()
        if not self.workspace.exists() or not self.workspace.is_dir():
            raise AgentError(f"工作区不存在或不是目录：{config.workspace}")

        try:
            resolved = resolve_provider(
                config.provider,
                base_url=config.backend_url or None,
                api_key=config.api_key or None,
                model=config.model or None,
                require_api_key=(client is None),
            )
        except ProviderConfigError as exc:
            raise AgentError(str(exc)) from exc
        self.provider: ResolvedProvider = resolved
        self.provider_name = resolved.name
        self.backend_url = resolved.base_url
        self.api_key = resolved.api_key
        self.model = resolved.model or config.model or ""
        self.capabilities: Capabilities = resolve_capabilities(
            resolved.name,
            self.model,
            vision_override=config.vision_override,
            tools_override=bool(config.enable_tools),
        )
        self.client = client or OpenAICompatibleClient(
            resolved.base_url,
            resolved.api_key,
            timeout=config.timeout,
        )
        self.system_prompt = build_system_prompt(config, self.workspace)
        self.registry = registry if registry is not None else ToolRegistry()
        self.mcp_mode = (config.mcp_mode or ("on" if config.enable_mcp else "off")).lower()
        if self.mcp_mode not in ("auto", "on", "off"):
            raise AgentError(f"无效 mcp_mode：{self.mcp_mode}；可选 auto/on/off")
        self.mcp_info: Optional[Dict[str, Any]] = None
        if config.enable_tools and registry is None:
            register_builtin_tools(
                self.registry,
                self.workspace,
                allow_write=not config.read_only,
                allow_python=config.allow_python,
                allow_shell=config.allow_shell,
            )
            if self.mcp_mode != "off":
                mcp_timeout = config.mcp_timeout_ms
                if self.mcp_mode == "auto":
                    mcp_timeout = min(mcp_timeout, 1500)
                try:
                    self.mcp_info = add_mcp_tools(
                        self.registry,
                        endpoint=config.mcp_endpoint,
                        timeout_ms=mcp_timeout,
                        reg_agent_app_name=config.mcp_reg_agent_app,
                        tool_provider_app=config.mcp_tool_provider_app,
                        agent_main_api=config.mcp_agent_main_api,
                        agent_log_api=config.mcp_agent_log_api,
                    )
                except Exception as exc:
                    self.mcp_info = {
                        "ok": False,
                        "connected": False,
                        "middleware": None,
                        "registered": [],
                        "skipped": [],
                        "warning": f"未连接 MCP 工具提供者：{exc}",
                    }
        self.session_file = Path(config.session_file).expanduser() if config.session_file else None
        if session is not None:
            self.session = session
        elif self.session_file and self.session_file.exists():
            self.session = AgentSession.load(self.session_file)
        else:
            self.session = AgentSession()
        self._event_callback: Optional[Callable[[Dict[str, Any]], None]] = None

    def refresh_capabilities(
        self,
        *,
        model_records: Optional[List[Dict[str, Any]]] = None,
    ) -> Capabilities:
        self.capabilities = resolve_capabilities(
            self.provider_name,
            self.model,
            model_records=model_records,
            vision_override=self.config.vision_override,
            tools_override=bool(self.config.enable_tools),
        )
        return self.capabilities

    def resolve_model(self) -> str:
        if self.model:
            return self.model
        records: List[Dict[str, Any]] = []
        if hasattr(self.client, "list_model_records"):
            records = self.client.list_model_records()  # type: ignore[attr-defined]
            models = [str(r.get("id")) for r in records if isinstance(r.get("id"), str)]
        else:
            models = self.client.list_models()
        candidates = [
            m for m in models
            if "embed" not in m.lower()
            and "rerank" not in m.lower()
            and "whisper" not in m.lower()
            and "asr" not in m.lower()
        ]
        if not candidates:
            raise BackendError(
                "后端没有可用对话模型；请先加载模型，或通过 --model 显式指定。"
            )
        self.model = candidates[0]
        self.refresh_capabilities(model_records=records)
        return self.model

    def _structured_fields(self, answer: str) -> Tuple[Optional[bool], str]:
        if not self.config.response_format:
            return None, ""
        ok, _parsed, error = validate_structured_content(answer, self.config.response_format)
        return ok, error

    def _make_result(
        self,
        *,
        ok: bool,
        answer: str,
        steps: int,
        tool_records: List[Dict[str, Any]],
        error: str = "",
        structured_ok: Optional[bool] = None,
        structured_error: str = "",
        usage: Optional[Dict[str, Any]] = None,
    ) -> AgentResult:
        return AgentResult(
            ok=ok,
            answer=answer,
            model=self.model,
            provider=self.provider_name,
            steps=steps,
            tool_calls=tool_records,
            error=error,
            structured_ok=structured_ok,
            structured_error=structured_error,
            capabilities=self.capabilities.to_dict(),
            usage=dict(usage or {}),
        )

    def tool_descriptions(self) -> List[Dict[str, str]]:
        return [
            {
                "name": spec.name,
                "source": spec.source,
                "description": spec.description,
            }
            for spec in self.registry.tools.values()
        ]

    def _save_session(self) -> None:
        if not self.session_file:
            return
        self.session.save(
            self.session_file,
            model=self.model,
            profile=self.config.profile,
            persist_images=self.config.persist_images,
        )

    def _emit(self, event: Dict[str, Any]) -> None:
        if self._event_callback:
            self._event_callback(event)

    def run_turn(
        self,
        user_text: str,
        image_paths: Optional[List[str]] = None,
        *,
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> AgentResult:
        self._event_callback = on_event
        self._emit({"type": "turn_start"})
        self.resolve_model()
        images = [p for p in (image_paths or []) if p]
        if images and self.capabilities.vision is False:
            message = (
                f"当前 provider={self.provider_name} / model={self.model or '(auto)'} "
                "不支持图片多模态输入。"
                "请改用支持视觉的 provider/model（例如 openai 或 local 视觉模型），"
                "或使用 --vision 显式覆盖能力判断。"
            )
            result = self._make_result(
                ok=False,
                answer="",
                steps=0,
                tool_records=[],
                error=message,
            )
            self._emit({"type": "error", "message": message})
            return result
        try:
            content = build_user_content(
                self.workspace,
                user_text,
                image_paths,
                detail=self.config.image_detail,
            )
        except Exception as exc:
            result = self._make_result(
                ok=False,
                answer="",
                steps=0,
                tool_records=[],
                error=str(exc),
            )
            self._emit({"type": "error", "message": str(exc)})
            return result

        self.session.add_user(content)
        tool_records: List[Dict[str, Any]] = []
        total_tool_calls = 0
        final_answer = ""
        last_error = ""
        steps = 0
        max_steps = max(1, int(self.config.max_steps))
        usage_totals: Dict[str, int] = {}

        for step_idx in range(max_steps):
            steps = step_idx + 1
            is_last_step = step_idx == max_steps - 1
            if cancel_event is not None and cancel_event.is_set():
                last_error = "任务已取消"
                break
            if self.context is not None:
                system_prompt = self.context.build_system_prompt(
                    self.system_prompt, user_text
                )
                messages = self.context.build_messages(
                    system_prompt,
                    self.session.messages,
                    self.config.max_history_chars,
                )
            else:
                self.session.trim(self.config.max_history_chars)
                messages = [
                    {"role": "system", "content": self.system_prompt},
                    *self.session.messages,
                ]
            effective_messages = messages
            effective_response_format: Optional[Dict[str, Any]] = None
            if self.config.response_format:
                try:
                    effective_response_format, effective_messages = normalize_response_format(
                        self.provider_name,
                        self.config.response_format,
                        messages,
                        supports_json_schema=self.capabilities.json_schema,
                    )
                except ProviderConfigError as exc:
                    last_error = str(exc)
                    self._emit({"type": "error", "message": last_error})
                    break
            tools = (
                self.registry.openai_tools()
                if self.config.enable_tools and self.registry.names() and not is_last_step
                else None
            )
            self._emit({
                "type": "stage",
                "step": steps,
                "max_steps": max_steps,
                "tools": bool(tools),
                "provider": self.provider_name,
                "model": self.model,
                "response_format": bool(effective_response_format),
            })
            content_parts: List[str] = []
            reasoning_parts: List[str] = []
            calls: List[Dict[str, Any]] = []
            try:
                for event in self.client.stream_chat(
                    self.model,
                    effective_messages,
                    tools=tools,
                    tool_choice="auto" if tools else None,
                    temperature=self.config.temperature,
                    max_tokens=self.config.max_tokens,
                    response_format=effective_response_format,
                ):
                    etype = event.get("type")
                    if etype == "content":
                        text = str(event.get("text") or "")
                        content_parts.append(text)
                        self._emit({"type": "content", "text": text})
                    elif etype == "reasoning":
                        text = str(event.get("text") or "")
                        reasoning_parts.append(text)
                        self._emit({"type": "reasoning", "text": text})
                    elif etype == "tool_calls":
                        calls = event.get("calls") or []
                    elif etype == "usage":
                        _accumulate_usage(usage_totals, event.get("usage"))
            except Exception as exc:
                last_error = f"模型调用失败：{exc}"
                self._emit({"type": "error", "message": last_error})
                break

            content_text = "".join(content_parts)
            if not calls:
                final_answer = content_text
                self.session.add_assistant(final_answer)
                self._save_session()
                structured_ok, structured_error = self._structured_fields(final_answer)
                ok = structured_ok is not False
                result = self._make_result(
                    ok=ok,
                    answer=final_answer,
                    steps=steps,
                    tool_records=tool_records,
                    error="" if ok else structured_error,
                    structured_ok=structured_ok,
                    structured_error=structured_error,
                    usage=usage_totals,
                )
                self._emit({"type": "turn_end", "result": result.to_dict()})
                return result

            normalized_calls = _normalize_tool_calls(calls, steps)
            self.session.add_assistant(content_text or None, normalized_calls)

            if is_last_step:
                for call in normalized_calls:
                    name = call["function"]["name"]
                    self.session.add_tool_result(
                        call["id"],
                        name,
                        json.dumps(
                            {"ok": False, "error": "达到最大步骤数，工具未执行"},
                            ensure_ascii=False,
                        ),
                    )
                final_answer = content_text
                last_error = f"达到最大步骤数（{max_steps}），模型仍请求调用工具"
                break

            if cancel_event is not None and cancel_event.is_set():
                for call in normalized_calls:
                    name = call["function"]["name"]
                    self.session.add_tool_result(
                        call["id"],
                        name,
                        json.dumps(
                            {"ok": False, "error": "任务已取消，工具未执行"},
                            ensure_ascii=False,
                        ),
                    )
                last_error = "任务已取消"
                break

            prepared_calls: List[Dict[str, Any]] = []
            registry_tools = self.registry.tools
            for call in normalized_calls:
                call_id = call["id"]
                fn = call.get("function") or {}
                name = str(fn.get("name") or "")
                args_raw = str(fn.get("arguments") or "")
                args: Dict[str, Any] = {}
                parse_error = ""
                if args_raw.strip():
                    try:
                        parsed = json.loads(args_raw)
                        if isinstance(parsed, dict):
                            args = parsed
                        else:
                            parse_error = "工具参数不是 JSON 对象"
                    except json.JSONDecodeError as exc:
                        parse_error = f"工具参数 JSON 解析失败：{exc.msg}"
                self._emit({
                    "type": "tool_call",
                    "name": name,
                    "arguments": args if not parse_error else args_raw,
                    "step": steps,
                })
                prepared_calls.append({
                    "call_id": call_id,
                    "name": name,
                    "args": args,
                    "args_raw": args_raw,
                    "parse_error": parse_error,
                    "result": None,
                })

            can_parallel = (
                bool(self.config.parallel_tool_calls)
                and len(prepared_calls) > 1
                and all(not item["parse_error"] for item in prepared_calls)
                and all(
                    item["name"] in registry_tools
                    and getattr(registry_tools[item["name"]], "risk", "read") == "read"
                    for item in prepared_calls
                )
                and (self.config.max_tool_calls - total_tool_calls) >= len(prepared_calls)
            )

            if can_parallel:
                max_workers = max(
                    1, min(int(self.config.max_parallel_tool_calls or 4), len(prepared_calls))
                )
                with ThreadPoolExecutor(
                    max_workers=max_workers,
                    thread_name_prefix="pasagent-tool",
                ) as pool:
                    futures = []
                    for item in prepared_calls:
                        futures.append(pool.submit(
                            self.registry.call,
                            item["name"],
                            item["args"],
                            policy=self.policy,
                        ))
                    for item, future in zip(prepared_calls, futures):
                        try:
                            item["result"] = future.result()
                        except Exception as exc:
                            item["result"] = {
                                "ok": False,
                                "error": f"{type(exc).__name__}: {exc}",
                            }
                total_tool_calls += len(prepared_calls)
            else:
                for item in prepared_calls:
                    if item["parse_error"]:
                        item["result"] = {"ok": False, "error": item["parse_error"]}
                    elif total_tool_calls >= self.config.max_tool_calls:
                        item["result"] = {
                            "ok": False,
                            "error": f"本轮工具调用预算已用尽（{self.config.max_tool_calls}）",
                        }
                    else:
                        total_tool_calls += 1
                        item["result"] = self.registry.call(
                            item["name"], item["args"], policy=self.policy
                        )

            for item in prepared_calls:
                name = item["name"]
                parse_error = item["parse_error"]
                tool_result = item["result"]
                result_text = tool_result_to_text(
                    tool_result,
                    self.config.max_tool_result_chars,
                )
                self.session.add_tool_result(item["call_id"], name, result_text)
                preview = result_text[:240]
                self._emit({
                    "type": "tool_result",
                    "name": name,
                    "ok": bool(isinstance(tool_result, dict) and tool_result.get("ok", True)),
                    "preview": preview,
                    "parallel": can_parallel,
                })
                tool_records.append({
                    "step": steps,
                    "name": name,
                    "arguments": item["args"] if not parse_error else item["args_raw"],
                    "ok": bool(isinstance(tool_result, dict) and tool_result.get("ok", True)),
                    "result_preview": preview,
                    "parallel": can_parallel,
                })

        if cancel_event is not None and cancel_event.is_set() and not last_error:
            last_error = "任务已取消"
        self._save_session()
        structured_ok, structured_error = self._structured_fields(final_answer)
        if last_error:
            result = self._make_result(
                ok=False,
                answer=final_answer,
                steps=steps,
                tool_records=tool_records,
                error=last_error,
                structured_ok=structured_ok,
                structured_error=structured_error,
                usage=usage_totals,
            )
        elif structured_ok is False:
            result = self._make_result(
                ok=False,
                answer=final_answer,
                steps=steps,
                tool_records=tool_records,
                error=structured_error,
                structured_ok=False,
                structured_error=structured_error,
                usage=usage_totals,
            )
        else:
            result = self._make_result(
                ok=bool(final_answer),
                answer=final_answer,
                steps=steps,
                tool_records=tool_records,
                error="" if final_answer else "模型没有返回内容",
                structured_ok=structured_ok,
                structured_error=structured_error,
                usage=usage_totals,
            )
        self._emit({"type": "turn_end", "result": result.to_dict()})
        return result

    def clear_session(self) -> None:
        self.session.clear()
        self._save_session()

    def close(self) -> None:
        mw = (self.mcp_info or {}).get("middleware") if self.mcp_info else None
        if mw is not None:
            try:
                with _silence_native_stdout():
                    mw.shutdown()
            except Exception:
                pass


def _normalize_tool_calls(
    calls: List[Dict[str, Any]],
    step: int,
) -> List[Dict[str, Any]]:
    normalized: List[Dict[str, Any]] = []
    for idx, raw in enumerate(calls):
        if not isinstance(raw, dict):
            continue
        fn = raw.get("function") if isinstance(raw.get("function"), dict) else {}
        name = str(fn.get("name") or "").strip()
        arguments = fn.get("arguments")
        if not isinstance(arguments, str):
            try:
                arguments = json.dumps(arguments or {}, ensure_ascii=False)
            except Exception:
                arguments = "{}"
        if not name:
            continue
        call_id = str(raw.get("id") or f"call_{step}_{idx}")
        normalized.append({
            "id": call_id,
            "type": "function",
            "function": {"name": name, "arguments": arguments},
        })
    return normalized


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="local_agent.py",
        description=(
            "pasAgent Python 本地智能体核心：多步工具调用、多轮会话、"
            "多模态图片输入、可选 MCP/Pascal 工具桥。"
        ),
    )
    parser.add_argument("--version", action="version", version=f"pasAgent local agent {VERSION}")
    parser.add_argument(
        "--provider",
        default=os.environ.get("PASAGENT_PROVIDER", "local"),
        help="模型服务 preset：local / deepseek / openai / custom（可用别名）",
    )
    parser.add_argument(
        "--backend-url",
        default=None,
        help="覆盖 provider 的后端 URL；不给则使用 provider 默认地址或环境变量",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="模型名；不给则使用 provider 默认模型或自动发现",
    )
    parser.add_argument(
        "--api-key",
        default=None,
        help="覆盖 provider 的 API Key；不给则读取对应环境变量",
    )
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    parser.add_argument("--profile", choices=sorted(PROFILES), default=os.environ.get("PASAGENT_PROFILE", "general"))
    parser.add_argument("--system", default="", help="附加系统指令")
    parser.add_argument("--workspace", default=".", help="工作区目录，工具读写限制在此目录内")
    parser.add_argument("--read-only", action="store_true", help="禁用写文件工具")
    parser.add_argument("--no-tools", action="store_true", help="关闭全部工具，退化为纯对话")
    parser.add_argument("--allow-python", action="store_true", help="允许 run_python 工具")
    parser.add_argument("--allow-shell", action="store_true", help="允许 run_command 工具")
    parser.add_argument(
        "--mcp",
        choices=["auto", "on", "off"],
        default=os.environ.get("PASAGENT_MCP", "auto").lower(),
        help="MCP 工具接入：auto=可用则接入，on=必须尝试并报告警告，off=关闭（默认 auto）",
    )
    parser.add_argument(
        "--enable-mcp",
        dest="mcp",
        action="store_const",
        const="on",
        help="等价于 --mcp on（保留旧参数）",
    )
    parser.add_argument(
        "--no-mcp",
        dest="mcp",
        action="store_const",
        const="off",
        help="关闭 MCP 工具（等价于 --mcp off）",
    )
    parser.add_argument("--mcp-endpoint", default="ipc:agent")
    parser.add_argument("--mcp-timeout-ms", type=int, default=5000)
    parser.add_argument("--mcp-reg-agent-app", default="local_agent")
    parser.add_argument("--mcp-tool-provider-app", default="agent_main_app")
    parser.add_argument("--mcp-agent-main-api", default="agent_main")
    parser.add_argument("--mcp-agent-log-api", default="agent_log")
    parser.add_argument("--vision", dest="vision_override", action="store_true", help="显式声明当前模型支持图片")
    parser.add_argument("--no-vision", dest="vision_override", action="store_false", help="显式声明当前模型不支持图片")
    parser.set_defaults(vision_override=None)
    parser.add_argument("--max-steps", type=int, default=DEFAULT_MAX_STEPS)
    parser.add_argument("--max-tool-calls", type=int, default=DEFAULT_MAX_TOOL_CALLS)
    parser.add_argument("--max-tool-result-chars", type=int, default=DEFAULT_MAX_TOOL_RESULT_CHARS)
    parser.add_argument("--temperature", type=float, default=None)
    parser.add_argument("--max-tokens", type=int, default=None)
    parser.add_argument(
        "--response-format",
        default=None,
        help="结构化输出：json_object、JSON 字符串或 @文件（OpenAI response_format）",
    )
    parser.add_argument("--image", action="append", default=[], help="用户图片路径，可重复传入")
    parser.add_argument("--image-detail", choices=["auto", "low", "high"], default=DEFAULT_IMAGE_DETAIL)
    parser.add_argument("--prompt", default=None, help="单次执行提示词；不传则进入交互式会话")
    parser.add_argument("--session-file", default="", help="会话 JSON 文件，用于多轮持久化")
    parser.add_argument("--persist-images", action="store_true", help="会话文件保留图片 base64（默认保存时省略）")
    parser.add_argument("--trace-file", default="", help="把工具调用轨迹追加写入 JSONL 文件")
    parser.add_argument("--json", action="store_true", help="最终结果输出纯 JSON")
    parser.add_argument("--show-thinking", action="store_true", help="在 stderr 展示模型 reasoning 内容")
    parser.add_argument("--list-providers", action="store_true", help="列出内置 provider preset 与配置状态")
    parser.add_argument("--list-models", action="store_true", help="列出当前 provider 后端模型与能力")
    parser.add_argument("--list-tools", action="store_true", help="列出当前可用工具（含 MCP 若已开启）")
    return parser


def _make_event_handler(args: argparse.Namespace) -> Callable[[Dict[str, Any]], None]:
    tool_trace: List[Dict[str, Any]] = []

    def on_event(event: Dict[str, Any]) -> None:
        etype = event.get("type")
        if etype == "content":
            if not args.json:
                sys.stdout.write(str(event.get("text") or ""))
                sys.stdout.flush()
        elif etype == "reasoning":
            if args.show_thinking and not args.json:
                sys.stderr.write(str(event.get("text") or ""))
                sys.stderr.flush()
        elif etype == "tool_call":
            tool_trace.append({
                "type": "tool_call",
                "step": event.get("step"),
                "name": event.get("name"),
                "arguments": event.get("arguments"),
            })
            if not args.json:
                arg_preview = json.dumps(
                    event.get("arguments"),
                    ensure_ascii=False,
                    default=str,
                )[:300]
                sys.stderr.write(f"\n[agent] 调用工具 {event.get('name')} {arg_preview}\n")
                sys.stderr.flush()
        elif etype == "tool_result":
            tool_trace.append({
                "type": "tool_result",
                "name": event.get("name"),
                "ok": event.get("ok"),
                "preview": event.get("preview"),
            })
            if not args.json:
                state = "成功" if event.get("ok") else "失败"
                sys.stderr.write(
                    f"[agent] 工具 {event.get('name')} {state}："
                    f"{str(event.get('preview') or '')[:200]}\n"
                )
                sys.stderr.flush()
        elif etype == "error":
            if not args.json:
                sys.stderr.write(f"\n[agent] 错误：{event.get('message')}\n")
                sys.stderr.flush()

    on_event.trace = tool_trace  # type: ignore[attr-defined]
    return on_event


def _append_trace(args: argparse.Namespace, event_handler: Callable[..., Any],
                  result: AgentResult, prompt: str, images: List[str]) -> None:
    if not args.trace_file:
        return
    try:
        path = Path(args.trace_file).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "model": result.model,
            "profile": args.profile,
            "prompt": prompt,
            "images": images,
            "result": result.to_dict(),
            "events": getattr(event_handler, "trace", []),
        }
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    except Exception as exc:
        sys.stderr.write(f"[agent] 写入 trace 失败：{exc}\n")


def _print_tools(agent: LocalAgent) -> int:
    rows = agent.tool_descriptions()
    print(json.dumps({"ok": True, "tools": rows}, ensure_ascii=False, indent=2))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.list_providers:
        print(json.dumps({
            "ok": True,
            "providers": provider_env_status(),
        }, ensure_ascii=False, indent=2))
        return 0

    try:
        resolved = resolve_provider(
            args.provider,
            base_url=args.backend_url,
            api_key=args.api_key,
            model=args.model,
        )
        response_format = parse_response_format_arg(args.response_format)
    except ProviderConfigError as exc:
        sys.stderr.write(f"[agent] 配置错误：{exc}\n")
        return 2

    config = AgentConfig(
        backend_url=resolved.base_url,
        model=resolved.model,
        api_key=resolved.api_key,
        provider=resolved.name,
        vision_override=args.vision_override,
        timeout=args.timeout,
        profile=args.profile,
        system_prompt=args.system,
        workspace=args.workspace,
        enable_tools=not args.no_tools,
        read_only=args.read_only,
        allow_python=args.allow_python,
        allow_shell=args.allow_shell,
        enable_mcp=args.mcp != "off",
        mcp_mode=args.mcp,
        mcp_endpoint=args.mcp_endpoint,
        mcp_timeout_ms=args.mcp_timeout_ms,
        mcp_reg_agent_app=args.mcp_reg_agent_app,
        mcp_tool_provider_app=args.mcp_tool_provider_app,
        mcp_agent_main_api=args.mcp_agent_main_api,
        mcp_agent_log_api=args.mcp_agent_log_api,
        max_steps=args.max_steps,
        max_tool_calls=args.max_tool_calls,
        max_tool_result_chars=args.max_tool_result_chars,
        temperature=args.temperature,
        max_tokens=args.max_tokens,
        response_format=response_format,
        image_detail=args.image_detail,
        session_file=args.session_file,
        persist_images=args.persist_images,
        trace_file=args.trace_file,
        json_output=args.json,
        show_thinking=args.show_thinking,
    )
    try:
        if args.list_models:
            client = OpenAICompatibleClient(
                config.backend_url,
                config.api_key,
                timeout=config.timeout,
            )
            records = client.list_model_records()
            models = sorted({
                str(r.get("id")) for r in records
                if isinstance(r.get("id"), str)
            })
            probe_model = resolved.model
            if not probe_model and models:
                chat_models = [
                    m for m in models
                    if "embed" not in m.lower()
                    and "rerank" not in m.lower()
                    and "whisper" not in m.lower()
                    and "asr" not in m.lower()
                ]
                probe_model = (chat_models or models)[0]
            caps = resolve_capabilities(
                resolved.name,
                probe_model,
                model_records=records,
                vision_override=args.vision_override,
            )
            print(json.dumps({
                "ok": True,
                "provider": resolved.name,
                "base_url": resolved.base_url,
                "default_model": resolved.model,
                "models": models,
                "capabilities": caps.to_dict(),
            }, ensure_ascii=False, indent=2))
            return 0
        agent = LocalAgent(config)
        if args.mcp == "on" and agent.mcp_info and not agent.mcp_info.get("connected"):
            sys.stderr.write(
                f"[agent] 警告：{agent.mcp_info.get('warning') or 'MCP 未连接'}\n"
            )
        if args.list_tools:
            try:
                return _print_tools(agent)
            finally:
                agent.close()
                if agent.mcp_info:
                    _permanently_silence_native_stdout()
    except Exception as exc:
        sys.stderr.write(f"[agent] 初始化失败：{exc}\n")
        return 2

    event_handler = _make_event_handler(args)
    try:
        if args.prompt is not None:
            result = agent.run_turn(args.prompt, args.image, on_event=event_handler)
            _append_trace(args, event_handler, result, args.prompt, args.image)
            if args.json:
                print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
            else:
                if result.answer:
                    if not result.answer.endswith("\n"):
                        print()
                if not result.ok and result.error:
                    sys.stderr.write(f"\n[agent] {result.error}\n")
            return 0 if result.ok else 1

        # Interactive REPL
        if not args.json:
            sys.stderr.write(
                f"pasAgent local agent {VERSION} | provider={resolved.name} | "
                f"model={resolved.model or '(auto)'} | profile={args.profile} | "
                f"workspace={agent.workspace}\n"
                f"输入 /help 查看命令；/quit 退出。\n"
            )
            sys.stderr.flush()
        pending_images: List[str] = list(args.image)
        while True:
            try:
                line = input("你> " if not args.json else "")
            except (EOFError, KeyboardInterrupt):
                sys.stderr.write("\n[agent] 已退出。\n")
                break
            text = line.strip()
            if not text:
                continue
            if text in ("/quit", "/exit", "exit", "quit"):
                break
            if text == "/help":
                sys.stderr.write(
                    "命令：/help /capabilities /tools /clear /image <路径> /quit\n"
                )
                continue
            if text == "/capabilities":
                sys.stderr.write(json.dumps(
                    agent.capabilities.to_dict(),
                    ensure_ascii=False,
                    indent=2,
                ) + "\n")
                continue
            if text == "/tools":
                for row in agent.tool_descriptions():
                    sys.stderr.write(f"- {row['name']} [{row['source']}] {row['description']}\n")
                continue
            if text == "/clear":
                agent.clear_session()
                pending_images.clear()
                sys.stderr.write("[agent] 会话已清空。\n")
                continue
            if text.startswith("/image "):
                try:
                    pending_images.extend(shlex.split(text[len("/image "):]))
                    sys.stderr.write(f"[agent] 已添加图片：{pending_images}\n")
                except ValueError as exc:
                    sys.stderr.write(f"[agent] 图片参数解析失败：{exc}\n")
                continue
            images_for_turn = list(pending_images)
            pending_images.clear()
            result = agent.run_turn(text, images_for_turn, on_event=event_handler)
            _append_trace(args, event_handler, result, text, images_for_turn)
            if args.json:
                print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
            else:
                if result.answer and not result.answer.endswith("\n"):
                    print()
                if not result.ok and result.error:
                    sys.stderr.write(f"[agent] {result.error}\n")
                sys.stderr.flush()
    finally:
        agent.close()
        if agent.mcp_info:
            _permanently_silence_native_stdout()
    return 0


if __name__ == "__main__":
    sys.exit(main())