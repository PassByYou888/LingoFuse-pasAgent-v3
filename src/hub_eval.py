#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Evaluation, tracing and operations metrics for the pasAgent application hub.

Provides four standard-library-only capabilities so the hub can be operated as
a production service without external observability tooling:

* structured trace records and deterministic task trajectory replay
* benchmark suites with assertions and regression gates
* task metrics: success rate, latency, token usage and priced cost
* a connector compatibility matrix derived from manifest + live health
"""

from __future__ import annotations

import json
import math
import re
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    from hub_contracts import HUB_VERSION
    from hub_orchestrator import OrchestrationError
except ImportError:  # pragma: no cover - package import fallback
    from .hub_contracts import HUB_VERSION  # type: ignore
    from .hub_orchestrator import OrchestrationError  # type: ignore


BENCHMARK_KINDS = ("agent", "workflow", "tool")
TERMINAL_TASK_STATUSES = ("succeeded", "failed", "cancelled")
TERMINAL_NODE_STATUSES = ("succeeded", "failed", "cancelled")


class EvalError(ValueError):
    """Raised when evaluation inputs or runtime state are unusable."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse_ts(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _duration_ms(start: Any, end: Any) -> Optional[float]:
    start_dt = _parse_ts(start)
    end_dt = _parse_ts(end)
    if start_dt is None or end_dt is None:
        return None
    delta = (end_dt - start_dt).total_seconds() * 1000.0
    return round(max(0.0, delta), 3)


def normalize_usage(usage: Any) -> Dict[str, int]:
    """Normalize provider token usage into prompt/completion/total counters."""
    if not isinstance(usage, dict):
        return {}
    prompt = usage.get("prompt_tokens", usage.get("input_tokens", 0))
    completion = usage.get("completion_tokens", usage.get("output_tokens", 0))
    try:
        prompt_int = max(0, int(prompt or 0))
        completion_int = max(0, int(completion or 0))
        total_int = max(0, int(usage.get("total_tokens") or 0))
    except (TypeError, ValueError):
        return {}
    if total_int <= 0:
        total_int = prompt_int + completion_int
    if prompt_int == 0 and completion_int == 0 and total_int == 0:
        return {}
    return {
        "prompt_tokens": prompt_int,
        "completion_tokens": completion_int,
        "total_tokens": total_int,
    }


def merge_usage(target: Dict[str, int], usage: Any) -> None:
    normalized = normalize_usage(usage)
    if not normalized:
        return
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        target[key] = int(target.get(key) or 0) + normalized[key]


def estimate_cost(
    usage: Any,
    provider: str,
    model: str,
    pricing: Optional[Dict[str, Dict[str, float]]],
) -> float:
    """Estimate USD cost from per-1k token rates configured for a model."""
    normalized = normalize_usage(usage)
    if not normalized or not pricing:
        return 0.0
    provider = str(provider or "")
    model = str(model or "")
    candidates = [
        f"{provider}/{model}" if provider and model else "",
        model,
        provider,
        "default",
    ]
    rate = None
    for key in candidates:
        if key and key in pricing:
            rate = pricing[key]
            break
    if not rate:
        return 0.0
    prompt_rate = float(rate.get("prompt_per_1k") or 0.0)
    completion_rate = float(rate.get("completion_per_1k") or 0.0)
    cost = (
        normalized["prompt_tokens"] / 1000.0 * prompt_rate
        + normalized["completion_tokens"] / 1000.0 * completion_rate
    )
    return round(max(0.0, cost), 6)


def _task_usage_entries(
    task: Dict[str, Any],
    default_provider: str = "",
    default_model: str = "",
) -> List[Dict[str, Any]]:
    result = task.get("result") if isinstance(task.get("result"), dict) else {}
    breakdown = result.get("model_breakdown")
    entries: List[Dict[str, Any]] = []
    if isinstance(breakdown, dict) and breakdown:
        for key, item in breakdown.items():
            if not isinstance(item, dict):
                continue
            usage = normalize_usage(item.get("usage"))
            if not usage:
                continue
            entries.append({
                "provider": str(item.get("provider") or ""),
                "model": str(item.get("model") or key),
                "usage": usage,
                "calls": int(item.get("agent_calls") or 1),
            })
        return entries
    usage = normalize_usage(result.get("usage"))
    if not usage:
        return []
    return [{
        "provider": str(result.get("provider") or default_provider or ""),
        "model": str(result.get("model") or default_model or ""),
        "usage": usage,
        "calls": 1,
    }]


def _task_totals(
    task: Dict[str, Any],
    pricing: Optional[Dict[str, Dict[str, float]]],
    default_provider: str = "",
    default_model: str = "",
) -> Dict[str, Any]:
    usage_total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    cost = 0.0
    for entry in _task_usage_entries(task, default_provider, default_model):
        merge_usage(usage_total, entry["usage"])
        cost += estimate_cost(entry["usage"], entry["provider"], entry["model"], pricing)
    return {"usage": usage_total, "cost_usd": round(cost, 6)}


def _task_result_cost(
    result: Dict[str, Any],
    pricing: Optional[Dict[str, Dict[str, float]]],
    default_provider: str = "",
    default_model: str = "",
) -> float:
    return _task_totals(
        {"result": result},
        pricing,
        default_provider,
        default_model,
    )["cost_usd"]


# ---------------------------------------------------------------------------
# Structured trace reading and trajectory replay
# ---------------------------------------------------------------------------


