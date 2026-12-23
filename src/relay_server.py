#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pasAgent unified relay / 中转站.

One local HTTP server that speaks the same OpenAI-compatible protocol used by
local model servers (LM Studio / Ollama / vLLM) while routing to:

- local OpenAI-compatible model server
- DeepSeek official API
- OpenAI official API
- any custom OpenAI-compatible endpoint

It supports:
- provider/model routing, e.g. ``deepseek/deepseek-chat``
- multimodal ``image_url`` messages, with provider capability checks
- structured output via ``response_format``; DeepSeek json_schema is
  automatically downgraded to json_object + schema instruction
- optional server-side MCP tool injection and execution (MCP API / agent loop)
- pass-through of client-owned ``tools`` and ``tool_calls``

Typical usage:
    python src/relay_server.py --providers local,deepseek,openai --port 19100
    python src/relay_server.py --provider deepseek --port 19100
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time
import uuid
from pathlib import Path
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

try:
    from agent_tools import (
        ToolError,
        ToolRegistry,
        add_mcp_tools,
        _permanently_silence_native_stdout,
        tool_result_to_text,
    )
    from local_agent import BackendError, OpenAICompatibleClient
    from providers import (
        Capabilities,
        ProviderConfigError,
        ResolvedProvider,
        count_image_parts,
        format_model_id,
        normalize_response_format,
        parse_model_route,
        normalize_provider_name,
        provider_env_status,
        resolve_capabilities,
        resolve_provider,
        validate_structured_content,
    )
except ImportError:  # pragma: no cover - package import fallback
    from .agent_tools import (  # type: ignore
        ToolError,
        ToolRegistry,
        add_mcp_tools,
        _permanently_silence_native_stdout,
        tool_result_to_text,
    )
    from .local_agent import BackendError, OpenAICompatibleClient  # type: ignore
    from .providers import (  # type: ignore
        Capabilities,
        ProviderConfigError,
        ResolvedProvider,
        count_image_parts,
        format_model_id,
        normalize_response_format,
        parse_model_route,
        normalize_provider_name,
        provider_env_status,
        resolve_capabilities,
        resolve_provider,
        validate_structured_content,
    )


VERSION = "0.1.0"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 19100
DEFAULT_TIMEOUT = 300
DEFAULT_MAX_STEPS = 8
DEFAULT_MAX_TOOL_RESULT_CHARS = 12_000
MAX_REQUEST_BYTES = 64 * 1024 * 1024

logger = logging.getLogger("pasagent.relay")


class RelayError(RuntimeError):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = int(status)
        self.code = code
        self.message = message

    def to_payload(self) -> Dict[str, Any]:
        return {
            "error": {
                "message": self.message,
                "type": self.code,
                "code": self.code,
            }
        }


@dataclass
class ProviderRuntime:
    resolved: ResolvedProvider
    caps: Capabilities
    configured: bool
    config_error: str = ""


@dataclass
class RelayConfig:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    providers: List[str] = field(default_factory=lambda: ["local"])
    default_provider: str = "local"
    overrides: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    vision_overrides: Dict[str, Optional[bool]] = field(default_factory=dict)
    timeout: int = DEFAULT_TIMEOUT
    mcp_mode: str = "auto"
    mcp_endpoint: str = "ipc:agent"
    mcp_timeout_ms: int = 5000
    mcp_reg_agent_app: str = "pasagent_relay"
    mcp_tool_provider_app: str = "agent_main_app"
    mcp_agent_main_api: str = "agent_main"
    mcp_agent_log_api: str = "agent_log"
    hub_config: str = ""
    max_steps: int = DEFAULT_MAX_STEPS
    max_tool_result_chars: int = DEFAULT_MAX_TOOL_RESULT_CHARS
    server_api_key: str = ""
    strict_structured: bool = True


