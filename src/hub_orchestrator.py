#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Auditable task orchestration, workflows and sub-agents for pasAgent Hub.

This module provides the Phase 4 orchestration layer:

* persistent task records + JSONL audit trail under the Hub state directory
* background agent tasks with wait / cancel / resume
* named sub-agent descriptors (concurrency limited by the orchestrator)
* a small workflow DAG with parallel ready nodes and template variables
* orchestration tools exposed to local agents (gated by permission policy)

Scheduling and event triggers live in ``hub_triggers.py``.
"""

from __future__ import annotations

import copy
import json
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

try:
    from agent_tools import ToolRegistry, ToolSpec
    from hub_events import TaskEventBus
except ImportError:  # pragma: no cover - package import fallback
    from .agent_tools import ToolRegistry, ToolSpec  # type: ignore
    from .hub_events import TaskEventBus  # type: ignore


TERMINAL_STATUSES = ("succeeded", "failed", "cancelled")
NODE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_\-]{0,63}$")
VAR_PATTERN = re.compile(r"{{\s*([A-Za-z0-9_.\-]+)\s*}}")
MAX_STORED_TEXT = 20000


class OrchestrationError(RuntimeError):
    """Raised for orchestration API misuse."""


class WorkflowError(OrchestrationError):
    """Raised for invalid workflow definitions or template errors."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _stringify(value: Any) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _sanitize(value: Any, *, depth: int = 0) -> Any:
    """Return a JSON-safe copy with bounded strings/depth."""
    if depth > 8:
        return _stringify(value)[:500]
    if isinstance(value, str):
        if len(value) > MAX_STORED_TEXT:
            return value[:MAX_STORED_TEXT] + "\n...(truncated)"
        return value
    if isinstance(value, dict):
        return {
            str(key): _sanitize(item, depth=depth + 1)
            for key, item in list(value.items())[:200]
        }
    if isinstance(value, (list, tuple)):
        return [_sanitize(item, depth=depth + 1) for item in list(value)[:200]]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _stringify(value)[:MAX_STORED_TEXT]


def _compact_agent_result(data: Dict[str, Any]) -> Dict[str, Any]:
    tool_calls = data.get("tool_calls")
    if not isinstance(tool_calls, list):
        tool_calls = []
    compact = {
        "ok": bool(data.get("ok")),
        "answer": _sanitize(str(data.get("answer") or "")),
        "error": _sanitize(str(data.get("error") or ""))[:2000],
        "steps": int(data.get("steps") or 0),
        "tool_calls": _sanitize(tool_calls[:50]),
        "model": str(data.get("model") or ""),
        "provider": str(data.get("provider") or ""),
    }
    usage = _normalize_usage(data.get("usage"))
    if usage:
        compact["usage"] = usage
    if isinstance(data.get("session"), dict):
        compact["session"] = _sanitize(data["session"])
    return compact


def _normalize_usage(usage: Any) -> Dict[str, int]:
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


def _merge_usage(target: Dict[str, int], usage: Any) -> None:
    normalized = _normalize_usage(usage)
    if not normalized:
        return
    target["prompt_tokens"] = int(target.get("prompt_tokens") or 0) + normalized["prompt_tokens"]
    target["completion_tokens"] = int(target.get("completion_tokens") or 0) + normalized["completion_tokens"]
    target["total_tokens"] = int(target.get("total_tokens") or 0) + normalized["total_tokens"]


def _agent_result_to_dict(result: Any) -> Dict[str, Any]:
    if hasattr(result, "to_dict"):
        try:
            data = result.to_dict()
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    if isinstance(result, dict):
        return result
    return {
        "ok": bool(getattr(result, "ok", False)),
        "answer": str(getattr(result, "answer", "") or ""),
        "error": str(getattr(result, "error", "") or ""),
        "steps": int(getattr(result, "steps", 0) or 0),
        "tool_calls": getattr(result, "tool_calls", []) or [],
    }


# ---------------------------------------------------------------------------
# Auditable storage
# ---------------------------------------------------------------------------