def _read_jsonl(path: Optional[Path], limit: int = 0) -> List[Dict[str, Any]]:
    if path is None:
        return []
    file_path = Path(path)
    if not file_path.exists() or not file_path.is_file():
        return []
    records: List[Dict[str, Any]] = []
    try:
        with file_path.open("r", encoding="utf-8") as handle:
            for line in handle:
                text = line.strip()
                if not text:
                    continue
                try:
                    item = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict):
                    records.append(item)
    except OSError as exc:
        raise EvalError(f"读取追踪数据失败：{file_path}: {exc}") from exc
    if limit and limit > 0:
        records = records[-limit:]
    return records


def read_trace(
    config: Any,
    task_id: Optional[str] = None,
    *,
    limit: int = 1000,
) -> List[Dict[str, Any]]:
    """Return structured trace records, optionally filtered to one task."""
    trace_file = getattr(config, "evaluation_trace_file", None)
    records = _read_jsonl(trace_file)
    if task_id:
        records = [
            item for item in records
            if item.get("task_id") == task_id or item.get("trace_id") == task_id
        ]
    if limit and len(records) > limit:
        records = records[-limit:]
    return records


def read_audit_events(
    config: Any,
    task_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    audit_file = getattr(config, "orchestration_audit_file", None)
    records = _read_jsonl(audit_file)
    if task_id:
        records = [item for item in records if item.get("task_id") == task_id]
    return records


def replay_task(runtime: Any, task_id: str) -> Dict[str, Any]:
    """Reconstruct a deterministic timeline and integrity report for a task."""
    orchestrator = getattr(runtime, "orchestrator", None)
    if orchestrator is None:
        raise EvalError("编排功能未启用")
    try:
        task = orchestrator.get_task(task_id)
    except OrchestrationError as exc:
        raise EvalError(str(exc)) from exc
    config = runtime.config
    audit_events = read_audit_events(config, task_id)
    trace_records = read_trace(config, task_id, limit=0)

    timeline: List[Dict[str, Any]] = []
    seq = 0
    for event in audit_events:
        seq += 1
        timeline.append({
            "ts": str(event.get("ts") or ""),
            "category": "event",
            "name": str(event.get("event") or ""),
            "detail": event.get("detail") if isinstance(event.get("detail"), dict) else {},
            "_seq": seq,
        })
    spans: List[Dict[str, Any]] = []
    metadata = task.get("metadata") if isinstance(task.get("metadata"), dict) else {}
    nodes = metadata.get("nodes") if isinstance(metadata.get("nodes"), dict) else {}
    for node_id, state in nodes.items():
        if not isinstance(state, dict):
            continue
        started_at = state.get("started_at")
        finished_at = state.get("finished_at")
        span = {
            "id": str(state.get("id") or node_id),
            "type": str(state.get("type") or ""),
            "status": str(state.get("status") or ""),
            "started_at": started_at,
            "finished_at": finished_at,
            "duration_ms": _duration_ms(started_at, finished_at),
            "error": str(state.get("error") or ""),
            "agent": str(state.get("agent") or ""),
            "tool": str(state.get("tool") or ""),
            "model": str(state.get("model") or ""),
            "provider": str(state.get("provider") or ""),
            "usage": normalize_usage(state.get("usage")),
        }
        spans.append(span)
        seq += 1
        timeline.append({
            "ts": str(started_at or finished_at or ""),
            "category": "span",
            "name": span["id"],
            "detail": {
                "type": span["type"],
                "status": span["status"],
                "duration_ms": span["duration_ms"],
            },
            "_seq": seq,
        })
    timeline.sort(key=lambda item: (str(item.get("ts") or ""), item["_seq"]))
    for item in timeline:
        item.pop("_seq", None)

    issues: List[str] = []
    event_names = [str(item.get("event") or "") for item in audit_events]
    if not audit_events:
        issues.append("缺少审计事件")
    if "task_created" not in event_names:
        issues.append("缺少 task_created 事件")
    status = str(task.get("status") or "")
    terminal_events = {
        "task_finished", "workflow_finished", "workflow_failed",
        "workflow_cancelled", "task_error",
    }
    terminal = [e for e in audit_events if str(e.get("event") or "") in terminal_events]
    if status in TERMINAL_TASK_STATUSES and not terminal:
        issues.append("终态任务缺少终止事件")
    if terminal:
        last_terminal = terminal[-1]
        event_name = str(last_terminal.get("event") or "")
        detail = last_terminal.get("detail") if isinstance(last_terminal.get("detail"), dict) else {}
        detail_status = str(detail.get("status") or "")
        expected_map = {
            "workflow_finished": "succeeded",
            "workflow_failed": "failed",
            "workflow_cancelled": "cancelled",
        }
        if event_name in expected_map and detail_status and detail_status != status:
            issues.append(
                f"终止事件状态 {detail_status} 与任务状态 {status} 不一致"
            )
        elif event_name in expected_map and not detail_status and status != expected_map[event_name]:
            issues.append(f"终止事件 {event_name} 与任务状态 {status} 不一致")
        elif event_name == "task_finished" and detail_status and detail_status != status:
            issues.append(
                f"终止事件状态 {detail_status} 与任务状态 {status} 不一致"
            )
    if task.get("started_at") and task.get("finished_at"):
        duration = _duration_ms(task.get("started_at"), task.get("finished_at"))
        if duration is None or duration < 0:
            issues.append("任务起止时间非法")
    if str(task.get("kind") or "") == "workflow" and status in TERMINAL_TASK_STATUSES:
        for node_id, state in nodes.items():
            if isinstance(state, dict) and str(state.get("status") or "") not in TERMINAL_NODE_STATUSES:
                issues.append(f"工作流节点 {node_id} 未处于终态")
    if trace_records and len(trace_records) < len(audit_events):
        issues.append(
            f"结构化追踪记录数 {len(trace_records)} 少于审计事件数 {len(audit_events)}"
        )

    default_provider = str((config.agent or {}).get("provider") or "")
    default_model = str((config.agent or {}).get("model") or "")
    totals = _task_totals(task, config.evaluation_pricing, default_provider, default_model)
    result = task.get("result") if isinstance(task.get("result"), dict) else {}
    return {
        "schema_version": 1,
        "kind": "pasagent-hub-trajectory-replay",
        "hub_version": HUB_VERSION,
        "task_id": task_id,
        "task_kind": str(task.get("kind") or ""),
        "task_name": str(task.get("name") or ""),
        "status": status,
        "ok": not issues,
        "integrity": {
            "ok": not issues,
            "issues": issues,
            "audit_event_count": len(audit_events),
            "trace_record_count": len(trace_records),
            "trace_available": bool(trace_records),
        },
        "summary": {
            "duration_ms": _duration_ms(task.get("started_at"), task.get("finished_at")),
            "attempts": int(task.get("attempts") or 0),
            "steps": int(result.get("steps") or 0),
            "usage": totals["usage"],
            "cost_usd": totals["cost_usd"],
            "model": str(result.get("model") or ""),
            "provider": str(result.get("provider") or ""),
        },
        "timeline": timeline,
        "spans": spans,
        "task": task,
    }


# ---------------------------------------------------------------------------
# Operational metrics
# ---------------------------------------------------------------------------


def _percentile(values: List[float], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int(math.ceil(ratio * len(ordered))) - 1))
    return round(ordered[index], 3)


