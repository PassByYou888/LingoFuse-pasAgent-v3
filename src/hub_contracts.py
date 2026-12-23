#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stable contracts for the pasAgent application hub.

The hub treats models, tools, language bridges and execution environments as
replaceable connectors.  Adding a new programming language must not require
changing the agent loop or the HTTP relay; it only adds connector metadata.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List

HUB_VERSION = "0.11.0"
RISK_LEVELS = ("read", "write", "execute")


@dataclass
class ConnectorDescriptor:
    """Machine-readable description of one hub connector."""

    id: str
    kind: str
    language: str = "agnostic"
    transport: str = ""
    enabled: bool = True
    risk: str = "read"
    capabilities: List[str] = field(default_factory=lambda: ["tools"])
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class CapabilityManifest:
    """Hub capability manifest exposed to CLIs, relays and future UIs."""

    schema_version: int = 1
    kind: str = "pasagent-hub-capability-manifest"
    hub_version: str = HUB_VERSION
    workspace: str = "."
    connectors: List[ConnectorDescriptor] = field(default_factory=list)
    permission: Dict[str, Any] = field(default_factory=dict)
    model: Dict[str, Any] = field(default_factory=dict)
    context: Dict[str, Any] = field(default_factory=dict)
    orchestration: Dict[str, Any] = field(default_factory=dict)
    deployment: Dict[str, Any] = field(default_factory=dict)
    evaluation: Dict[str, Any] = field(default_factory=dict)
    chat_sessions: Dict[str, Any] = field(
        default_factory=lambda: {
            "enabled": True,
            "persistent": True,
            "api_prefix": "/api/sessions",
            "storage": "json",
            "streaming": "sse",
            "events_path": "/api/tasks/{task_id}/events",
        }
    )
    mcp_server: Dict[str, Any] = field(
        default_factory=lambda: {
            "enabled": True,
            "transports": ["stdio", "http"],
            "http_path": "/mcp",
            "protocol_version": "2025-06-18",
            "supported_protocol_versions": [
                "2025-06-18",
                "2025-03-26",
                "2024-11-05",
            ],
            "policy_enforced": True,
            "tool_source": "HubRuntime.registry",
            "resources": True,
            "resource_templates": True,
            "prompts": True,
        }
    )
    interfaces: List[str] = field(
        default_factory=lambda: [
            "cli",
            "http-relay",
            "openai-compatible",
            "mcp-server",
            "http-api",
            "sse-events",
            "tui",
        ]
    )
    extensibility: Dict[str, Any] = field(
        default_factory=lambda: {
            "language_connectors": "unbounded",
            "connector_contract": "ConnectorDescriptor",
            "tool_contract": "ToolSpec",
            "new_language_requires_core_change": False,
        }
    )

    def languages(self) -> List[str]:
        values = {
            c.language
            for c in self.connectors
            if c.enabled and c.language and c.language != "agnostic"
        }
        return sorted(values)

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["languages"] = self.languages()
        return data