class TaskStore:
    """Persistent task records with an append-only JSONL audit trail."""

    def __init__(
        self,
        directory: Path,
        audit_file: Path,
        trace_file: Optional[Path] = None,
    ) -> None:
        self.directory = Path(directory)
        self.audit_file = Path(audit_file)
        self.trace_file = Path(trace_file) if trace_file else None
        self.directory.mkdir(parents=True, exist_ok=True)
        self.audit_file.parent.mkdir(parents=True, exist_ok=True)
        if self.trace_file is not None:
            self.trace_file.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _task_path(self, task_id: str) -> Path:
        if not isinstance(task_id, str) or not NODE_ID_PATTERN.match(task_id):
            raise OrchestrationError(f"非法任务 ID：{task_id!r}")
        return self.directory / f"{task_id}.json"

    def _write_record(self, record: Dict[str, Any]) -> None:
        path = self._task_path(record["id"])
        tmp_path = path.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(record, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp_path.replace(path)

    def create(
        self,
        *,
        kind: str,
        name: str,
        prompt: str = "",
        agent: str = "",
        parent_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        now = _utc_now()
        task_id = f"task_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:8]}"
        record: Dict[str, Any] = {
            "id": task_id,
            "kind": kind,
            "name": name,
            "prompt": prompt,
            "agent": agent,
            "parent_id": parent_id,
            "status": "pending",
            "created_at": now,
            "started_at": None,
            "finished_at": None,
            "attempts": 0,
            "cancel_requested": False,
            "result": None,
            "error": "",
            "metadata": _sanitize(metadata or {}),
        }
        with self._lock:
            self._write_record(record)
            self._append_event(task_id, "task_created", {"kind": kind, "name": name})
            return copy.deepcopy(record)

    def get(self, task_id: str) -> Dict[str, Any]:
        with self._lock:
            path = self._task_path(task_id)
            if not path.exists():
                raise OrchestrationError(f"任务不存在：{task_id}")
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:
                raise OrchestrationError(f"任务记录读取失败：{task_id}: {exc}") from exc
            return copy.deepcopy(record)

    def update(self, task_id: str, **fields: Any) -> Dict[str, Any]:
        with self._lock:
            record = self.get(task_id)
            for key, value in fields.items():
                record[key] = _sanitize(value)
            self._write_record(record)
            return copy.deepcopy(record)

    def list(self, limit: int = 50, status: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            records: List[Dict[str, Any]] = []
            for path in self.directory.glob("task_*.json"):
                try:
                    record = json.loads(path.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if not isinstance(record, dict) or "id" not in record:
                    continue
                if status and record.get("status") != status:
                    continue
                records.append(record)
            records.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
            if limit and limit > 0:
                records = records[:limit]
            return copy.deepcopy(records)

    def record_event(self, task_id: str, event: str, detail: Optional[Dict[str, Any]] = None) -> None:
        with self._lock:
            self._append_event(task_id, event, detail or {})

    def _append_event(self, task_id: str, event: str, detail: Dict[str, Any]) -> None:
        line = {
            "ts": _utc_now(),
            "task_id": task_id,
            "event": event,
            "detail": _sanitize(detail),
        }
        with self.audit_file.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(line, ensure_ascii=False) + "\n")
        if self.trace_file is not None:
            trace = {
                "schema_version": 1,
                "kind": "pasagent-hub-span",
                "trace_id": task_id,
                "task_id": task_id,
                "event": event,
                "ts": line["ts"],
                "attributes": line["detail"],
                "source": "orchestrator",
            }
            with self.trace_file.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(trace, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# Workflow validation and templates
# ---------------------------------------------------------------------------


def validate_workflow(name: str, definition: Any) -> List[Dict[str, Any]]:
    """Validate and return normalized node definitions for a workflow."""
    if not isinstance(definition, dict):
        raise WorkflowError(f"工作流 {name} 定义必须是对象")
    nodes = definition.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        raise WorkflowError(f"工作流 {name} 至少需要一个节点")
    normalized: List[Dict[str, Any]] = []
    node_ids: List[str] = []
    seen: set = set()
    for raw in nodes:
        if not isinstance(raw, dict):
            raise WorkflowError(f"工作流 {name} 节点必须是对象")
        node_id = raw.get("id")
        if not isinstance(node_id, str) or not NODE_ID_PATTERN.match(node_id):
            raise WorkflowError(f"工作流 {name} 节点 ID 非法：{node_id!r}")
        if node_id in seen:
            raise WorkflowError(f"工作流 {name} 节点 ID 重复：{node_id}")
        seen.add(node_id)
        node_ids.append(node_id)
        node_type = raw.get("type") or "agent"
        if node_type not in ("agent", "tool"):
            raise WorkflowError(f"工作流 {name} 节点 {node_id} 类型不支持：{node_type}")
        depends_on = raw.get("depends_on") or []
        if isinstance(depends_on, str):
            depends_on = [depends_on]
        if not isinstance(depends_on, list) or not all(isinstance(dep, str) for dep in depends_on):
            raise WorkflowError(f"工作流 {name} 节点 {node_id} depends_on 必须是字符串列表")
        if len(set(depends_on)) != len(depends_on):
            raise WorkflowError(f"工作流 {name} 节点 {node_id} depends_on 有重复项")
        node: Dict[str, Any] = {
            "id": node_id,
            "type": node_type,
            "depends_on": list(depends_on),
        }
        if node_type == "agent":
            prompt = raw.get("prompt")
            if not isinstance(prompt, str) or not prompt.strip():
                raise WorkflowError(f"工作流 {name} 节点 {node_id} 缺少 prompt")
            node["prompt"] = prompt
            node["agent"] = raw.get("agent") or "default"
        else:
            tool_name = raw.get("tool")
            if not isinstance(tool_name, str) or not tool_name.strip():
                raise WorkflowError(f"工作流 {name} 节点 {node_id} 缺少 tool")
            arguments = raw.get("arguments") or {}
            if not isinstance(arguments, dict):
                raise WorkflowError(f"工作流 {name} 节点 {node_id} arguments 必须是对象")
            node["tool"] = tool_name
            node["arguments"] = arguments
        normalized.append(node)
    node_set = set(node_ids)
    for node in normalized:
        for dep in node["depends_on"]:
            if dep == node["id"]:
                raise WorkflowError(f"工作流 {name} 节点 {node['id']} 不能依赖自身")
            if dep not in node_set:
                raise WorkflowError(f"工作流 {name} 节点 {node['id']} 依赖不存在的节点：{dep}")
    # Cycle detection via Kahn's algorithm.
    indegree = {node["id"]: len(node["depends_on"]) for node in normalized}
    dependents: Dict[str, List[str]] = {node["id"]: [] for node in normalized}
    for node in normalized:
        for dep in node["depends_on"]:
            dependents[dep].append(node["id"])
    queue = [node_id for node_id, degree in indegree.items() if degree == 0]
    visited = 0
    while queue:
        current = queue.pop(0)
        visited += 1
        for nxt in dependents[current]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)
    if visited != len(normalized):
        raise WorkflowError(f"工作流 {name} 存在依赖环")
    return normalized


def _lookup_context(path: str, context: Dict[str, Any]) -> Any:
    current: Any = context
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            raise WorkflowError(f"模板变量不存在：{path}")
    return current


def render_text(text: str, context: Dict[str, Any]) -> str:
    if not isinstance(text, str) or "{{" not in text:
        return text
    def replace(match: re.Match) -> str:
        return _stringify(_lookup_context(match.group(1), context))
    return VAR_PATTERN.sub(replace, text)


def render_value(value: Any, context: Dict[str, Any]) -> Any:
    if isinstance(value, str):
        full = VAR_PATTERN.fullmatch(value.strip())
        if full:
            return _lookup_context(full.group(1), context)
        return render_text(value, context)
    if isinstance(value, dict):
        return {key: render_value(item, context) for key, item in value.items()}
    if isinstance(value, list):
        return [render_value(item, context) for item in value]
    return value


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


class Orchestrator:
    """Task orchestration, DAG workflows and sub-agent execution."""

    def __init__(
        self,
        workspace: Path,
        *,
        agent_factory: Callable[[str], Any],
        tool_registry: ToolRegistry,
        policy: Any = None,
        tasks_dir: Optional[Path] = None,
        audit_file: Optional[Path] = None,
        trace_file: Optional[Path] = None,
        subagents: Optional[Dict[str, Dict[str, Any]]] = None,
        workflows: Optional[Dict[str, Dict[str, Any]]] = None,
        max_parallel_tasks: int = 4,
        max_parallel_nodes: int = 4,
        chat_sessions: Optional[Any] = None,
    ) -> None:
        self.workspace = Path(workspace).resolve()
        self.agent_factory = agent_factory
        self.registry = tool_registry
        self.policy = policy
        self.chat_sessions = chat_sessions
        state_root = self.workspace / ".pasagent"
        self.store = TaskStore(
            tasks_dir or (state_root / "tasks"),
            audit_file or (state_root / "orchestration.jsonl"),
            trace_file,
        )
        self.subagents: Dict[str, Dict[str, Any]] = copy.deepcopy(subagents or {})
        self.workflows: Dict[str, Dict[str, Any]] = copy.deepcopy(workflows or {})
        for workflow_name, definition in self.workflows.items():
            validate_workflow(workflow_name, definition)
        self.max_parallel_tasks = max(1, int(max_parallel_tasks or 1))
        self.max_parallel_nodes = max(1, int(max_parallel_nodes or 1))
        self._semaphore = threading.BoundedSemaphore(self.max_parallel_tasks)
        self._lock = threading.RLock()
        self._cancel_events: Dict[str, threading.Event] = {}
        self._done_events: Dict[str, threading.Event] = {}
        self._threads: Dict[str, threading.Thread] = {}
        self.events = TaskEventBus()

    # -- streaming events --------------------------------------------------

    def _publish_event(self, task_id: str, event_type: str, **fields: Any) -> None:
        payload: Dict[str, Any] = {"type": event_type}
        for key, value in fields.items():
            if value is not None:
                payload[key] = _sanitize(value)
        try:
            self.events.publish(task_id, payload)
        except Exception:
            # Streaming progress must never break task execution.
            pass

    def _agent_event_sink(
        self,
        task_id: str,
        *,
        session_id: str = "",
    ) -> Callable[[Dict[str, Any]], None]:
        """Translate LocalAgent progress callbacks into bounded Hub events."""

        def on_event(event: Dict[str, Any]) -> None:
            if not isinstance(event, dict):
                return
            etype = str(event.get("type") or "")
            extra: Dict[str, Any] = {}
            if session_id:
                extra["session_id"] = session_id
            if etype in ("content", "reasoning"):
                text = str(event.get("text") or "")
                if text:
                    self._publish_event(task_id, etype, text=text, **extra)
            elif etype == "stage":
                self._publish_event(
                    task_id,
                    "stage",
                    step=int(event.get("step") or 0),
                    max_steps=int(event.get("max_steps") or 0),
                    tools=bool(event.get("tools")),
                    provider=str(event.get("provider") or ""),
                    model=str(event.get("model") or ""),
                    **extra,
                )
            elif etype == "tool_call":
                self._publish_event(
                    task_id,
                    "tool_call",
                    name=str(event.get("name") or ""),
                    arguments=event.get("arguments"),
                    step=event.get("step"),
                    **extra,
                )
            elif etype == "tool_result":
                self._publish_event(
                    task_id,
                    "tool_result",
                    name=str(event.get("name") or ""),
                    ok=bool(event.get("ok")),
                    preview=str(event.get("preview") or "")[:600],
                    step=event.get("step"),
                    **extra,
                )
            elif etype == "error":
                self._publish_event(
                    task_id,
                    "agent_error",
                    message=str(event.get("message") or "")[:1200],
                    **extra,
                )
            elif etype == "turn_end":
                result = event.get("result")
                if not isinstance(result, dict):
                    result = {}
                self._publish_event(
                    task_id,
                    "turn_end",
                    ok=bool(result.get("ok")),
                    steps=int(result.get("steps") or 0),
                    error=str(result.get("error") or "")[:600],
                    **extra,
                )

        return on_event

    # -- sub-agents -------------------------------------------------------

    def _validate_agent_name(self, agent_name: str) -> str:
        name = (agent_name or "default").strip() or "default"
        if name != "default" and name not in self.subagents:
            raise OrchestrationError(f"未知子智能体：{name}")
        return name

    def list_subagents(self) -> Dict[str, Dict[str, Any]]:
        summary: Dict[str, Dict[str, Any]] = {
            "default": {"name": "default", "description": "Hub 默认智能体"}
        }
        for name, spec in self.subagents.items():
            summary[name] = {
                "name": name,
                "description": str(spec.get("description") or ""),
                "model": str(spec.get("model") or ""),
                "profile": str(spec.get("profile") or ""),
                "tools": list(spec.get("tools") or []),
            }
        return summary

    # -- task primitives --------------------------------------------------

    def _call_agent_once(
        self,
        prompt: str,
        agent_name: str,
        cancel_event: threading.Event,
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        name = self._validate_agent_name(agent_name)
        agent = self.agent_factory(name)
        if agent is None:
            raise OrchestrationError(f"无法创建子智能体：{name}")
        try:
            run_turn = getattr(agent, "run_turn")
            try:
                kwargs: Dict[str, Any] = {"cancel_event": cancel_event}
                if on_event is not None:
                    kwargs["on_event"] = on_event
                result = run_turn(prompt, **kwargs)
            except TypeError as exc:
                if "cancel_event" not in str(exc) and "on_event" not in str(exc):
                    raise
                result = run_turn(prompt)
            return _compact_agent_result(_agent_result_to_dict(result))
        finally:
            close = getattr(agent, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass

    def submit_agent(
        self,
        name: str,
        prompt: str,
        agent: str = "default",
        *,
        parent_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        wait: bool = False,
    ) -> Dict[str, Any]:
        if not isinstance(prompt, str) or not prompt.strip():
            raise OrchestrationError("任务 prompt 不能为空")
        agent_name = self._validate_agent_name(agent)
        record = self.store.create(
            kind="agent",
            name=(name or prompt[:60]).strip()[:120],
            prompt=prompt,
            agent=agent_name,
            parent_id=parent_id,
            metadata=metadata,
        )
        return self._start_new_task(
            record,
            lambda cancel: self._run_agent_task(record["id"], prompt, agent_name, cancel),
            wait=wait,
        )

    def submit_chat(
        self,
        session_id: str,
        prompt: str,
        agent: str = "default",
        *,
        metadata: Optional[Dict[str, Any]] = None,
        wait: bool = True,
    ) -> Dict[str, Any]:
        """Submit one user message to a persistent multi-turn chat session."""
        if self.chat_sessions is None:
            raise OrchestrationError("多轮会话未启用")
        if not isinstance(prompt, str) or not prompt.strip():
            raise OrchestrationError("任务 prompt 不能为空")
        agent_name = self._validate_agent_name(agent)
        session = self.chat_sessions.get(session_id)
        task_meta = dict(metadata or {})
        task_meta["session_id"] = session["id"]
        task_meta["session_title"] = session.get("title") or ""
        task_meta["turn"] = int(session.get("turn_count") or 0) + 1
        record = self.store.create(
            kind="chat",
            name=(session.get("title") or prompt[:60]).strip()[:120],
            prompt=prompt,
            agent=agent_name,
            metadata=task_meta,
        )
        task_id = record["id"]
        return self._start_new_task(
            record,
            lambda cancel: self._run_chat_task(
                task_id, session["id"], prompt, agent_name, cancel
            ),
            wait=wait,
        )

    def _run_chat_task(
        self,
        task_id: str,
        session_id: str,
        prompt: str,
        agent_name: str,
        cancel_event: threading.Event,
    ) -> None:
        existing = self.store.get(task_id)
        attempts = int(existing.get("attempts") or 0) + 1
        meta = dict(existing.get("metadata") or {})
        self.store.update(
            task_id,
            status="running",
            started_at=_utc_now(),
            attempts=attempts,
            cancel_requested=False,
            finished_at=None,
            error="",
            result=None,
        )
        self.store.record_event(
            task_id,
            "task_started",
            {"agent": agent_name, "attempt": attempts, "session_id": session_id},
        )
        self._publish_event(
            task_id,
            "task_started",
            agent=agent_name,
            attempt=attempts,
            session_id=session_id,
            kind="chat",
        )
        try:
            assert self.chat_sessions is not None
            raw_result = self.chat_sessions.run_turn(
                session_id,
                prompt,
                agent_name,
                self.agent_factory,
                cancel_event=cancel_event,
                on_event=self._agent_event_sink(task_id, session_id=session_id),
                task_id=task_id,
            )
            data = _compact_agent_result(raw_result)
        except Exception as exc:
            cancelled = cancel_event.is_set()
            status = "cancelled" if cancelled else "failed"
            error = "任务已取消" if cancelled else f"{type(exc).__name__}: {exc}"
            self.store.update(
                task_id,
                status=status,
                finished_at=_utc_now(),
                result=None,
                error=error,
            )
            self.store.record_event(task_id, "task_finished", {"status": status, "error": error})
            self._publish_event(
                task_id,
                "task_finished",
                status=status,
                error=error,
                session_id=session_id,
            )
            return
        if cancel_event.is_set():
            status = "cancelled"
            error = "任务已取消"
        elif data.get("ok"):
            status = "succeeded"
            error = ""
        else:
            status = "failed"
            error = str(data.get("error") or "智能体执行失败")
        session_summary = data.get("session")
        if isinstance(session_summary, dict):
            meta["session_summary"] = session_summary
        self.store.update(
            task_id,
            status=status,
            finished_at=_utc_now(),
            result=data,
            error=error,
            metadata=meta,
        )
        self.store.record_event(
            task_id,
            "task_finished",
            {
                "status": status,
                "steps": data.get("steps", 0),
                "error": error,
                "session_id": session_id,
            },
        )
        self._publish_event(
            task_id,
            "task_finished",
            status=status,
            steps=int(data.get("steps") or 0),
            error=error,
            session_id=session_id,
            answer=str(data.get("answer") or ""),
        )

    def _run_agent_task(
        self,
        task_id: str,
        prompt: str,
        agent_name: str,
        cancel_event: threading.Event,
    ) -> None:
        existing = self.store.get(task_id)
        attempts = int(existing.get("attempts") or 0) + 1
        self.store.update(
            task_id,
            status="running",
            started_at=_utc_now(),
            attempts=attempts,
            cancel_requested=False,
            finished_at=None,
            error="",
            result=None,
        )
        self.store.record_event(task_id, "task_started", {"agent": agent_name, "attempt": attempts})
        self._publish_event(
            task_id,
            "task_started",
            agent=agent_name,
            attempt=attempts,
            kind="agent",
        )
        try:
            data = self._call_agent_once(
                prompt,
                agent_name,
                cancel_event,
                on_event=self._agent_event_sink(task_id),
            )
        except Exception as exc:
            cancelled = cancel_event.is_set()
            status = "cancelled" if cancelled else "failed"
            error = "任务已取消" if cancelled else f"{type(exc).__name__}: {exc}"
            self.store.update(
                task_id,
                status=status,
                finished_at=_utc_now(),
                result=None,
                error=error,
            )
            self.store.record_event(task_id, "task_finished", {"status": status, "error": error})
            self._publish_event(task_id, "task_finished", status=status, error=error)
            return
        if cancel_event.is_set():
            status = "cancelled"
            error = "任务已取消"
        elif data.get("ok"):
            status = "succeeded"
            error = ""
        else:
            status = "failed"
            error = str(data.get("error") or "智能体执行失败")
        self.store.update(
            task_id,
            status=status,
            finished_at=_utc_now(),
            result=data,
            error=error,
        )
        self.store.record_event(
            task_id,
            "task_finished",
            {"status": status, "steps": data.get("steps", 0), "error": error},
        )
        self._publish_event(
            task_id,
            "task_finished",
            status=status,
            steps=int(data.get("steps") or 0),
            error=error,
            answer=str(data.get("answer") or ""),
        )

    def run_workflow(
        self,
        workflow_name: str,
        input_text: str = "",
        *,
        variables: Optional[Dict[str, Any]] = None,
        wait: bool = False,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if workflow_name not in self.workflows:
            raise WorkflowError(f"未知工作流：{workflow_name}")
        definition = self.workflows[workflow_name]
        validate_workflow(workflow_name, definition)
        task_meta = {
            "workflow": workflow_name,
            "input_text": input_text,
            "variables": _sanitize(variables or {}),
            "nodes": {},
        }
        if metadata:
            for key, value in metadata.items():
                if key not in task_meta:
                    task_meta[key] = value
        record = self.store.create(
            kind="workflow",
            name=workflow_name,
            prompt=input_text,
            metadata=task_meta,
        )
        return self._start_new_task(
            record,
            lambda cancel: self._execute_workflow_task(
                record["id"], workflow_name, input_text, variables or {}, cancel
            ),
            wait=wait,
        )

    def _run_node(
        self,
        node: Dict[str, Any],
        context: Dict[str, Any],
        cancel_event: threading.Event,
    ) -> Dict[str, Any]:
        started = _utc_now()
        node_type = node["type"]
        if cancel_event.is_set():
            return {
                "id": node["id"],
                "type": node_type,
                "status": "cancelled",
                "ok": False,
                "error": "任务已取消",
                "started_at": started,
                "finished_at": _utc_now(),
            }
        try:
            if node_type == "agent":
                prompt = render_text(node.get("prompt") or "", context)
                agent_name = self._validate_agent_name(str(node.get("agent") or "default"))
                data = self._call_agent_once(prompt, agent_name, cancel_event)
                if cancel_event.is_set():
                    status = "cancelled"
                    error = "任务已取消"
                elif data.get("ok"):
                    status = "succeeded"
                    error = ""
                else:
                    status = "failed"
                    error = str(data.get("error") or "智能体节点失败")
                return {
                    "id": node["id"],
                    "type": "agent",
                    "agent": agent_name,
                    "status": status,
                    "ok": status == "succeeded",
                    "answer": data.get("answer", ""),
                    "error": error,
                    "model": str(data.get("model") or ""),
                    "provider": str(data.get("provider") or ""),
                    "usage": _normalize_usage(data.get("usage")),
                    "started_at": started,
                    "finished_at": _utc_now(),
                }
            tool_name = str(node.get("tool") or "")
            arguments = render_value(node.get("arguments") or {}, context)
            if not isinstance(arguments, dict):
                arguments = {}
            raw_result = self.registry.call(tool_name, arguments, policy=self.policy)
            result = _sanitize(raw_result)
            if cancel_event.is_set():
                status = "cancelled"
                error = "任务已取消"
            elif isinstance(raw_result, dict) and not raw_result.get("ok", True):
                status = "failed"
                error = str(raw_result.get("error") or "工具节点失败")
            else:
                status = "succeeded"
                error = ""
            return {
                "id": node["id"],
                "type": "tool",
                "tool": tool_name,
                "status": status,
                "ok": status == "succeeded",
                "result": result,
                "error": error,
                "started_at": started,
                "finished_at": _utc_now(),
            }
        except Exception as exc:
            cancelled = cancel_event.is_set()
            return {
                "id": node["id"],
                "type": node_type,
                "status": "cancelled" if cancelled else "failed",
                "ok": False,
                "error": "任务已取消" if cancelled else f"{type(exc).__name__}: {exc}",
                "started_at": started,
                "finished_at": _utc_now(),
            }

    def _save_workflow_nodes(
        self,
        task_id: str,
        node_states: Dict[str, Dict[str, Any]],
    ) -> None:
        task = self.store.get(task_id)
        meta = dict(task.get("metadata") or {})
        meta["nodes"] = node_states
        self.store.update(task_id, metadata=meta)

    def _execute_workflow_task(
        self,
        task_id: str,
        workflow_name: str,
        input_text: str,
        variables: Dict[str, Any],
        cancel_event: threading.Event,
    ) -> None:
        definition = self.workflows.get(workflow_name)
        if definition is None:
            self.store.update(
                task_id,
                status="failed",
                finished_at=_utc_now(),
                error=f"未知工作流：{workflow_name}",
            )
            return
        nodes = validate_workflow(workflow_name, definition)
        nodes_by_id = {node["id"]: node for node in nodes}
        existing = self.store.get(task_id)
        attempts = int(existing.get("attempts") or 0) + 1
        meta_in = dict(existing.get("metadata") or {})
        node_states: Dict[str, Dict[str, Any]] = dict(meta_in.get("nodes") or {})
        # Keep only succeeded states from a previous attempt; everything else reruns.
        for node_id in list(node_states):
            state = node_states.get(node_id)
            if not isinstance(state, dict) or state.get("status") != "succeeded":
                node_states.pop(node_id, None)
            elif node_id not in nodes_by_id:
                node_states.pop(node_id, None)
        self.store.update(
            task_id,
            status="running",
            started_at=_utc_now(),
            attempts=attempts,
            cancel_requested=False,
            finished_at=None,
            error="",
            result=None,
            metadata={**meta_in, "nodes": node_states},
        )
        self.store.record_event(
            task_id,
            "workflow_started",
            {"workflow": workflow_name, "attempt": attempts, "nodes": len(nodes)},
        )

        context_base: Dict[str, Any] = {
            "input": input_text,
            "nodes": {},
        }
        for key, value in (variables or {}).items():
            if key not in context_base:
                context_base[key] = value

        def build_context() -> Dict[str, Any]:
            ctx = dict(context_base)
            ctx["nodes"] = copy.deepcopy(node_states)
            return ctx

        while True:
            if cancel_event.is_set():
                self._save_workflow_nodes(task_id, node_states)
                self.store.update(
                    task_id,
                    status="cancelled",
                    finished_at=_utc_now(),
                    error="任务已取消",
                )
                self.store.record_event(task_id, "workflow_cancelled", {})
                return
            pending = [node for node in nodes if node["id"] not in node_states]
            if not pending:
                break
            ready = [
                node for node in pending
                if all(dep in node_states and node_states[dep].get("status") == "succeeded"
                       for dep in node["depends_on"])
            ]
            # If pending nodes exist but none are ready, a dependency failed earlier.
            if not ready:
                failed_detail = {
                    node["id"]: node_states.get(node["id"], {}).get("status", "missing")
                    for node in pending
                }
                error = f"工作流依赖未满足：{failed_detail}"
                self._save_workflow_nodes(task_id, node_states)
                self.store.update(
                    task_id,
                    status="failed",
                    finished_at=_utc_now(),
                    error=error,
                )
                self.store.record_event(task_id, "workflow_failed", {"error": error})
                return
            # Only run ready nodes whose dependencies are all succeeded; failed/cancelled
            # nodes are removed on resume, so ready includes reruns.
            context = build_context()
            workers = min(self.max_parallel_nodes, len(ready))
            wave_results: List[Dict[str, Any]] = []
            if workers <= 1:
                for node in ready:
                    wave_results.append(self._run_node(node, context, cancel_event))
            else:
                with ThreadPoolExecutor(
                    max_workers=workers,
                    thread_name_prefix="pasagent-node",
                ) as pool:
                    futures = [
                        pool.submit(self._run_node, node, context, cancel_event)
                        for node in ready
                    ]
                    for future in futures:
                        try:
                            wave_results.append(future.result())
                        except Exception as exc:
                            wave_results.append({
                                "id": "unknown",
                                "type": "agent",
                                "status": "failed",
                                "ok": False,
                                "error": f"{type(exc).__name__}: {exc}",
                                "started_at": _utc_now(),
                                "finished_at": _utc_now(),
                            })
            wave_failed: Optional[Dict[str, Any]] = None
            for state in wave_results:
                node_states[state["id"]] = state
                self.store.record_event(
                    task_id,
                    "node_finished",
                    {
                        "node": state["id"],
                        "status": state.get("status"),
                        "error": str(state.get("error") or "")[:500],
                    },
                )
                if state.get("status") != "succeeded" and wave_failed is None:
                    wave_failed = state
            self._save_workflow_nodes(task_id, node_states)
            if cancel_event.is_set():
                self.store.update(
                    task_id,
                    status="cancelled",
                    finished_at=_utc_now(),
                    error="任务已取消",
                )
                self.store.record_event(task_id, "workflow_cancelled", {})
                return
            if wave_failed is not None:
                error = f"节点 {wave_failed.get('id')} 失败：{wave_failed.get('error') or wave_failed.get('status')}"
                self.store.update(
                    task_id,
                    status="failed",
                    finished_at=_utc_now(),
                    error=error,
                )
                self.store.record_event(task_id, "workflow_failed", {"error": error})
                return

        final_context = build_context()
        output_template = definition.get("output")
        if isinstance(output_template, str) and output_template.strip():
            try:
                answer = render_text(output_template, final_context)
            except WorkflowError as exc:
                answer = ""
                error = str(exc)
                self.store.update(task_id, status="failed", finished_at=_utc_now(), error=error)
                self.store.record_event(task_id, "workflow_failed", {"error": error})
                return
        else:
            last_node = nodes[-1]
            last_state = node_states.get(last_node["id"], {})
            if last_state.get("type") == "tool":
                answer = _stringify(last_state.get("result"))
            else:
                answer = str(last_state.get("answer") or "")
        total_usage: Dict[str, int] = {}
        model_breakdown: Dict[str, Dict[str, Any]] = {}
        for state in node_states.values():
            if not isinstance(state, dict) or state.get("type") != "agent":
                continue
            usage = _normalize_usage(state.get("usage"))
            if not usage:
                continue
            _merge_usage(total_usage, usage)
            provider = str(state.get("provider") or "")
            model = str(state.get("model") or "")
            key = f"{provider}/{model}" if provider else model or "unknown"
            entry = model_breakdown.setdefault(
                key,
                {
                    "provider": provider,
                    "model": model,
                    "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                    "agent_calls": 0,
                },
            )
            _merge_usage(entry["usage"], usage)
            entry["agent_calls"] = int(entry.get("agent_calls") or 0) + 1
        result = {
            "ok": True,
            "answer": _sanitize(answer),
            "error": "",
            "steps": len(nodes),
            "tool_calls": [],
            "nodes": _sanitize(node_states),
            "usage": total_usage,
            "model_breakdown": model_breakdown,
        }
        self.store.update(
            task_id,
            status="succeeded",
            finished_at=_utc_now(),
            result=result,
            error="",
        )
        self.store.record_event(
            task_id,
            "workflow_finished",
            {"status": "succeeded", "nodes": len(nodes)},
        )

    def _start_new_task(
        self,
        record: Dict[str, Any],
        runner: Callable[[threading.Event], None],
        *,
        wait: bool,
    ) -> Dict[str, Any]:
        task_id = record["id"]
        cancel_event = threading.Event()
        done_event = threading.Event()
        with self._lock:
            self._cancel_events[task_id] = cancel_event
            self._done_events[task_id] = done_event
        return self._spawn_thread(task_id, runner, cancel_event, done_event, wait=wait)

    def _spawn_thread(
        self,
        task_id: str,
        runner: Callable[[threading.Event], None],
        cancel_event: threading.Event,
        done_event: threading.Event,
        *,
        wait: bool,
    ) -> Dict[str, Any]:
        def worker() -> None:
            try:
                with self._semaphore:
                    runner(cancel_event)
            except Exception as exc:
                try:
                    status = "cancelled" if cancel_event.is_set() else "failed"
                    error = "任务已取消" if cancel_event.is_set() else f"{type(exc).__name__}: {exc}"
                    self.store.update(
                        task_id,
                        status=status,
                        finished_at=_utc_now(),
                        error=error,
                    )
                    self.store.record_event(task_id, "task_error", {"error": error})
                    self._publish_event(task_id, "task_finished", status=status, error=error)
                except Exception:
                    pass
            finally:
                self.events.close(task_id)
                done_event.set()

        thread = threading.Thread(
            target=worker,
            name=f"pasagent-{task_id}",
            daemon=True,
        )
        with self._lock:
            self._threads[task_id] = thread
        thread.start()
        if wait:
            done_event.wait()
        return self.store.get(task_id)

    def get_task(self, task_id: str) -> Dict[str, Any]:
        return self.store.get(task_id)

    def list_tasks(self, limit: int = 50, status: Optional[str] = None) -> List[Dict[str, Any]]:
        return self.store.list(limit=limit, status=status)

    def wait_task(self, task_id: str, timeout: Optional[float] = None) -> Dict[str, Any]:
        with self._lock:
            done_event = self._done_events.get(task_id)
        if done_event is not None and not done_event.is_set():
            done_event.wait(timeout=timeout)
        return self.store.get(task_id)

    def cancel_task(self, task_id: str) -> Dict[str, Any]:
        task = self.store.get(task_id)
        if task.get("status") in TERMINAL_STATUSES:
            return {
                "ok": False,
                "already_finished": True,
                "cancelled": False,
                "task": task,
            }
        with self._lock:
            cancel_event = self._cancel_events.get(task_id)
        if cancel_event is not None:
            cancel_event.set()
        updated = self.store.update(task_id, cancel_requested=True)
        self.store.record_event(task_id, "cancel_requested", {})
        return {
            "ok": True,
            "already_finished": False,
            "cancelled": True,
            "requested": True,
            "task": updated,
        }

    def resume_task(self, task_id: str, *, wait: bool = False) -> Dict[str, Any]:
        task = self.store.get(task_id)
        if task.get("status") not in ("failed", "cancelled"):
            raise OrchestrationError("只有失败或已取消的任务可以恢复")
        kind = task.get("kind")
        cancel_event = threading.Event()
        done_event = threading.Event()
        with self._lock:
            self._cancel_events[task_id] = cancel_event
            self._done_events[task_id] = done_event
        self.store.update(
            task_id,
            status="pending",
            cancel_requested=False,
            started_at=None,
            finished_at=None,
            error="",
            result=None,
        )
        self.store.record_event(task_id, "task_resumed", {"kind": kind})
        if kind == "agent":
            prompt = str(task.get("prompt") or "")
            agent_name = str(task.get("agent") or "default")
            runner = lambda cancel: self._run_agent_task(task_id, prompt, agent_name, cancel)
        elif kind == "chat":
            prompt = str(task.get("prompt") or "")
            agent_name = str(task.get("agent") or "default")
            session_id = str((task.get("metadata") or {}).get("session_id") or "")
            runner = lambda cancel: self._run_chat_task(
                task_id, session_id, prompt, agent_name, cancel
            )
        elif kind == "workflow":
            meta = dict(task.get("metadata") or {})
            workflow_name = str(meta.get("workflow") or task.get("name") or "")
            input_text = str(meta.get("input_text") or task.get("prompt") or "")
            variables = meta.get("variables") or {}
            runner = lambda cancel: self._execute_workflow_task(
                task_id, workflow_name, input_text, variables, cancel
            )
        else:
            raise OrchestrationError(f"不支持恢复的任务类型：{kind}")
        return self._spawn_thread(task_id, runner, cancel_event, done_event, wait=wait)

    def summary(self) -> Dict[str, Any]:
        tasks = self.store.list(limit=1000)
        counts: Dict[str, int] = {}
        for status in ("pending", "running", "succeeded", "failed", "cancelled"):
            counts[status] = 0
        for task in tasks:
            status = str(task.get("status") or "unknown")
            counts[status] = counts.get(status, 0) + 1
        return {
            "tasks": counts,
            "total_tasks": len(tasks),
            "subagents": list(self.list_subagents().keys()),
            "workflows": sorted(self.workflows.keys()),
            "max_parallel_tasks": self.max_parallel_tasks,
            "max_parallel_nodes": self.max_parallel_nodes,
            "tasks_dir": str(self.store.directory),
            "audit_file": str(self.store.audit_file),
            "chat_sessions": self.chat_sessions is not None,
            "chat_sessions_dir": (
                str(self.chat_sessions.directory)
                if self.chat_sessions is not None
                else ""
            ),
            "event_stream": self.events.stats(),
        }

    # -- tools ------------------------------------------------------------

    def register_tools(self, registry: ToolRegistry) -> None:
        registry.register(ToolSpec(
            name="spawn_subagent",
            description=(
                "启动子智能体任务。可用 agent 参数选择配置好的子智能体；"
                "默认同步等待结果，wait=false 时后台执行并返回 task_id。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "子智能体任务描述"},
                    "agent": {"type": "string", "description": "子智能体名称，默认 default"},
                    "name": {"type": "string", "description": "任务名称"},
                    "wait": {"type": "boolean", "description": "是否等待任务完成，默认 true"},
                },
                "required": ["prompt"],
            },
            handler=lambda args: self.submit_agent(
                name=str(args.get("name") or ""),
                prompt=str(args.get("prompt") or ""),
                agent=str(args.get("agent") or "default"),
                wait=bool(args.get("wait", True)),
            ),
            source="orchestration",
            risk="execute",
            connector="orchestration",
            requires_approval=True,
        ))
        registry.register(ToolSpec(
            name="run_workflow",
            description="按名称运行配置的工作流 DAG，支持 input 与 variables；默认同步等待结果。",
            parameters={
                "type": "object",
                "properties": {
                    "workflow": {"type": "string", "description": "工作流名称"},
                    "input": {"type": "string", "description": "工作流输入文本"},
                    "variables": {"type": "object", "description": "模板变量对象"},
                    "wait": {"type": "boolean", "description": "是否等待完成，默认 true"},
                },
                "required": ["workflow"],
            },
            handler=lambda args: self.run_workflow(
                str(args.get("workflow") or ""),
                str(args.get("input") or ""),
                variables=args.get("variables") if isinstance(args.get("variables"), dict) else {},
                wait=bool(args.get("wait", True)),
            ),
            source="orchestration",
            risk="execute",
            connector="orchestration",
            requires_approval=True,
        ))
        registry.register(ToolSpec(
            name="list_orchestration_tasks",
            description="列出最近的编排任务记录，可按状态过滤。",
            parameters={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "最多返回条数，默认 20"},
                    "status": {"type": "string", "description": "可选状态过滤"},
                },
            },
            handler=lambda args: self.list_tasks(
                limit=int(args.get("limit") or 20),
                status=str(args.get("status") or "") or None,
            ),
            source="orchestration",
            risk="read",
            connector="orchestration",
        ))
        registry.register(ToolSpec(
            name="get_orchestration_task",
            description="读取单个编排任务的完整状态与结果。",
            parameters={
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "任务 ID"},
                },
                "required": ["task_id"],
            },
            handler=lambda args: self.get_task(str(args.get("task_id") or "")),
            source="orchestration",
            risk="read",
            connector="orchestration",
        ))
        registry.register(ToolSpec(
            name="cancel_orchestration_task",
            description="请求取消正在排队或运行中的编排任务。",
            parameters={
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "任务 ID"},
                },
                "required": ["task_id"],
            },
            handler=lambda args: self.cancel_task(str(args.get("task_id") or "")),
            source="orchestration",
            risk="execute",
            connector="orchestration",
            requires_approval=True,
        ))
        registry.register(ToolSpec(
            name="resume_orchestration_task",
            description="恢复失败或已取消的任务；工作流会跳过已成功节点。",
            parameters={
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "任务 ID"},
                    "wait": {"type": "boolean", "description": "是否等待恢复完成，默认 true"},
                },
                "required": ["task_id"],
            },
            handler=lambda args: self.resume_task(
                str(args.get("task_id") or ""),
                wait=bool(args.get("wait", True)),
            ),
            source="orchestration",
            risk="execute",
            connector="orchestration",
            requires_approval=True,
        ))
        registry.register(ToolSpec(
            name="list_subagents",
            description="列出 Hub 可用的子智能体配置摘要。",
            parameters={"type": "object", "properties": {}},
            handler=lambda args: self.list_subagents(),
            source="orchestration",
            risk="read",
            connector="orchestration",
        ))
        registry.register(ToolSpec(
            name="list_workflows",
            description="列出已配置的工作流名称与拓扑摘要。",
            parameters={"type": "object", "properties": {}},
            handler=lambda args: {
                name: {
                    "nodes": [node["id"] for node in validate_workflow(name, definition)],
                    "description": str(definition.get("description") or ""),
                }
                for name, definition in self.workflows.items()
            },
            source="orchestration",
            risk="read",
            connector="orchestration",
        ))