def _aggregate_bucket() -> Dict[str, Any]:
    return {
        "total": 0,
        "succeeded": 0,
        "failed": 0,
        "cancelled": 0,
        "running": 0,
        "pending": 0,
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        "cost_usd": 0.0,
        "durations_ms": [],
    }


def _bucket_add_task(
    bucket: Dict[str, Any],
    task: Dict[str, Any],
    config: Any,
    default_provider: str,
    default_model: str,
) -> None:
    bucket["total"] += 1
    status = str(task.get("status") or "")
    if status in bucket:
        bucket[status] += 1
    totals = _task_totals(task, config.evaluation_pricing, default_provider, default_model)
    merge_usage(bucket["usage"], totals["usage"])
    bucket["cost_usd"] = round(bucket["cost_usd"] + totals["cost_usd"], 6)
    duration = _duration_ms(task.get("started_at"), task.get("finished_at"))
    if duration is not None:
        bucket["durations_ms"].append(duration)


def _bucket_finalize(bucket: Dict[str, Any]) -> Dict[str, Any]:
    durations = bucket.pop("durations_ms")
    terminal = bucket["succeeded"] + bucket["failed"] + bucket["cancelled"]
    return {
        **bucket,
        "terminal": terminal,
        "success_rate": round(bucket["succeeded"] / terminal, 6) if terminal else 0.0,
        "avg_duration_ms": round(sum(durations) / len(durations), 3) if durations else 0.0,
        "p95_duration_ms": _percentile(durations, 0.95),
        "cost_usd": round(bucket["cost_usd"], 6),
    }


def build_metrics(runtime: Any, *, limit: int = 2000) -> Dict[str, Any]:
    """Aggregate task outcome, latency, token and cost metrics."""
    orchestrator = getattr(runtime, "orchestrator", None)
    if orchestrator is None:
        raise EvalError("编排功能未启用")
    config = runtime.config
    pricing = config.evaluation_pricing
    default_provider = str((config.agent or {}).get("provider") or "")
    default_model = str((config.agent or {}).get("model") or "")
    tasks = orchestrator.store.list(limit=limit)

    overall = {
        "total": 0,
        "succeeded": 0,
        "failed": 0,
        "cancelled": 0,
        "running": 0,
        "pending": 0,
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        "cost_usd": 0.0,
        "durations_ms": [],
    }
    by_agent: Dict[str, Dict[str, Any]] = {}
    by_workflow: Dict[str, Dict[str, Any]] = {}
    by_kind: Dict[str, Dict[str, Any]] = {}
    by_model: Dict[str, Dict[str, Any]] = {}
    by_day: Dict[str, Dict[str, Any]] = {}
    failures: List[Dict[str, Any]] = []

    for task in tasks:
        _bucket_add_task(overall, task, config, default_provider, default_model)
        kind = str(task.get("kind") or "")
        _bucket_add_task(
            by_kind.setdefault(kind or "agent", _aggregate_bucket()),
            task, config, default_provider, default_model,
        )
        if kind == "workflow":
            name = str(task.get("name") or "unnamed")
            _bucket_add_task(
                by_workflow.setdefault(name, _aggregate_bucket()),
                task, config, default_provider, default_model,
            )
        else:
            name = str(task.get("agent") or "default")
            _bucket_add_task(
                by_agent.setdefault(name, _aggregate_bucket()),
                task, config, default_provider, default_model,
            )
        for entry in _task_usage_entries(task, default_provider, default_model):
            key = (
                f"{entry['provider']}/{entry['model']}"
                if entry["provider"] else (entry["model"] or "unknown")
            )
            model_bucket = by_model.setdefault(
                key,
                {
                    "provider": entry["provider"],
                    "model": entry["model"],
                    "tasks": 0,
                    "calls": 0,
                    "usage": {
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                    },
                    "cost_usd": 0.0,
                },
            )
            model_bucket["tasks"] += 1
            model_bucket["calls"] += int(entry.get("calls") or 1)
            merge_usage(model_bucket["usage"], entry["usage"])
            model_bucket["cost_usd"] = round(
                model_bucket["cost_usd"]
                + estimate_cost(entry["usage"], entry["provider"], entry["model"], pricing),
                6,
            )
        day_key = str(task.get("created_at") or "")[:10] or "unknown"
        _bucket_add_task(
            by_day.setdefault(day_key, _aggregate_bucket()),
            task, config, default_provider, default_model,
        )
        if str(task.get("status") or "") == "failed":
            failures.append({
                "id": str(task.get("id") or ""),
                "kind": kind,
                "name": str(task.get("name") or task.get("agent") or ""),
                "error": str(task.get("error") or "")[:500],
                "finished_at": task.get("finished_at"),
            })

    failures.sort(key=lambda item: str(item.get("finished_at") or ""), reverse=True)
    overall_final = _bucket_finalize(overall)
    report = {
        "schema_version": 1,
        "kind": "pasagent-hub-metrics-report",
        "hub_version": HUB_VERSION,
        "generated_at": _utc_now(),
        "workspace": str(config.workspace),
        "summary": overall_final,
        "by_agent": {k: _bucket_finalize(v) for k, v in sorted(by_agent.items())},
        "by_workflow": {k: _bucket_finalize(v) for k, v in sorted(by_workflow.items())},
        "by_kind": {k: _bucket_finalize(v) for k, v in sorted(by_kind.items())},
        "by_model": {
            k: {
                **v,
                "cost_usd": round(v["cost_usd"], 6),
            }
            for k, v in sorted(by_model.items())
        },
        "by_day": {k: _bucket_finalize(v) for k, v in sorted(by_day.items())},
        "recent_failures": failures[:10],
        "pricing_keys": sorted(pricing.keys()),
        "trace_enabled": bool(config.evaluation_enabled),
    }
    return report


