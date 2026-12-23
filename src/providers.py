#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified provider registry for pasAgent local agent and relay server.

One place resolves:
- provider preset: local OpenAI-compatible server, DeepSeek, OpenAI, custom
- base URL / API key / model from CLI arguments or provider-specific env vars
- capability flags: multimodal vision, tools, structured output, MCP bridge
- model routing by ``provider/model`` prefix
- structured-output compatibility (DeepSeek json_schema -> json_object)
"""

from __future__ import annotations

import copy
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple
from urllib.parse import urlparse


class ProviderConfigError(RuntimeError):
    """Provider configuration or capability mismatch."""


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    label: str
    base_url: str
    base_url_envs: Tuple[str, ...] = ()
    api_key_envs: Tuple[str, ...] = ()
    model_envs: Tuple[str, ...] = ()
    default_api_key: str = ""
    default_model: str = ""
    requires_key: bool = False
    vision: Optional[bool] = None
    tools: bool = True
    structured: bool = True
    json_schema: bool = True
    mcp: bool = True
    notes: str = ""


PROVIDER_SPECS: Dict[str, ProviderSpec] = {
    "local": ProviderSpec(
        name="local",
        label="本地 OpenAI 兼容模型（LM Studio / Ollama / vLLM 等）",
        base_url="http://127.0.0.1:1234/v1",
        base_url_envs=("PASAGENT_BACKEND_URL", "LMSTUDIO_BASE_URL"),
        api_key_envs=("PASAGENT_API_KEY", "LMSTUDIO_API_KEY"),
        model_envs=("PASAGENT_MODEL",),
        default_api_key="lm-studio",
        default_model="",
        requires_key=False,
        vision=None,
        tools=True,
        structured=True,
        json_schema=True,
        mcp=True,
        notes="视觉能力按模型名自动判断；模型名无法判断时默认允许尝试。",
    ),
    "deepseek": ProviderSpec(
        name="deepseek",
        label="DeepSeek 官方 OpenAI 兼容 API",
        base_url="https://api.deepseek.com/v1",
        base_url_envs=("DEEPSEEK_BASE_URL", "PASAGENT_DEEPSEEK_BASE_URL"),
        api_key_envs=("DEEPSEEK_API_KEY", "PASAGENT_DEEPSEEK_API_KEY"),
        model_envs=("DEEPSEEK_MODEL", "PASAGENT_DEEPSEEK_MODEL"),
        default_api_key="",
        default_model="deepseek-chat",
        requires_key=True,
        vision=False,
        tools=True,
        structured=True,
        json_schema=False,
        mcp=True,
        notes=(
            "DeepSeek 官方 API 当前为文本模型，不接收图片；"
            "json_schema 请求会自动降级为 json_object 并附加 schema 指令。"
        ),
    ),
    "openai": ProviderSpec(
        name="openai",
        label="OpenAI 官方 API",
        base_url="https://api.openai.com/v1",
        base_url_envs=("OPENAI_BASE_URL", "PASAGENT_OPENAI_BASE_URL"),
        api_key_envs=("OPENAI_API_KEY", "PASAGENT_OPENAI_API_KEY"),
        model_envs=("OPENAI_MODEL", "PASAGENT_OPENAI_MODEL"),
        default_api_key="",
        default_model="gpt-4o-mini",
        requires_key=True,
        vision=True,
        tools=True,
        structured=True,
        json_schema=True,
        mcp=True,
        notes="默认 gpt-4o-mini 支持图片；如改选纯文本模型，可用 --no-vision 覆盖。",
    ),
    "custom": ProviderSpec(
        name="custom",
        label="自定义 OpenAI 兼容端点",
        base_url="",
        base_url_envs=("PASAGENT_BACKEND_URL", "CUSTOM_LLM_BASE_URL"),
        api_key_envs=("PASAGENT_API_KEY", "CUSTOM_LLM_API_KEY"),
        model_envs=("PASAGENT_MODEL", "CUSTOM_LLM_MODEL"),
        default_api_key="",
        default_model="",
        requires_key=False,
        vision=None,
        tools=True,
        structured=True,
        json_schema=True,
        mcp=True,
        notes="需要显式提供 --backend-url 或 PASAGENT_BACKEND_URL；能力自动判断，可用 --vision/--no-vision 覆盖。",
    ),
}

PROVIDER_ALIASES: Dict[str, str] = {
    "lmstudio": "local",
    "lm-studio": "local",
    "lm_studio": "local",
    "ollama": "local",
    "vllm": "local",
    "local-openai": "local",
    "openai-compatible": "custom",
    "openai_compatible": "custom",
    "compatible": "custom",
    "ds": "deepseek",
    "openai-official": "openai",
}

DEEPSEEK_TEXT_ONLY_MODELS = {
    "deepseek-chat",
    "deepseek-reasoner",
    "deepseek-coder",
}

VISION_TRUE_HINTS = (
    "qwen3-vl",
    "qwen3vl",
    "qwen2.5-vl",
    "qwen2.5vl",
    "qwen2-vl",
    "qwen2vl",
    "qwen-vl",
    "qwenvl",
    "llava",
    "bakllava",
    "minicpm-v",
    "minicpmv",
    "internvl",
    "glm-4v",
    "glm-4.1v",
    "gemma-3",
    "gemma3",
    "phi-4-multimodal",
    "phi4-multimodal",
    "pixtral",
    "moondream",
    "florence",
    "idefics",
    "deepseek-vl",
    "gpt-4o",
    "gpt-4.1",
    "gpt-4-turbo",
    "gpt-5",
    "o1",
    "o3",
    "o4-mini",
    "vision",
    "-vl",
    "vl-",
)

VISION_FALSE_HINTS = (
    "deepseek-chat",
    "deepseek-reasoner",
    "deepseek-coder",
    "text-embedding",
    "embed",
    "rerank",
    "whisper",
    "asr",
    "bge-",
    "nomic-embed",
)


def normalize_provider_name(name: Optional[str]) -> str:
    raw = (name or "local").strip().lower()
    if not raw:
        return "local"
    mapped = PROVIDER_ALIASES.get(raw, raw)
    if mapped not in PROVIDER_SPECS:
        names = ", ".join(PROVIDER_SPECS)
        raise ProviderConfigError(f"未知 provider：{name}；可选：{names}")
    return mapped


def list_provider_names() -> List[str]:
    return list(PROVIDER_SPECS)


def _first_env(env: Mapping[str, str], names: Iterable[str]) -> str:
    for name in names:
        value = env.get(name)
        if value is not None and str(value).strip() != "":
            return str(value).strip()
    return ""


def _url_is_valid(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.hostname)


@dataclass
class ResolvedProvider:
    name: str
    label: str
    base_url: str
    api_key: str
    model: str
    spec: ProviderSpec
    env_hint: str = ""
    sources: Dict[str, str] = field(default_factory=dict)

    def public_dict(self) -> Dict[str, Any]:
        return {
            "provider": self.name,
            "label": self.label,
            "base_url": self.base_url,
            "model": self.model,
            "api_key_configured": bool(self.api_key),
            "env_hint": self.env_hint,
            "sources": dict(self.sources),
        }


@dataclass
class Capabilities:
    provider: str
    model: str
    vision: Optional[bool]
    tools: bool = True
    structured: bool = True
    json_schema: bool = True
    mcp: bool = True
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        vision_value: Any = self.vision
        if self.vision is None:
            vision_value = "auto"
        return {
            "provider": self.provider,
            "model": self.model,
            "vision": vision_value,
            "vision_capable": self.vision is True,
            "tools": self.tools,
            "structured_output": self.structured,
            "json_schema": self.json_schema,
            "mcp": self.mcp,
            "notes": list(self.notes),
        }


def resolve_provider(
    name: Optional[str] = "local",
    *,
    base_url: Optional[str] = None,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    require_api_key: bool = True,
) -> ResolvedProvider:
    """Resolve a provider preset with CLI overrides and environment variables."""
    env_map = env if env is not None else os.environ
    provider_name = normalize_provider_name(name)
    spec = PROVIDER_SPECS[provider_name]
    sources: Dict[str, str] = {}

    resolved_url = (base_url or "").strip()
    if resolved_url:
        sources["base_url"] = "cli"
    else:
        env_url = _first_env(env_map, spec.base_url_envs)
        if env_url:
            resolved_url = env_url
            sources["base_url"] = "env"
        elif spec.base_url:
            resolved_url = spec.base_url
            sources["base_url"] = "preset"
    resolved_url = resolved_url.rstrip("/")
    if not resolved_url:
        env_list = " / ".join(spec.base_url_envs) or "--backend-url"
        raise ProviderConfigError(
            f"provider={provider_name} 缺少后端地址；请传入 --backend-url 或设置环境变量 {env_list}"
        )
    if not _url_is_valid(resolved_url):
        raise ProviderConfigError(f"provider={provider_name} 后端地址无效：{resolved_url}")

    resolved_key = (api_key or "").strip()
    if resolved_key:
        sources["api_key"] = "cli"
    else:
        env_key = _first_env(env_map, spec.api_key_envs)
        if env_key:
            resolved_key = env_key
            sources["api_key"] = "env"
        elif spec.default_api_key:
            resolved_key = spec.default_api_key
            sources["api_key"] = "preset"
        else:
            sources["api_key"] = "missing"
    if require_api_key and spec.requires_key and not resolved_key:
        env_list = " / ".join(spec.api_key_envs) or "API key"
        raise ProviderConfigError(
            f"provider={provider_name} 缺少 API Key；请传入 --api-key 或设置环境变量 {env_list}"
        )

    resolved_model = (model or "").strip()
    if resolved_model:
        sources["model"] = "cli"
    else:
        env_model = _first_env(env_map, spec.model_envs)
        if env_model:
            resolved_model = env_model
            sources["model"] = "env"
        elif spec.default_model:
            resolved_model = spec.default_model
            sources["model"] = "preset"
        else:
            sources["model"] = "auto"
    env_hint = spec.api_key_envs[0] if spec.api_key_envs else ""

    return ResolvedProvider(
        name=provider_name,
        label=spec.label,
        base_url=resolved_url,
        api_key=resolved_key,
        model=resolved_model,
        spec=spec,
        env_hint=env_hint,
        sources=sources,
    )


def infer_vision_from_model(model: str) -> Optional[bool]:
    """Best-effort local model capability heuristic; None means unknown."""
    name = (model or "").strip().lower()
    if not name:
        return None
    if name in DEEPSEEK_TEXT_ONLY_MODELS:
        return False
    for marker in VISION_FALSE_HINTS:
        if marker in name:
            return False
    for marker in VISION_TRUE_HINTS:
        if marker in name:
            return True
    return None


def _record_vision(record: Mapping[str, Any]) -> Optional[bool]:
    for key in ("vision", "supports_vision", "vision_capable"):
        value = record.get(key)
        if isinstance(value, bool):
            return value
    caps = record.get("capabilities")
    if isinstance(caps, dict):
        for key in ("vision", "image_input", "multimodal"):
            value = caps.get(key)
            if isinstance(value, bool):
                return value
    if isinstance(caps, list):
        lowered = {str(x).lower() for x in caps}
        if "vision" in lowered or "image_input" in lowered or "multimodal" in lowered:
            return True
    arch = record.get("architecture")
    if isinstance(arch, dict):
        for key in ("vision", "input_modalities"):
            value = arch.get(key)
            if isinstance(value, bool):
                return value
            if isinstance(value, list) and "image" in [str(x).lower() for x in value]:
                return True
    return None


def detect_vision_from_model_records(
    records: Optional[List[Dict[str, Any]]],
    model: str,
) -> Optional[bool]:
    if not records or not model:
        return None
    for record in records:
        if not isinstance(record, dict):
            continue
        if str(record.get("id") or "") != model:
            continue
        found = _record_vision(record)
        if found is not None:
            return found
    return None


def resolve_capabilities(
    provider_name: str,
    model: str,
    *,
    model_records: Optional[List[Dict[str, Any]]] = None,
    vision_override: Optional[bool] = None,
    tools_override: Optional[bool] = None,
) -> Capabilities:
    provider = normalize_provider_name(provider_name)
    spec = PROVIDER_SPECS[provider]
    notes: List[str] = []
    if vision_override is not None:
        vision: Optional[bool] = bool(vision_override)
        notes.append("视觉能力由 --vision/--no-vision 显式指定。")
    elif spec.vision is not None:
        vision = bool(spec.vision)
        if vision:
            notes.append("该 provider 默认按视觉模型处理；非视觉模型请用 --no-vision。")
        else:
            notes.append(spec.notes or "该 provider 默认不支持图片输入。")
    else:
        from_records = detect_vision_from_model_records(model_records, model)
        if from_records is not None:
            vision = bool(from_records)
            notes.append("视觉能力来自 /models 返回的模型元数据。")
        else:
            vision = infer_vision_from_model(model)
            if vision is None:
                notes.append("模型名无法判断视觉能力：默认允许尝试，失败时请换用视觉模型。")
            elif vision:
                notes.append("视觉能力按模型名自动识别为支持。")
            else:
                notes.append("模型名显示为纯文本模型；如图片请求需要，请显式使用 --vision。")
    tools = spec.tools if tools_override is None else bool(tools_override)
    if provider == "deepseek" and vision is False:
        notes.append("DeepSeek 官方 API 不接收图片；图片请求请路由到 OpenAI 或本地视觉模型。")
    return Capabilities(
        provider=provider,
        model=model,
        vision=vision,
        tools=tools,
        structured=spec.structured,
        json_schema=spec.json_schema,
        mcp=spec.mcp,
        notes=notes,
    )


def resolve_provider_with_capabilities(
    name: Optional[str] = "local",
    *,
    base_url: Optional[str] = None,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    require_api_key: bool = True,
    vision_override: Optional[bool] = None,
    tools_override: Optional[bool] = None,
    model_records: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[ResolvedProvider, Capabilities]:
    resolved = resolve_provider(
        name,
        base_url=base_url,
        api_key=api_key,
        model=model,
        env=env,
        require_api_key=require_api_key,
    )
    caps = resolve_capabilities(
        resolved.name,
        resolved.model,
        model_records=model_records,
        vision_override=vision_override,
        tools_override=tools_override,
    )
    return resolved, caps


def provider_env_status(
    env: Optional[Mapping[str, str]] = None,
) -> List[Dict[str, Any]]:
    """Return redacted provider preset overview for --list-providers."""
    env_map = env if env is not None else os.environ
    rows: List[Dict[str, Any]] = []
    for provider_name in list_provider_names():
        spec = PROVIDER_SPECS[provider_name]
        try:
            resolved = resolve_provider(
                provider_name,
                env=env_map,
                require_api_key=False,
            )
            base_url = resolved.base_url
            model = resolved.model
            configured = not (spec.requires_key and not resolved.api_key)
        except ProviderConfigError as exc:
            base_url = ""
            model = spec.default_model
            configured = False
            rows.append({
                "provider": provider_name,
                "label": spec.label,
                "configured": configured,
                "base_url": base_url,
                "model": model,
                "api_key_env": spec.api_key_envs[0] if spec.api_key_envs else "",
                "env_hint": str(exc),
                "vision": spec.vision if spec.vision is not None else "auto",
                "tools": spec.tools,
                "structured_output": spec.structured,
                "json_schema": spec.json_schema,
                "mcp": spec.mcp,
                "notes": spec.notes,
            })
            continue
        rows.append({
            "provider": provider_name,
            "label": spec.label,
            "configured": configured,
            "base_url": base_url,
            "model": model,
            "api_key_env": spec.api_key_envs[0] if spec.api_key_envs else "",
            "vision": spec.vision if spec.vision is not None else "auto",
            "tools": spec.tools,
            "structured_output": spec.structured,
            "json_schema": spec.json_schema,
            "mcp": spec.mcp,
            "notes": spec.notes,
        })
    return rows


def parse_model_route(
    requested_model: str,
    default_provider: str,
    available_providers: Iterable[str],
) -> Tuple[str, str]:
    """Split ``provider/model`` or ``provider:model`` when prefix is known."""
    raw = (requested_model or "").strip()
    available = set(available_providers)
    if not raw:
        return normalize_provider_name(default_provider), ""
    for sep in ("/", ":"):
        if sep in raw:
            prefix, rest = raw.split(sep, 1)
            try:
                normalized = normalize_provider_name(prefix)
            except ProviderConfigError:
                continue
            if normalized in available and rest.strip():
                return normalized, rest.strip()
    return normalize_provider_name(default_provider), raw


def format_model_id(provider: str, model: str) -> str:
    provider_name = normalize_provider_name(provider)
    if model:
        return f"{provider_name}/{model}"
    return provider_name


def count_image_parts(messages: Any) -> int:
    count = 0
    if isinstance(messages, list):
        for item in messages:
            count += count_image_parts(item)
        return count
    if isinstance(messages, dict):
        if messages.get("type") in ("image_url", "input_image"):
            count += 1
        elif "image_url" in messages:
            count += 1
        else:
            for value in messages.values():
                if isinstance(value, (dict, list)):
                    count += count_image_parts(value)
    return count


def _schema_instruction(response_format: Mapping[str, Any]) -> str:
    js = response_format.get("json_schema")
    if isinstance(js, dict):
        name = str(js.get("name") or "response")
        schema = js.get("schema")
        desc = str(js.get("description") or "")
        schema_text = json.dumps(schema or {}, ensure_ascii=False)
    else:
        name = "response"
        schema = response_format.get("schema") or response_format
        desc = ""
        schema_text = json.dumps(schema, ensure_ascii=False)
    pieces = [
        "必须只输出一个合法的 JSON 值，不要输出 Markdown 代码块或额外解释。",
        f"目标名称：{name}。",
    ]
    if desc:
        pieces.append(f"说明：{desc}")
    pieces.append(f"JSON Schema：{schema_text}")
    return "\n".join(pieces)


def _append_system_instruction(
    messages: List[Dict[str, Any]],
    instruction: str,
) -> List[Dict[str, Any]]:
    new_messages = copy.deepcopy(messages)
    if new_messages and isinstance(new_messages[0], dict) and new_messages[0].get("role") == "system":
        content = new_messages[0].get("content")
        if isinstance(content, str):
            new_messages[0]["content"] = (content + "\n\n" + instruction).strip()
        elif isinstance(content, list):
            content.append({"type": "text", "text": "\n\n" + instruction})
        else:
            new_messages[0]["content"] = instruction
    else:
        new_messages.insert(0, {"role": "system", "content": instruction})
    return new_messages


def normalize_response_format(
    provider_name: str,
    response_format: Optional[Dict[str, Any]],
    messages: List[Dict[str, Any]],
    *,
    supports_json_schema: Optional[bool] = None,
) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """Translate structured output request for provider compatibility.

    DeepSeek supports json_object but not json_schema. For DeepSeek (or any
    provider with supports_json_schema=False), a json_schema request is
    converted to json_object and the schema is injected into the system
    instruction so the model still sees the exact contract.
    """
    if not response_format:
        return None, messages
    if not isinstance(response_format, dict):
        raise ProviderConfigError("response_format 必须是 JSON 对象")
    normalized = copy.deepcopy(response_format)
    provider = normalize_provider_name(provider_name)
    spec = PROVIDER_SPECS[provider]
    can_schema = spec.json_schema if supports_json_schema is None else bool(supports_json_schema)
    rf_type = str(normalized.get("type") or "").strip().lower()
    if rf_type == "json_schema" and not can_schema:
        instruction = _schema_instruction(normalized)
        return {"type": "json_object"}, _append_system_instruction(messages, instruction)
    # LM Studio's local server accepts json_schema / text but rejects the
    # OpenAI json_object type; wrap json_object as a permissive json_schema.
    if rf_type == "json_object" and provider == "local" and can_schema:
        return {
            "type": "json_schema",
            "json_schema": {
                "name": "json_response",
                "schema": {"type": "object"},
                "strict": False,
            },
        }, messages
    if rf_type == "text" and provider == "deepseek":
        return None, messages
    if rf_type not in ("json_object", "json_schema", "text"):
        raise ProviderConfigError(
            f"不支持的 response_format.type：{rf_type or '(空)'}；可选 json_object / json_schema / text"
        )
    return normalized, messages


def parse_response_format_arg(value: Optional[str]) -> Optional[Dict[str, Any]]:
    """Parse CLI --response-format value.

    Accepted forms:
    - json_object / json
    - inline JSON object string
    - @path to a JSON file containing either a full response_format object or
      a raw JSON Schema object (the latter is wrapped as json_schema).
    """
    if value is None:
        return None
    raw = value.strip()
    if not raw or raw.lower() in ("none", "off"):
        return None
    if raw.lower() in ("json_object", "json"):
        return {"type": "json_object"}
    if raw.startswith("@"):
        path = Path(raw[1:]).expanduser()
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ProviderConfigError(f"读取 response_format 文件失败：{exc}") from exc
    else:
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProviderConfigError(
                "response_format 参数需要是 json_object、JSON 字符串或 @文件"
            ) from exc
    if not isinstance(obj, dict) or not obj:
        raise ProviderConfigError("response_format 必须是 JSON 对象")
    if "type" in obj:
        return obj
    # Treat bare JSON Schema as json_schema.
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "response",
            "schema": obj,
        },
    }


def validate_structured_content(
    content: str,
    response_format: Optional[Dict[str, Any]],
) -> Tuple[bool, Any, str]:
    """Validate that model content is valid JSON when response_format is set."""
    if not response_format:
        return True, None, ""
    text = (content or "").strip()
    if not text:
        return False, None, "模型没有返回结构化内容"
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[0].strip().startswith("```"):
            text = "\n".join(lines[1:-1]).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        return False, None, f"结构化输出不是合法 JSON：{exc.msg}"
    return True, parsed, ""