class RelayService:
    def __init__(
        self,
        config: RelayConfig,
        *,
        registry: Optional[ToolRegistry] = None,
        env: Optional[Mapping[str, str]] = None,
    ) -> None:
        self.config = config
        self.env = env if env is not None else os.environ
        self.registry: ToolRegistry = registry if registry is not None else ToolRegistry()
        self.mcp_info: Optional[Dict[str, Any]] = None
        self.hub_runtime: Optional[Any] = None
        self.policy: Optional[Any] = None
        if registry is not None:
            names = [n for n in self.registry.names()]
            self.mcp_info = {
                "ok": bool(names),
                "connected": bool(names),
                "registered": names,
                "skipped": [],
                "warning": "" if names else "注入的 MCP registry 为空",
            }
        elif config.hub_config:
            from hub_config import HubConfig
            from hub_runtime import HubRuntime
            hub_path = Path(config.hub_config).expanduser()
            hub_runtime = HubRuntime(
                HubConfig.load(hub_path),
                approval_callback=lambda *_: False,
            )
            self.hub_runtime = hub_runtime
            self.registry = hub_runtime.registry
            self.policy = hub_runtime.policy
            health = hub_runtime.health()
            names = sorted(self.registry.names())
            self.mcp_info = {
                "ok": bool(health.get("ok")),
                "connected": True,
                "registered": names,
                "skipped": [],
                "warning": "" if health.get("ok") else "Hub 存在不可用连接器，详见 hub 诊断",
            }
        elif config.mcp_mode != "off":
            timeout_ms = min(config.mcp_timeout_ms, 1500) if config.mcp_mode == "auto" else config.mcp_timeout_ms
            try:
                self.mcp_info = add_mcp_tools(
                    self.registry,
                    endpoint=config.mcp_endpoint,
                    timeout_ms=timeout_ms,
                    reg_agent_app_name=config.mcp_reg_agent_app,
                    tool_provider_app=config.mcp_tool_provider_app,
                    agent_main_api=config.mcp_agent_main_api,
                    agent_log_api=config.mcp_agent_log_api,
                )
            except Exception as exc:
                self.mcp_info = {
                    "ok": False,
                    "connected": False,
                    "registered": [],
                    "skipped": [],
                    "warning": f"未连接 MCP 工具提供者：{exc}",
                }
        if self.hub_runtime is not None:
            self.mcp_tool_names = set(self.registry.names())
        else:
            self.mcp_tool_names = {
                spec.name for spec in self.registry.tools.values()
                if spec.source == "mcp"
            }
        self.providers: Dict[str, ProviderRuntime] = {}
        self._build_providers()
        if self.config.default_provider not in self.providers:
            self.config.default_provider = self.config.providers[0]
        self._model_cache: Dict[str, List[str]] = {}
        self._model_cache_lock = threading.Lock()
        self._close_lock = threading.Lock()

    def _build_providers(self) -> None:
        names: List[str] = []
        for raw in self.config.providers:
            name = normalize_provider_name(raw)
            if name not in names:
                names.append(name)
        if not names:
            names = ["local"]
        self.config.providers = names
        if not self.config.default_provider:
            self.config.default_provider = names[0]
        self.config.default_provider = normalize_provider_name(self.config.default_provider)
        if self.config.default_provider not in names:
            names.insert(0, self.config.default_provider)
        for name in names:
            override = dict(self.config.overrides.get(name) or {})
            try:
                resolved = resolve_provider(
                    name,
                    base_url=override.get("base_url") or None,
                    api_key=override.get("api_key") or None,
                    model=override.get("model") or None,
                    env=self.env,
                    require_api_key=False,
                )
                configured = not (resolved.spec.requires_key and not resolved.api_key)
                config_error = ""
                if not configured:
                    env_hint = resolved.env_hint or "API key"
                    config_error = (
                        f"provider={name} 未配置 API Key；请设置环境变量 {env_hint} "
                        "或在单 provider 启动时传 --api-key"
                    )
                caps = resolve_capabilities(
                    name,
                    resolved.model,
                    vision_override=self.config.vision_overrides.get(name),
                )
                runtime = ProviderRuntime(
                    resolved=resolved,
                    caps=caps,
                    configured=configured,
                    config_error=config_error,
                )
            except ProviderConfigError as exc:
                # Keep provider visible with an explicit error; requests return 503.
                resolved = resolve_provider(
                    "local" if name == "local" else name,
                    base_url="http://127.0.0.1:1/v1",
                    api_key="",
                    model="",
                    env=self.env,
                    require_api_key=False,
                )
                runtime = ProviderRuntime(
                    resolved=resolved,
                    caps=resolve_capabilities(name, ""),
                    configured=False,
                    config_error=str(exc),
                )
            self.providers[name] = runtime

    def _client_for(self, resolved: ResolvedProvider) -> OpenAICompatibleClient:
        return OpenAICompatibleClient(
            resolved.base_url,
            resolved.api_key,
            timeout=self.config.timeout,
        )

    def _provider_models(self, name: str, refresh: bool = False) -> List[str]:
        with self._model_cache_lock:
            if not refresh and name in self._model_cache:
                return list(self._model_cache[name])
        runtime = self.providers[name]
        if not runtime.configured:
            return []
        try:
            client = self._client_for(runtime.resolved)
            models = client.list_models()
        except Exception:
            models = []
        with self._model_cache_lock:
            self._model_cache[name] = list(models)
        return models

    def resolve_route(self, requested_model: str) -> Tuple[str, str, ProviderRuntime, Capabilities, OpenAICompatibleClient]:
        provider_name, model_from_route = parse_model_route(
            requested_model,
            self.config.default_provider,
            self.providers.keys(),
        )
        if provider_name not in self.providers:
            raise RelayError(
                404,
                "provider_not_found",
                f"未配置 provider：{provider_name}；当前可用：{', '.join(self.providers)}",
            )
        runtime = self.providers[provider_name]
        if not runtime.configured:
            raise RelayError(503, "provider_not_configured", runtime.config_error)
        model = model_from_route or runtime.resolved.model
        if not model:
            candidates = self._provider_models(provider_name)
            chat_models = [
                m for m in candidates
                if "embed" not in m.lower()
                and "rerank" not in m.lower()
                and "whisper" not in m.lower()
                and "asr" not in m.lower()
            ]
            if not chat_models:
                raise RelayError(
                    503,
                    "no_model_available",
                    f"provider={provider_name} 没有可用对话模型；请指定 model 或先加载本地模型",
                )
            model = chat_models[0]
        caps = resolve_capabilities(
            provider_name,
            model,
            vision_override=self.config.vision_overrides.get(provider_name),
        )
        return provider_name, model, runtime, caps, self._client_for(runtime.resolved)

    def status(self) -> Dict[str, Any]:
        providers: Dict[str, Any] = {}
        for name, runtime in self.providers.items():
            providers[name] = {
                "label": runtime.resolved.label,
                "base_url": runtime.resolved.base_url,
                "default_model": runtime.resolved.model,
                "configured": runtime.configured,
                "config_error": runtime.config_error,
                "capabilities": runtime.caps.to_dict(),
            }
        data: Dict[str, Any] = {
            "ok": True,
            "service": "pasAgent relay",
            "version": VERSION,
            "default_provider": self.config.default_provider,
            "providers": providers,
            "mcp": self._mcp_public_status(),
        }
        if self.hub_runtime is not None:
            data["hub"] = self.hub_runtime.manifest()
        return data

    def _mcp_public_status(self) -> Dict[str, Any]:
        info = self.mcp_info or {}
        return {
            "mode": self.config.mcp_mode,
            "connected": bool(info.get("connected")),
            "registered": list(info.get("registered") or []),
            "tool_names": sorted(self.mcp_tool_names),
            "warning": str(info.get("warning") or ""),
        }

    def capabilities_payload(self) -> Dict[str, Any]:
        data = self.status()
        data["object"] = "pasagent.capabilities"
        return data

    def models_payload(self) -> Dict[str, Any]:
        data: List[Dict[str, Any]] = []
        seen = set()
        for name, runtime in self.providers.items():
            models = list(self._provider_models(name))
            if runtime.resolved.model and runtime.resolved.model not in models:
                models.insert(0, runtime.resolved.model)
            if not models and runtime.resolved.model:
                models = [runtime.resolved.model]
            for model in models:
                model_id = format_model_id(name, model)
                if model_id in seen:
                    continue
                seen.add(model_id)
                caps = resolve_capabilities(
                    name,
                    model,
                    vision_override=self.config.vision_overrides.get(name),
                )
                data.append({
                    "id": model_id,
                    "object": "model",
                    "created": 0,
                    "owned_by": name,
                    "provider": name,
                    "model": model,
                    "capabilities": caps.to_dict(),
                    "configured": runtime.configured,
                })
        return {"object": "list", "data": data}

    def _extract_images(self, messages: List[Dict[str, Any]]) -> int:
        return count_image_parts(messages)

    def _prepare_request(
        self,
        payload: Dict[str, Any],
        provider_name: str,
        caps: Capabilities,
    ) -> Dict[str, Any]:
        messages = payload.get("messages")
        if not isinstance(messages, list) or not messages:
            raise RelayError(400, "invalid_request", "messages 必须是非空数组")
        image_count = self._extract_images(messages)
        if image_count > 0 and caps.vision is False:
            raise RelayError(
                400,
                "vision_unsupported",
                f"provider={provider_name} 当前模型不支持图片输入；"
                "请将请求路由到支持视觉的 provider/model（例如 openai/... 或 local/视觉模型），"
                "或使用 --vision 显式覆盖能力判断。",
            )
        # Remove relay-only control fields. When response_format is requested,
        # MCP tool injection defaults to off so structured output is not
        # competing with tool calls; pass pasagent_mcp=true to combine them.
        raw_response_format = payload.get("response_format")
        if "pasagent_mcp" in payload:
            pasagent_mcp = bool(payload.get("pasagent_mcp"))
        else:
            pasagent_mcp = raw_response_format is None
        agent_loop = payload.get("pasagent_agent_loop", True)
        payload_extra = {
            "pasagent_mcp": pasagent_mcp,
            "agent_loop": bool(agent_loop) if isinstance(agent_loop, bool) else True,
        }
        upstream_payload = dict(payload)
        for key in ("pasagent_mcp", "pasagent_agent_loop", "pasagent_max_steps", "stream"):
            upstream_payload.pop(key, None)

        response_format = upstream_payload.get("response_format")
        if response_format is not None:
            try:
                normalized_rf, normalized_messages = normalize_response_format(
                    provider_name,
                    response_format,
                    messages,
                    supports_json_schema=caps.json_schema,
                )
            except ProviderConfigError as exc:
                raise RelayError(400, "invalid_response_format", str(exc)) from exc
            if normalized_rf is None:
                upstream_payload.pop("response_format", None)
            else:
                upstream_payload["response_format"] = normalized_rf
            upstream_payload["messages"] = normalized_messages
            response_format = normalized_rf
        else:
            response_format = None

        client_tools = upstream_payload.get("tools")
        if not isinstance(client_tools, list):
            client_tools = []
        mcp_tools: List[Dict[str, Any]] = []
        if payload_extra["pasagent_mcp"] and self.mcp_tool_names:
            existing = {
                ((t.get("function") or {}).get("name") if isinstance(t, dict) else None)
                for t in client_tools
            }
            for spec in self.registry.openai_tools():
                fn = spec.get("function") if isinstance(spec, dict) else None
                if not isinstance(fn, dict):
                    continue
                name = fn.get("name")
                if name in self.mcp_tool_names and name not in existing:
                    mcp_tools.append(spec)
        active_tools = list(client_tools) + mcp_tools
        if active_tools:
            upstream_payload["tools"] = active_tools
            if not upstream_payload.get("tool_choice"):
                upstream_payload["tool_choice"] = "auto"
        else:
            upstream_payload.pop("tools", None)
            upstream_payload.pop("tool_choice", None)

        upstream_payload["_pasagent"] = {
            "pasagent_mcp": payload_extra["pasagent_mcp"],
            "agent_loop": payload_extra["agent_loop"],
            "mcp_tools_injected": bool(mcp_tools),
            "response_format": response_format,
            "images": image_count,
        }
        return upstream_payload

    def _call_kwargs(self, upstream_payload: Dict[str, Any]) -> Dict[str, Any]:
        kwargs: Dict[str, Any] = {}
        if upstream_payload.get("temperature") is not None:
            kwargs["temperature"] = upstream_payload["temperature"]
        max_tokens = upstream_payload.get("max_tokens")
        if max_tokens is None:
            max_tokens = upstream_payload.get("max_completion_tokens")
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        tools = upstream_payload.get("tools")
        if isinstance(tools, list) and tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = upstream_payload.get("tool_choice") or "auto"
        if upstream_payload.get("response_format"):
            kwargs["response_format"] = upstream_payload["response_format"]
        return kwargs

    def _parse_tool_args(self, raw: str) -> Tuple[Dict[str, Any], str]:
        if not raw or not raw.strip():
            return {}, ""
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            return {}, f"工具参数 JSON 解析失败：{exc.msg}"
        if not isinstance(parsed, dict):
            return {}, "工具参数不是 JSON 对象"
        return parsed, ""

    def _run_agent_loop(
        self,
        provider_name: str,
        model: str,
        client: OpenAICompatibleClient,
        upstream_payload: Dict[str, Any],
        caps: Capabilities,
    ) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        messages = list(upstream_payload.get("messages") or [])
        kwargs = self._call_kwargs(upstream_payload)
        mcp_names = set(self.mcp_tool_names)
        max_steps = max(1, int(self.config.max_steps))
        trace: List[Dict[str, Any]] = []
        total_calls = 0
        for _step in range(max_steps):
            response = client.chat_completion(
                model,
                messages,
                temperature=kwargs.get("temperature"),
                max_tokens=kwargs.get("max_tokens"),
                tools=kwargs.get("tools"),
                tool_choice=kwargs.get("tool_choice"),
                response_format=kwargs.get("response_format"),
            )
            message = response.get("message") or {}
            calls = message.get("tool_calls")
            if not isinstance(calls, list) or not calls:
                return response, trace
            # Only execute when every requested tool is an MCP tool owned by the relay.
            names = []
            for call in calls:
                fn = call.get("function") if isinstance(call, dict) else None
                names.append(str((fn or {}).get("name") or ""))
            if not all(name in mcp_names for name in names):
                return response, trace
            assistant_message: Dict[str, Any] = {
                "role": "assistant",
                "content": message.get("content"),
                "tool_calls": calls,
            }
            messages.append(assistant_message)
            for call, name in zip(calls, names):
                call_id = str(call.get("id") or f"call_{_step}_{total_calls}")
                fn = call.get("function") or {}
                args, parse_error = self._parse_tool_args(str(fn.get("arguments") or ""))
                if parse_error:
                    result: Any = {"ok": False, "error": parse_error}
                else:
                    total_calls += 1
                    if total_calls > max_steps * 10:
                        result = {"ok": False, "error": "中转站 MCP 工具调用预算已用尽"}
                    else:
                        result = self.registry.call(name, args, policy=self.policy)
                result_text = tool_result_to_text(result, self.config.max_tool_result_chars)
                messages.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": name,
                    "content": result_text,
                })
                trace.append({
                    "step": _step + 1,
                    "name": name,
                    "arguments": args if not parse_error else str(fn.get("arguments") or ""),
                    "ok": bool(isinstance(result, dict) and result.get("ok", True)),
                    "result_preview": result_text[:240],
                })
        raise RelayError(
            504,
            "agent_max_steps",
            f"中转站 MCP 工具循环超过最大步数（{max_steps}）仍未得到最终回答",
        )

    def _collect_stream_to_message(
        self,
        client: OpenAICompatibleClient,
        model: str,
        upstream_payload: Dict[str, Any],
    ) -> Dict[str, Any]:
        kwargs = self._call_kwargs(upstream_payload)
        content: List[str] = []
        reasoning: List[str] = []
        tool_calls: List[Dict[str, Any]] = []
        for event in client.stream_chat(
            model,
            upstream_payload.get("messages") or [],
            tools=kwargs.get("tools"),
            temperature=kwargs.get("temperature"),
            max_tokens=kwargs.get("max_tokens"),
            tool_choice=kwargs.get("tool_choice"),
            response_format=kwargs.get("response_format"),
        ):
            etype = event.get("type")
            if etype == "content":
                content.append(str(event.get("text") or ""))
            elif etype == "reasoning":
                reasoning.append(str(event.get("text") or ""))
            elif etype == "tool_calls":
                tool_calls = list(event.get("calls") or [])
        message: Dict[str, Any] = {
            "role": "assistant",
            "content": "".join(content) if content else None,
        }
        if reasoning:
            message["reasoning_content"] = "".join(reasoning)
        if tool_calls:
            message["tool_calls"] = tool_calls
        finish_reason = "tool_calls" if tool_calls else "stop"
        return {"message": message, "finish_reason": finish_reason, "usage": None}

    def _response_model_name(self, requested_model: str, provider_name: str, model: str) -> str:
        if requested_model and "/" in requested_model:
            prefix = requested_model.split("/", 1)[0]
            try:
                if normalize_provider_name(prefix) == provider_name:
                    return requested_model
            except ProviderConfigError:
                pass
        return requested_model or format_model_id(provider_name, model)

    def _build_completion(
        self,
        requested_model: str,
        provider_name: str,
        model: str,
        caps: Capabilities,
        response: Dict[str, Any],
        trace: List[Dict[str, Any]],
        response_format: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        message = response.get("message") if isinstance(response.get("message"), dict) else {}
        message = dict(message)
        message.setdefault("role", "assistant")
        content = message.get("content")
        structured_ok: Optional[bool] = None
        structured_error = ""
        if response_format:
            if not isinstance(content, str):
                content = "" if content is None else str(content)
                message["content"] = content
            structured_ok, _parsed, structured_error = validate_structured_content(
                content, response_format
            )
            if self.config.strict_structured and not structured_ok:
                raise RelayError(502, "structured_output_invalid", structured_error)
        choice = {
            "index": 0,
            "message": message,
            "finish_reason": response.get("finish_reason") or "stop",
        }
        result: Dict[str, Any] = {
            "id": f"chatcmpl-{uuid.uuid4().hex}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": self._response_model_name(requested_model, provider_name, model),
            "choices": [choice],
            "pasagent": {
                "provider": provider_name,
                "upstream_model": model,
                "capabilities": caps.to_dict(),
                "mcp_enabled": bool(self.mcp_tool_names),
                "tool_trace": trace,
                "structured_ok": structured_ok,
                "structured_error": structured_error,
            },
        }
        if response.get("usage"):
            result["usage"] = response["usage"]
        return result

    def handle_chat(self, payload: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
        """Return (response_json, mode) where mode is 'json' or 'sse'."""
        if not isinstance(payload, dict):
            raise RelayError(400, "invalid_request", "请求体必须是 JSON 对象")
        requested_model = str(payload.get("model") or "")
        provider_name, model, runtime, caps, client = self.resolve_route(requested_model)
        upstream = self._prepare_request(payload, provider_name, caps)
        meta = upstream.pop("_pasagent")
        response_format = meta.get("response_format")
        stream_requested = bool(payload.get("stream"))
        mcp_injected = bool(meta.get("mcp_tools_injected"))
        agent_loop = bool(meta.get("agent_loop")) and mcp_injected

        if agent_loop:
            response, trace = self._run_agent_loop(
                provider_name, model, client, upstream, caps
            )
            completion = self._build_completion(
                requested_model, provider_name, model, caps, response, trace, response_format
            )
            return completion, ("sse" if stream_requested else "json")

        if stream_requested and not response_format:
            # True passthrough streaming for pure chat; buffer only when MCP loop or
            # structured validation requires a full response.
            return self._stream_passthrough(
                requested_model, provider_name, model, caps, client, upstream,
                response_format=None,
            ), "sse-body"

        if stream_requested:
            response = self._collect_stream_to_message(client, model, upstream)
            trace: List[Dict[str, Any]] = []
        else:
            try:
                response = client.chat_completion(
                    model,
                    upstream.get("messages") or [],
                    **_strip_client_kwargs(self._call_kwargs(upstream)),
                )
            except BackendError as exc:
                raise RelayError(502, "upstream_error", str(exc)) from exc
            trace = []
        completion = self._build_completion(
            requested_model, provider_name, model, caps, response, trace, response_format
        )
        return completion, ("sse" if stream_requested else "json")

    def _stream_passthrough(
        self,
        requested_model: str,
        provider_name: str,
        model: str,
        caps: Capabilities,
        client: OpenAICompatibleClient,
        upstream: Dict[str, Any],
        response_format: Optional[Dict[str, Any]],
    ) -> Iterable[bytes]:
        kwargs = self._call_kwargs(upstream)
        iterator = iter(client.stream_chat(
            model,
            upstream.get("messages") or [],
            tools=kwargs.get("tools"),
            temperature=kwargs.get("temperature"),
            max_tokens=kwargs.get("max_tokens"),
            tool_choice=kwargs.get("tool_choice"),
            response_format=kwargs.get("response_format"),
        ))
        response_model = self._response_model_name(requested_model, provider_name, model)
        chat_id = f"chatcmpl-{uuid.uuid4().hex}"
        created = int(time.time())
        saw_tool = False

        def encode_chunk(delta: Dict[str, Any], finish_reason: Optional[str]) -> bytes:
            chunk = {
                "id": chat_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": response_model,
                "choices": [{
                    "index": 0,
                    "delta": delta,
                    "finish_reason": finish_reason,
                }],
            }
            return ("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode("utf-8")

        first = True
        # Pull first event before sending headers so backend failures can still return JSON.
        pending_first: Optional[Dict[str, Any]] = None
        try:
            pending_first = next(iterator)
        except StopIteration:
            pending_first = None
        yield encode_chunk({"role": "assistant"}, None)
        if pending_first is not None:
            for etype, text in _event_to_delta(pending_first):
                if etype == "tool_calls":
                    saw_tool = True
                yield encode_chunk(text, None)
        for event in iterator:
            for etype, delta in _event_to_delta(event):
                if etype == "tool_calls":
                    saw_tool = True
                yield encode_chunk(delta, None)
        yield encode_chunk({}, "tool_calls" if saw_tool else "stop")
        yield b"data: [DONE]\n\n"

    def close(self) -> None:
        with self._close_lock:
            if self.hub_runtime is not None:
                try:
                    self.hub_runtime.close()
                except Exception:
                    pass
                self.hub_runtime = None
                return
            mw = (self.mcp_info or {}).get("middleware") if self.mcp_info else None
            if mw is not None:
                try:
                    mw.shutdown()
                except Exception:
                    pass


def _strip_client_kwargs(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "temperature": kwargs.get("temperature"),
        "max_tokens": kwargs.get("max_tokens"),
        "tools": kwargs.get("tools"),
        "tool_choice": kwargs.get("tool_choice"),
        "response_format": kwargs.get("response_format"),
    }


def _event_to_delta(event: Dict[str, Any]) -> Iterable[Tuple[str, Dict[str, Any]]]:
    etype = event.get("type")
    if etype == "reasoning":
        yield "reasoning", {"reasoning_content": str(event.get("text") or "")}
    elif etype == "content":
        yield "content", {"content": str(event.get("text") or "")}
    elif etype == "tool_calls":
        calls = []
        for idx, call in enumerate(event.get("calls") or []):
            if not isinstance(call, dict):
                continue
            fn = call.get("function") if isinstance(call.get("function"), dict) else {}
            calls.append({
                "index": idx,
                "id": call.get("id") or f"call_{idx}",
                "type": call.get("type") or "function",
                "function": {
                    "name": fn.get("name") or "",
                    "arguments": fn.get("arguments") or "",
                },
            })
        if calls:
            yield "tool_calls", {"tool_calls": calls}


def _completion_to_sse(completion: Dict[str, Any]) -> Iterable[bytes]:
    chat_id = completion.get("id") or f"chatcmpl-{uuid.uuid4().hex}"
    created = int(completion.get("created") or time.time())
    model = completion.get("model") or ""
    choice = (completion.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    finish_reason = choice.get("finish_reason") or "stop"
    pasagent = completion.get("pasagent") or {}

    def chunk(delta: Dict[str, Any], finish: Optional[str]) -> bytes:
        payload = {
            "id": chat_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
            "choices": [{
                "index": 0,
                "delta": delta,
                "finish_reason": finish,
            }],
        }
        return ("data: " + json.dumps(payload, ensure_ascii=False) + "\n\n").encode("utf-8")

    yield chunk({"role": "assistant"}, None)
    if message.get("reasoning_content"):
        yield chunk({"reasoning_content": str(message["reasoning_content"])}, None)
    content = message.get("content")
    if isinstance(content, str) and content:
        step = 200
        for start in range(0, len(content), step):
            yield chunk({"content": content[start:start + step]}, None)
    if message.get("tool_calls"):
        yield chunk({"tool_calls": message["tool_calls"]}, None)
    final_chunk = {
        "id": chat_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{
            "index": 0,
            "delta": {},
            "finish_reason": finish_reason,
        }],
    }
    if pasagent:
        final_chunk["pasagent"] = pasagent
    yield ("data: " + json.dumps(final_chunk, ensure_ascii=False) + "\n\n").encode("utf-8")
    yield b"data: [DONE]\n\n"


class RelayHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: Tuple[str, int], service: RelayService) -> None:
        self.service = service
        super().__init__(address, RelayRequestHandler)


class RelayRequestHandler(BaseHTTPRequestHandler):
    server_version = "pasAgentRelay/" + VERSION

    def log_message(self, fmt: str, *args: Any) -> None:
        logger.info("%s - %s", self.address_string(), fmt % args)

    @property
    def service(self) -> RelayService:
        return self.server.service  # type: ignore[attr-defined]

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self._cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, X-API-Key")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def _check_auth(self) -> None:
        required = self.service.config.server_api_key
        if not required:
            return
        auth = self.headers.get("Authorization") or ""
        token = ""
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
        if not token:
            token = (self.headers.get("X-API-Key") or "").strip()
        if token != required:
            raise RelayError(401, "unauthorized", "中转站访问需要正确的 Bearer API Key")

    def _read_json(self) -> Dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError as exc:
            raise RelayError(400, "invalid_request", "Content-Length 无效") from exc
        if length <= 0:
            raise RelayError(400, "invalid_request", "请求体为空")
        if length > MAX_REQUEST_BYTES:
            raise RelayError(413, "request_too_large", "请求体超过上限")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise RelayError(400, "invalid_json", f"请求体不是合法 JSON：{exc}") from exc
        if not isinstance(data, dict):
            raise RelayError(400, "invalid_request", "请求体必须是 JSON 对象")
        return data

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._cors_headers()
        self.end_headers()

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        try:
            if path in ("/health", "/v1/health"):
                self._send_json(200, self.service.status())
                return
            self._check_auth()
            if path in ("/v1/models", "/models"):
                self._send_json(200, self.service.models_payload())
                return
            if path in ("/v1/capabilities", "/capabilities", "/v1/providers"):
                self._send_json(200, self.service.capabilities_payload())
                return
            raise RelayError(404, "not_found", f"未知路径：{path}")
        except RelayError as exc:
            self._send_json(exc.status, exc.to_payload())
        except Exception as exc:
            logger.exception("GET failed")
            self._send_json(500, {"error": {"message": str(exc), "type": "internal_error"}})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        try:
            self._check_auth()
            if path not in ("/v1/chat/completions", "/chat/completions"):
                raise RelayError(404, "not_found", f"未知路径：{path}")
            payload = self._read_json()
            try:
                result, mode = self.service.handle_chat(payload)
            except BackendError as exc:
                raise RelayError(502, "upstream_error", str(exc)) from exc
            except RelayError:
                raise
            except Exception as exc:
                logger.exception("handle_chat failed")
                raise RelayError(500, "internal_error", str(exc)) from exc

            if mode == "sse-body":
                self.send_response(200)
                self._cors_headers()
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    for chunk in result:  # type: ignore[union-attr]
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except Exception as exc:
                    logger.warning("SSE stream aborted: %s", exc)
                return
            if mode == "sse":
                self.send_response(200)
                self._cors_headers()
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                for chunk in _completion_to_sse(result):
                    self.wfile.write(chunk)
                self.wfile.flush()
                return
            self._send_json(200, result)
        except RelayError as exc:
            self._send_json(exc.status, exc.to_payload())
        except Exception as exc:
            logger.exception("POST failed")
            self._send_json(500, {"error": {"message": str(exc), "type": "internal_error"}})


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="relay_server.py",
        description=(
            "pasAgent 统一中转站：用与本地模型一致的 OpenAI 兼容协议，"
            "对接本地模型、DeepSeek、OpenAI 或自定义端点，支持多模态、"
            "结构化输出、tools/MCP 智能体循环。"
        ),
    )
    parser.add_argument("--version", action="version", version=f"pasAgent relay {VERSION}")
    parser.add_argument("--host", default=os.environ.get("PASAGENT_RELAY_HOST", DEFAULT_HOST))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PASAGENT_RELAY_PORT", str(DEFAULT_PORT))))
    parser.add_argument(
        "--providers",
        default=os.environ.get("PASAGENT_RELAY_PROVIDERS", ""),
        help="逗号分隔的 provider 列表，如 local,deepseek,openai；默认 local",
    )
    parser.add_argument(
        "--provider",
        default=os.environ.get("PASAGENT_PROVIDER", ""),
        help="单 provider 简写（等价于 --providers 只有一个元素）",
    )
    parser.add_argument(
        "--default-provider",
        default=os.environ.get("PASAGENT_RELAY_DEFAULT_PROVIDER", ""),
        help="请求未带 provider/ 前缀时使用的 provider；默认第一个",
    )
    parser.add_argument("--backend-url", default=None, help="覆盖默认/单 provider 的 URL")
    parser.add_argument("--api-key", default=None, help="覆盖默认/单 provider 的 API Key")
    parser.add_argument("--model", default=None, help="覆盖默认/单 provider 的默认模型")
    parser.add_argument("--vision", dest="vision_override", action="store_true", help="显式声明默认 provider 支持图片")
    parser.add_argument("--no-vision", dest="vision_override", action="store_false", help="显式声明默认 provider 不支持图片")
    parser.set_defaults(vision_override=None)
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    parser.add_argument(
        "--mcp",
        choices=["auto", "on", "off"],
        default=os.environ.get("PASAGENT_MCP", "auto").lower(),
        help="MCP 工具接入：auto/on/off（默认 auto）",
    )
    parser.add_argument("--enable-mcp", dest="mcp", action="store_const", const="on")
    parser.add_argument("--no-mcp", dest="mcp", action="store_const", const="off")
    parser.add_argument("--mcp-endpoint", default="ipc:agent")
    parser.add_argument("--mcp-timeout-ms", type=int, default=5000)
    parser.add_argument("--mcp-reg-agent-app", default="pasagent_relay")
    parser.add_argument("--mcp-tool-provider-app", default="agent_main_app")
    parser.add_argument("--mcp-agent-main-api", default="agent_main")
    parser.add_argument("--mcp-agent-log-api", default="agent_log")
    parser.add_argument("--hub-config", default="", help="可选：pasAgent Hub 配置文件路径，接入 Hub 能力清单与工具")
    parser.add_argument("--max-steps", type=int, default=DEFAULT_MAX_STEPS)
    parser.add_argument("--max-tool-result-chars", type=int, default=DEFAULT_MAX_TOOL_RESULT_CHARS)
    parser.add_argument(
        "--server-api-key",
        default=os.environ.get("PASAGENT_RELAY_API_KEY", ""),
        help="可选：保护中转站 /v1 接口的访问密钥",
    )
    parser.add_argument("--no-strict-structured", dest="strict_structured", action="store_false", default=True,
                        help="不校验结构化输出合法性（默认校验）")
    parser.add_argument("--check", action="store_true", help="只做配置检查并打印状态 JSON，不启动服务")
    parser.add_argument("--list-providers", action="store_true", help="列出内置 provider preset")
    return parser


def config_from_args(args: argparse.Namespace) -> RelayConfig:
    raw_providers = (args.providers or "").strip()
    if raw_providers:
        provider_names = [x.strip() for x in raw_providers.split(",") if x.strip()]
    elif (args.provider or "").strip():
        provider_names = [args.provider.strip()]
    else:
        provider_names = ["local"]
    normalized_names = [normalize_provider_name(x) for x in provider_names]
    default_provider = normalize_provider_name(
        args.default_provider or normalized_names[0]
    )
    if default_provider not in normalized_names:
        normalized_names.insert(0, default_provider)
    overrides: Dict[str, Dict[str, Any]] = {}
    override_data = {
        "base_url": args.backend_url,
        "api_key": args.api_key,
        "model": args.model,
    }
    if any(v is not None for v in override_data.values()):
        if len(normalized_names) == 1:
            overrides[default_provider] = override_data
        else:
            overrides[default_provider] = override_data
    vision_overrides: Dict[str, Optional[bool]] = {}
    if args.vision_override is not None:
        vision_overrides[default_provider] = args.vision_override
    return RelayConfig(
        host=args.host,
        port=args.port,
        providers=normalized_names,
        default_provider=default_provider,
        overrides=overrides,
        vision_overrides=vision_overrides,
        timeout=args.timeout,
        mcp_mode=args.mcp,
        mcp_endpoint=args.mcp_endpoint,
        mcp_timeout_ms=args.mcp_timeout_ms,
        mcp_reg_agent_app=args.mcp_reg_agent_app,
        mcp_tool_provider_app=args.mcp_tool_provider_app,
        mcp_agent_main_api=args.mcp_agent_main_api,
        mcp_agent_log_api=args.mcp_agent_log_api,
        hub_config=args.hub_config or "",
        max_steps=args.max_steps,
        max_tool_result_chars=args.max_tool_result_chars,
        server_api_key=args.server_api_key,
        strict_structured=args.strict_structured,
    )


def serve(
    config: RelayConfig,
    *,
    registry: Optional[ToolRegistry] = None,
    server: Optional[RelayHTTPServer] = None,
) -> int:
    service = RelayService(config, registry=registry)
    httpd = server or RelayHTTPServer((config.host, config.port), service)
    logger.info(
        "pasAgent relay %s listening on http://%s:%s/v1 | providers=%s | default=%s",
        VERSION,
        config.host,
        httpd.server_address[1],
        ",".join(service.providers.keys()),
        config.default_provider,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("Interrupted")
    finally:
        httpd.server_close()
        service.close()
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    logging.basicConfig(
        level=os.environ.get("PASAGENT_RELAY_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.list_providers:
        print(json.dumps({"ok": True, "providers": provider_env_status()}, ensure_ascii=False, indent=2))
        return 0
    try:
        config = config_from_args(args)
        service = RelayService(config)
    except ProviderConfigError as exc:
        print(f"[relay] 配置错误：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"[relay] 启动失败：{exc}", file=sys.stderr)
        return 1

    status = service.status()
    if args.check:
        print(json.dumps(status, ensure_ascii=False, indent=2))
        service.close()
        if service.mcp_info:
            _permanently_silence_native_stdout()
        return 0
    mcp_info = service.mcp_info or {}
    if config.mcp_mode == "on" and not mcp_info.get("connected"):
        print(f"[relay] 警告：{mcp_info.get('warning') or 'MCP 未连接'}", file=sys.stderr)
    elif config.mcp_mode == "auto" and not mcp_info.get("connected"):
        print("[relay] MCP 未连接，当前按普通路由模式运行（可用 --mcp on 查看详细警告）", file=sys.stderr)

    # Reuse the already constructed service.
    httpd = RelayHTTPServer((config.host, config.port), service)
    logger.info(
        "pasAgent relay %s listening on http://%s:%s/v1 | providers=%s | default=%s",
        VERSION,
        config.host,
        httpd.server_address[1],
        ",".join(service.providers.keys()),
        config.default_provider,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("Interrupted")
    finally:
        httpd.server_close()
        service.close()
        if service.mcp_info:
            _permanently_silence_native_stdout()
    return 0


if __name__ == "__main__":
    sys.exit(main())