# ---------------------------------------------------------------------------
# Connector compatibility matrix
# ---------------------------------------------------------------------------


def build_compat_matrix(runtime: Any) -> Dict[str, Any]:
    """Combine declared connector contracts with live health into a matrix."""
    manifest = runtime.manifest()
    health = runtime.health()
    descriptors: Dict[str, Dict[str, Any]] = {}
    raw_connectors = manifest.get("connectors")
    if isinstance(raw_connectors, list):
        for item in raw_connectors:
            if isinstance(item, dict) and item.get("id"):
                descriptors[str(item["id"])] = item

    rows: List[Dict[str, Any]] = []
    health_rows = health.get("connectors") if isinstance(health.get("connectors"), list) else []
    seen: set = set()
    for entry in health_rows:
        if not isinstance(entry, dict):
            continue
        connector_id = str(entry.get("id") or "")
        seen.add(connector_id)
        descriptor = descriptors.get(connector_id, {})
        enabled = bool(entry.get("enabled", descriptor.get("enabled", True)))
        status = str(entry.get("status") or "unknown")
        healthy = bool(entry.get("ok", status in ("up", "disabled")))
        registered = list(entry.get("registered") or [])
        rows.append({
            "id": connector_id,
            "kind": str(entry.get("kind") or descriptor.get("kind") or "unknown"),
            "language": str(entry.get("language") or descriptor.get("language") or "agnostic"),
            "transport": str(descriptor.get("transport") or ""),
            "enabled": enabled,
            "status": status,
            "healthy": healthy,
            "risk": str(descriptor.get("risk") or ""),
            "capabilities": list(descriptor.get("capabilities") or []),
            "registered_tools": registered,
            "tool_count": len(registered),
            "error": str(entry.get("error") or ""),
            "contracts": {
                "descriptor": "ConnectorDescriptor",
                "required_fields": ["id", "kind", "language", "transport", "enabled", "risk", "capabilities"],
                "tool_contract": "ToolSpec",
                "policy_audited": True,
            },
        })
    for connector_id, descriptor in descriptors.items():
        if connector_id in seen:
            continue
        rows.append({
            "id": connector_id,
            "kind": str(descriptor.get("kind") or "unknown"),
            "language": str(descriptor.get("language") or "agnostic"),
            "transport": str(descriptor.get("transport") or ""),
            "enabled": bool(descriptor.get("enabled", True)),
            "status": "not_probed",
            "healthy": False,
            "risk": str(descriptor.get("risk") or ""),
            "capabilities": list(descriptor.get("capabilities") or []),
            "registered_tools": [],
            "tool_count": 0,
            "error": "未返回健康状态",
            "contracts": {
                "descriptor": "ConnectorDescriptor",
                "required_fields": ["id", "kind", "language", "transport", "enabled", "risk", "capabilities"],
                "tool_contract": "ToolSpec",
                "policy_audited": True,
            },
        })
    rows.sort(key=lambda item: (not item["enabled"], item["id"]))
    enabled_rows = [row for row in rows if row["enabled"]]
    degraded = [row["id"] for row in enabled_rows if not row["healthy"]]
    kinds: Dict[str, int] = {}
    for row in enabled_rows:
        kinds[row["kind"]] = kinds.get(row["kind"], 0) + 1
    feature_support = {
        "tool_registration": True,
        "tool_contract": "ToolSpec",
        "connector_contract": "ConnectorDescriptor",
        "permission_audit": True,
        "mcp_stdio": any(row["kind"] == "mcp-stdio" and row["enabled"] for row in rows),
        "mcp_http": any(row["kind"] == "mcp-http" and row["enabled"] for row in rows),
        "lingofuse_bridge": any(row["kind"] == "lingofuse" and row["enabled"] for row in rows),
        "new_language_requires_core_change": False,
    }
    return {
        "schema_version": 1,
        "kind": "pasagent-hub-connector-compat-matrix",
        "hub_version": HUB_VERSION,
        "generated_at": _utc_now(),
        "workspace": str(runtime.config.workspace),
        "ok": not degraded,
        "status": "ready" if not degraded else "degraded",
        "summary": {
            "total": len(rows),
            "enabled": len(enabled_rows),
            "healthy": sum(1 for row in enabled_rows if row["healthy"]),
            "degraded": len(degraded),
            "disabled": sum(1 for row in rows if not row["enabled"]),
            "degraded_ids": degraded,
            "kinds": kinds,
            "languages": sorted({
                row["language"] for row in enabled_rows
                if row["language"] and row["language"] != "agnostic"
            }),
        },
        "feature_support": feature_support,
        "connectors": rows,
    }


# ---------------------------------------------------------------------------
# Benchmark suites and regression gates
# ---------------------------------------------------------------------------


def load_benchmark_suite(path: str | Path) -> Dict[str, Any]:
    file_path = Path(path).expanduser()
    if not file_path.exists():
        raise EvalError(f"基准套件文件不存在：{file_path}")
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EvalError(f"基准套件读取失败：{exc}") from exc
    if not isinstance(data, dict):
        raise EvalError("基准套件根节点必须是 JSON 对象")
    suite_name = str(data.get("name") or file_path.stem).strip() or file_path.stem
    cases = data.get("cases")
    if not isinstance(cases, list) or not cases:
        raise EvalError("基准套件 cases 必须是非空数组")
    normalized_cases: List[Dict[str, Any]] = []
    seen_ids: set = set()
    for index, raw in enumerate(cases):
        if not isinstance(raw, dict):
            raise EvalError(f"cases[{index}] 必须是对象")
        case_id = str(raw.get("id") or "").strip()
        if not case_id:
            raise EvalError(f"cases[{index}] 缺少 id")
        if case_id in seen_ids:
            raise EvalError(f"cases 存在重复 id：{case_id}")
        seen_ids.add(case_id)
        kind = str(raw.get("kind") or "agent").strip().lower()
        if kind not in BENCHMARK_KINDS:
            raise EvalError(f"case {case_id} 的 kind 必须是 {'/'.join(BENCHMARK_KINDS)}")
        case = dict(raw)
        case["id"] = case_id
        case["kind"] = kind
        if kind == "agent":
            prompt = str(case.get("prompt") or "").strip()
            if not prompt:
                raise EvalError(f"case {case_id} 缺少 prompt")
            case["prompt"] = prompt
            case["agent"] = str(case.get("agent") or "default").strip() or "default"
        elif kind == "workflow":
            workflow = str(case.get("workflow") or "").strip()
            if not workflow:
                raise EvalError(f"case {case_id} 缺少 workflow")
            case["workflow"] = workflow
            if not isinstance(case.get("variables") or {}, dict):
                raise EvalError(f"case {case_id} 的 variables 必须是对象")
        else:
            tool = str(case.get("tool") or "").strip()
            if not tool:
                raise EvalError(f"case {case_id} 缺少 tool")
            case["tool"] = tool
            if not isinstance(case.get("arguments") or {}, dict):
                raise EvalError(f"case {case_id} 的 arguments 必须是对象")
        expect = case.get("expect")
        if expect is not None and not isinstance(expect, dict):
            raise EvalError(f"case {case_id} 的 expect 必须是对象")
        case["expect"] = dict(expect or {})
        normalized_cases.append(case)
    return {
        "schema_version": int(data.get("schema_version") or 1),
        "name": suite_name,
        "description": str(data.get("description") or ""),
        "source_path": str(file_path.resolve()),
        "cases": normalized_cases,
    }


def _string_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value]
    return [str(value)]


def _answer_text(result: Dict[str, Any]) -> str:
    if not isinstance(result, dict):
        return ""
    answer = result.get("answer")
    if isinstance(answer, str):
        return answer
    if answer is None:
        return ""
    try:
        return json.dumps(answer, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(answer)


def _tool_call_names(result: Dict[str, Any]) -> List[str]:
    names: List[str] = []
    calls = result.get("tool_calls") if isinstance(result.get("tool_calls"), list) else []
    for call in calls:
        if isinstance(call, dict) and call.get("name"):
            names.append(str(call["name"]))
        elif isinstance(call, str):
            names.append(call)
    return names


def _check_case_expectations(
    case: Dict[str, Any],
    task_status: str,
    result: Dict[str, Any],
    duration_ms: float,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    expect = case.get("expect") or {}
    answer = _answer_text(result)
    assertions: List[Dict[str, Any]] = []

    def record(name: str, ok: bool, detail: str = "") -> None:
        assertions.append({"name": name, "ok": bool(ok), "detail": detail})

    expected_status = str(expect.get("status") or "succeeded")
    record(
        "status",
        task_status == expected_status,
        f"actual={task_status} expected={expected_status}",
    )
    ignore_case = bool(expect.get("ignore_case", False))
    haystack = answer.lower() if ignore_case else answer
    contains = _string_list(expect.get("contains"))
    if contains:
        missing = [
            item for item in contains
            if (item.lower() if ignore_case else item) not in haystack
        ]
        record("contains", not missing, f"missing={missing}" if missing else "all present")
    not_contains = _string_list(expect.get("not_contains"))
    if not_contains:
        found = [
            item for item in not_contains
            if (item.lower() if ignore_case else item) in haystack
        ]
        record(
            "not_contains",
            not found,
            f"found={found}" if found else "none present",
        )
    if "equals" in expect and expect.get("equals") is not None:
        expected_text = str(expect.get("equals"))
        actual = answer.strip()
        record("equals", actual == expected_text, f"actual={actual[:120]!r}")
    regex_list = _string_list(expect.get("regex"))
    if regex_list:
        flags = re.IGNORECASE if ignore_case else 0
        failed_patterns: List[str] = []
        for pattern in regex_list:
            try:
                if re.search(pattern, answer, flags) is None:
                    failed_patterns.append(pattern)
            except re.error as exc:
                failed_patterns.append(f"{pattern} ({exc})")
        record(
            "regex",
            not failed_patterns,
            f"failed={failed_patterns}" if failed_patterns else "all matched",
        )
    if expect.get("max_duration_ms") is not None:
        try:
            limit_ms = float(expect["max_duration_ms"])
            record("max_duration_ms", duration_ms <= limit_ms, f"actual={duration_ms} limit={limit_ms}")
        except (TypeError, ValueError):
            record("max_duration_ms", False, "invalid max_duration_ms")
    if expect.get("max_steps") is not None:
        try:
            limit_steps = int(expect["max_steps"])
            actual_steps = int(result.get("steps") or 0)
            record("max_steps", actual_steps <= limit_steps, f"actual={actual_steps} limit={limit_steps}")
        except (TypeError, ValueError):
            record("max_steps", False, "invalid max_steps")
    expected_tools = _string_list(expect.get("tool_calls_contains"))
    if expected_tools:
        names = _tool_call_names(result)
        missing_tools = [name for name in expected_tools if name not in names]
        record(
            "tool_calls_contains",
            not missing_tools,
            f"missing={missing_tools} actual={names}" if missing_tools else f"actual={names}",
        )
    error_contains = str(expect.get("error_contains") or "")
    if error_contains:
        error_text = str(result.get("error") or "")
        record("error_contains", error_contains in error_text, f"error={error_text[:120]!r}")
    failed = [item["name"] for item in assertions if not item["ok"]]
    return assertions, failed


def _run_benchmark_case(runtime: Any, case: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Run one benchmark case and return (task_like_summary, result_payload)."""
    orchestrator = runtime.orchestrator
    kind = case["kind"]
    task: Dict[str, Any]
    if kind == "agent":
        task = orchestrator.submit_agent(
            name=f"benchmark:{case['id']}",
            prompt=case["prompt"],
            agent=case.get("agent") or "default",
            metadata={
                "source": "benchmark",
                "case_id": case["id"],
                "kind": kind,
            },
            wait=True,
        )
        result = task.get("result") if isinstance(task.get("result"), dict) else {}
        return task, result
    if kind == "workflow":
        task = orchestrator.run_workflow(
            case["workflow"],
            str(case.get("input") or case.get("prompt") or ""),
            variables=case.get("variables") or {},
            wait=True,
            metadata={
                "source": "benchmark",
                "case_id": case["id"],
                "kind": kind,
            },
        )
        result = task.get("result") if isinstance(task.get("result"), dict) else {}
        return task, result
    tool_name = case["tool"]
    arguments = case.get("arguments") or {}
    raw = runtime.registry.call(tool_name, arguments, policy=runtime.policy)
    ok = bool(raw.get("ok", True)) if isinstance(raw, dict) else True
    try:
        answer = json.dumps(raw, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        answer = str(raw)
    result = {
        "ok": ok,
        "answer": answer,
        "error": str(raw.get("error") or "") if isinstance(raw, dict) and not ok else "",
        "steps": 1,
        "tool_calls": [{"name": tool_name, "arguments": arguments}],
    }
    return {
        "id": "",
        "kind": "tool",
        "name": f"tool:{tool_name}",
        "agent": "",
        "status": "succeeded" if ok else "failed",
        "result": result,
        "error": result["error"],
        "metadata": {"source": "benchmark", "case_id": case["id"], "kind": kind},
    }, result


def run_benchmark(
    runtime: Any,
    suite_path: Optional[str | Path] = None,
    *,
    output_path: Optional[str | Path] = None,
    baseline_path: Optional[str | Path] = None,
    apply_gate: bool = True,
    write_report: bool = True,
) -> Dict[str, Any]:
    """Execute a benchmark suite, evaluate assertions and apply the gate."""
    orchestrator = getattr(runtime, "orchestrator", None)
    if orchestrator is None:
        raise EvalError("编排功能未启用")
    config = runtime.config
    if suite_path is None:
        suite_file = config.evaluation_benchmark_file
    else:
        raw = Path(suite_path).expanduser()
        suite_file = raw if raw.is_absolute() else (config.workspace / raw)
    suite = load_benchmark_suite(suite_file)
    baseline: Optional[Dict[str, Any]] = None
    if baseline_path is not None:
        baseline_file = Path(baseline_path).expanduser()
        if not baseline_file.is_absolute():
            baseline_file = config.workspace / baseline_file
        if not baseline_file.exists():
            raise EvalError(f"基准基线文件不存在：{baseline_file}")
        try:
            baseline = json.loads(baseline_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise EvalError(f"基准基线读取失败：{exc}") from exc
        if not isinstance(baseline, dict):
            raise EvalError("基准基线必须是 JSON 对象")

    pricing = config.evaluation_pricing
    default_provider = str((config.agent or {}).get("provider") or "")
    default_model = str((config.agent or {}).get("model") or "")
    suite_started_at = _utc_now()
    suite_start = time.perf_counter()
    case_reports: List[Dict[str, Any]] = []
    durations: List[float] = []
    total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    total_cost = 0.0
    passed_count = 0
    for case in suite["cases"]:
        case_started_at = _utc_now()
        case_start = time.perf_counter()
        task: Dict[str, Any] = {}
        result: Dict[str, Any] = {}
        error = ""
        assertions: List[Dict[str, Any]] = []
        failed_assertions: List[str] = []
        try:
            task, result = _run_benchmark_case(runtime, case)
            task_status = str(task.get("status") or "failed")
            error = str(task.get("error") or result.get("error") or "")
        except Exception as exc:
            task_status = "error"
            error = f"{type(exc).__name__}: {exc}"
        duration_ms = round((time.perf_counter() - case_start) * 1000.0, 3)
        durations.append(duration_ms)
        try:
            assertions, failed_assertions = _check_case_expectations(
                case, task_status, result, duration_ms
            )
        except Exception as exc:  # pragma: no cover - defensive boundary
            assertions = [{
                "name": "assertion_runtime",
                "ok": False,
                "detail": f"{type(exc).__name__}: {exc}",
            }]
            failed_assertions = ["assertion_runtime"]
        if failed_assertions:
            case_status = "failed" if task_status != "error" else "error"
        else:
            case_status = "passed"
        if case_status == "passed":
            passed_count += 1
        task_totals = _task_totals(task, pricing, default_provider, default_model)
        merge_usage(total_usage, task_totals["usage"])
        case_cost = task_totals["cost_usd"]
        total_cost = round(total_cost + case_cost, 6)
        usage = normalize_usage(result.get("usage"))
        model = str(result.get("model") or "")
        provider = str(result.get("provider") or "")
        case_reports.append({
            "id": case["id"],
            "kind": case["kind"],
            "status": case_status,
            "task_id": str(task.get("id") or ""),
            "actual_status": task_status,
            "started_at": case_started_at,
            "finished_at": _utc_now(),
            "duration_ms": duration_ms,
            "assertions": assertions,
            "failed_assertions": failed_assertions,
            "error": error[:1000],
            "answer_preview": _answer_text(result)[:500],
            "steps": int(result.get("steps") or 0),
            "model": model,
            "provider": provider,
            "usage": usage,
            "cost_usd": case_cost,
        })
    suite_duration = round((time.perf_counter() - suite_start) * 1000.0, 3)
    total = len(case_reports)
    failed_count = total - passed_count
    summary = {
        "total": total,
        "passed": passed_count,
        "failed": failed_count,
        "success_rate": round(passed_count / total, 6) if total else 0.0,
        "avg_duration_ms": round(sum(durations) / len(durations), 3) if durations else 0.0,
        "p95_duration_ms": _percentile(durations, 0.95),
        "usage": total_usage,
        "cost_usd": round(total_cost, 6),
    }
    report: Dict[str, Any] = {
        "schema_version": 1,
        "kind": "pasagent-hub-benchmark-report",
        "hub_version": HUB_VERSION,
        "suite": suite["name"],
        "description": suite["description"],
        "suite_path": str(suite_file),
        "started_at": suite_started_at,
        "finished_at": _utc_now(),
        "duration_ms": suite_duration,
        "workspace": str(config.workspace),
        "summary": summary,
        "cases": case_reports,
    }
    if apply_gate:
        report["gate"] = evaluate_gate(
            report,
            config.evaluation_gate,
            baseline=baseline,
        )
    if write_report:
        report_file = _report_destination(runtime, suite["name"], output_path)
        report["report_path"] = str(report_file)
        report_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = report_file.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp_path.replace(report_file)
        if output_path is None:
            latest = config.evaluation_report_dir / "latest_benchmark.json"
            latest_tmp = latest.with_suffix(".json.tmp")
            latest_tmp.write_text(
                json.dumps(report, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            latest_tmp.replace(latest)
    return report


def _report_destination(
    runtime: Any,
    suite_name: str,
    output_path: Optional[str | Path],
) -> Path:
    if output_path is not None:
        raw = Path(output_path).expanduser()
        return raw if raw.is_absolute() else (Path.cwd() / raw).resolve()
    report_dir = Path(runtime.config.evaluation_report_dir)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", suite_name).strip("_") or "suite"
    return report_dir / f"benchmark_{safe_name}_{stamp}.json"


def compare_baseline(
    report: Dict[str, Any],
    baseline: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Compare per-case pass/fail outcomes with a previous benchmark report."""
    if not isinstance(baseline, dict):
        return {
            "available": False,
            "regressions": [],
            "improvements": [],
            "new_cases": [],
            "removed_cases": [],
        }
    old_cases = baseline.get("cases") if isinstance(baseline.get("cases"), list) else []
    new_cases = report.get("cases") if isinstance(report.get("cases"), list) else []
    old_map = {
        str(item.get("id")): str(item.get("status"))
        for item in old_cases if isinstance(item, dict) and item.get("id")
    }
    new_map = {
        str(item.get("id")): str(item.get("status"))
        for item in new_cases if isinstance(item, dict) and item.get("id")
    }
    regressions: List[str] = []
    improvements: List[str] = []
    for case_id, old_status in old_map.items():
        new_status = new_map.get(case_id)
        if old_status == "passed" and new_status != "passed":
            if new_status is None:
                regressions.append(f"{case_id}: removed")
            else:
                regressions.append(f"{case_id}: passed -> {new_status}")
        elif old_status != "passed" and new_status == "passed":
            improvements.append(case_id)
    new_cases = sorted(set(new_map) - set(old_map))
    removed_cases = sorted(set(old_map) - set(new_map))
    return {
        "available": True,
        "baseline_suite": str(baseline.get("suite") or ""),
        "baseline_finished_at": str(baseline.get("finished_at") or ""),
        "regressions": regressions,
        "improvements": improvements,
        "new_cases": new_cases,
        "removed_cases": removed_cases,
        "case_count_before": len(old_map),
        "case_count_after": len(new_map),
    }


def evaluate_gate(
    report: Dict[str, Any],
    gate_config: Optional[Dict[str, Any]],
    *,
    baseline: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Evaluate success-rate, latency, cost and regression gates."""
    gate = dict(gate_config or {})
    summary = report.get("summary") if isinstance(report.get("summary"), dict) else {}
    checks: List[Dict[str, Any]] = []

    def add_check(name: str, ok: bool, actual: Any, expected: Any) -> None:
        checks.append({
            "name": name,
            "ok": bool(ok),
            "actual": actual,
            "expected": expected,
        })

    min_success_rate = float(gate.get("min_success_rate", 1.0) or 0.0)
    success_rate = float(summary.get("success_rate") or 0.0)
    add_check(
        "min_success_rate",
        success_rate >= min_success_rate,
        success_rate,
        f">={min_success_rate}",
    )
    max_failures = int(gate.get("max_failures", 0) or 0)
    failed = int(summary.get("failed") or 0)
    add_check(
        "max_failures",
        failed <= max_failures,
        failed,
        f"<={max_failures}",
    )
    max_avg_duration_ms = float(gate.get("max_avg_duration_ms", 0.0) or 0.0)
    if max_avg_duration_ms > 0:
        avg_duration = float(summary.get("avg_duration_ms") or 0.0)
        add_check(
            "max_avg_duration_ms",
            avg_duration <= max_avg_duration_ms,
            avg_duration,
            f"<={max_avg_duration_ms}",
        )
    max_cost_usd = float(gate.get("max_cost_usd", 0.0) or 0.0)
    if max_cost_usd > 0:
        cost = float(summary.get("cost_usd") or 0.0)
        add_check(
            "max_cost_usd",
            cost <= max_cost_usd,
            cost,
            f"<={max_cost_usd}",
        )
    comparison = compare_baseline(report, baseline)
    if baseline is not None and bool(gate.get("no_regressions", True)):
        add_check(
            "no_regressions",
            not comparison.get("regressions"),
            comparison.get("regressions") or [],
            "no passed case regressed",
        )
    failed_checks = [check for check in checks if not check["ok"]]
    reasons = [
        f"{check['name']}: actual={check['actual']} expected={check['expected']}"
        for check in failed_checks
    ]
    return {
        "ok": not failed_checks,
        "checks": checks,
        "reasons": reasons,
        "baseline_comparison": comparison,
    }


def format_metrics_text(report: Dict[str, Any]) -> str:
    """Compact console summary used by the TUI."""
    summary = report.get("summary") or {}
    lines = [
        "指标总览：任务 %s，成功 %s，失败 %s，取消 %s，成功率 %.1f%%，"
        "平均耗时 %.1fms，令牌 %s，成本 $%.4f"
        % (
            summary.get("total", 0),
            summary.get("succeeded", 0),
            summary.get("failed", 0),
            summary.get("cancelled", 0),
            float(summary.get("success_rate") or 0.0) * 100.0,
            float(summary.get("avg_duration_ms") or 0.0),
            (summary.get("usage") or {}).get("total_tokens", 0),
            float(summary.get("cost_usd") or 0.0),
        )
    ]
    for name, bucket in (report.get("by_agent") or {}).items():
        lines.append(
            "  智能体 %s: total=%s ok=%s rate=%.1f%% avg=%.1fms tokens=%s"
            % (
                name,
                bucket.get("total", 0),
                bucket.get("succeeded", 0),
                float(bucket.get("success_rate") or 0.0) * 100.0,
                float(bucket.get("avg_duration_ms") or 0.0),
                (bucket.get("usage") or {}).get("total_tokens", 0),
            )
        )
    for name, bucket in (report.get("by_workflow") or {}).items():
        lines.append(
            "  工作流 %s: total=%s ok=%s rate=%.1f%% avg=%.1fms tokens=%s"
            % (
                name,
                bucket.get("total", 0),
                bucket.get("succeeded", 0),
                float(bucket.get("success_rate") or 0.0) * 100.0,
                float(bucket.get("avg_duration_ms") or 0.0),
                (bucket.get("usage") or {}).get("total_tokens", 0),
            )
        )
    return "\n".join(lines)


def format_compat_text(matrix: Dict[str, Any]) -> str:
    """Compact console summary used by the TUI."""
    summary = matrix.get("summary") or {}
    lines = [
        "连接器兼容矩阵：状态 %s，启用 %s，健康 %s，降级 %s，禁用 %s"
        % (
            matrix.get("status"),
            summary.get("enabled", 0),
            summary.get("healthy", 0),
            summary.get("degraded", 0),
            summary.get("disabled", 0),
        )
    ]
    for row in matrix.get("connectors") or []:
        lines.append(
            "  - %s [%s/%s] %s tools=%s%s"
            % (
                row.get("id"),
                row.get("kind"),
                row.get("language"),
                row.get("status"),
                row.get("tool_count", 0),
                f" error={row.get('error')}" if row.get("error") else "",
            )
        )
    return "\n".join(lines)