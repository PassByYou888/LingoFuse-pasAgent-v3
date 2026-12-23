#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Interval, one-shot and event triggers for pasAgent Hub orchestration."""

from __future__ import annotations

import copy
import json
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from agent_tools import ToolRegistry, ToolSpec
    from hub_orchestrator import Orchestrator, WorkflowError, render_text
except ImportError:  # pragma: no cover - package import fallback
    from .agent_tools import ToolRegistry, ToolSpec  # type: ignore
    from .hub_orchestrator import Orchestrator, WorkflowError, render_text  # type: ignore


TRIGGER_ID_PATTERN = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_\-]{0,63}$")


class TriggerError(RuntimeError):
    """Raised for invalid trigger definitions or trigger operations."""


def _parse_time(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise TriggerError(f"{field} 必须是 ISO 时间字符串")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise TriggerError(f"{field} 不是合法 ISO 时间：{value}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def normalize_trigger(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise TriggerError("触发器定义必须是对象")
    trigger_id = raw.get("id")
    if not isinstance(trigger_id, str) or not TRIGGER_ID_PATTERN.match(trigger_id):
        raise TriggerError(f"触发器 ID 非法：{trigger_id!r}")
    trigger_type = raw.get("type")
    if trigger_type not in ("interval", "event", "once"):
        raise TriggerError(f"触发器 {trigger_id} 类型不支持：{trigger_type!r}")
    action = raw.get("action")
    if not isinstance(action, dict):
        raise TriggerError(f"触发器 {trigger_id} 缺少 action")
    has_workflow = isinstance(action.get("workflow"), str) and bool(action.get("workflow", "").strip())
    has_prompt = isinstance(action.get("prompt"), str) and bool(action.get("prompt", "").strip())
    if not has_workflow and not has_prompt:
        raise TriggerError(f"触发器 {trigger_id} action 需要 workflow 或 prompt")
    normalized_action: Dict[str, Any] = {}
    if has_workflow:
        normalized_action["workflow"] = action["workflow"].strip()
    else:
        normalized_action["prompt"] = action["prompt"]
    if "input" in action:
        if not isinstance(action["input"], str):
            raise TriggerError(f"触发器 {trigger_id} action.input 必须是字符串")
        normalized_action["input"] = action["input"]
    if "agent" in action:
        if not isinstance(action["agent"], str) or not action["agent"].strip():
            raise TriggerError(f"触发器 {trigger_id} action.agent 必须是非空字符串")
        normalized_action["agent"] = action["agent"].strip()

    normalized: Dict[str, Any] = {
        "id": trigger_id,
        "type": trigger_type,
        "enabled": bool(raw.get("enabled", False)),
        "action": normalized_action,
    }
    if "name" in raw and raw["name"] is not None:
        normalized["name"] = str(raw["name"])
    if trigger_type == "interval":
        every = raw.get("every_seconds")
        if isinstance(every, bool) or not isinstance(every, (int, float)) or every <= 0:
            raise TriggerError(f"触发器 {trigger_id} every_seconds 必须大于 0")
        normalized["every_seconds"] = int(every) if float(every).is_integer() else float(every)
    elif trigger_type == "event":
        event = raw.get("event")
        if not isinstance(event, str) or not event.strip():
            raise TriggerError(f"触发器 {trigger_id} 缺少 event 名称")
        normalized["event"] = event.strip()
    elif trigger_type == "once":
        if "run_at" not in raw:
            raise TriggerError(f"触发器 {trigger_id} 缺少 run_at")
        normalized["run_at"] = _iso(_parse_time(raw.get("run_at"), f"触发器 {trigger_id} run_at"))
    return normalized


def validate_triggers(triggers: Any) -> List[Dict[str, Any]]:
    if not isinstance(triggers, list):
        raise TriggerError("triggers 必须是列表")
    normalized: List[Dict[str, Any]] = []
    seen: set = set()
    for raw in triggers:
        item = normalize_trigger(raw)
        if item["id"] in seen:
            raise TriggerError(f"触发器 ID 重复：{item['id']}")
        seen.add(item["id"])
        normalized.append(item)
    return normalized


class TriggerManager:
    """Persistent trigger state with an optional background scheduler."""

    def __init__(
        self,
        orchestrator: Orchestrator,
        triggers: Optional[List[Dict[str, Any]]] = None,
        state_file: Optional[Path] = None,
        *,
        poll_interval: float = 1.0,
    ) -> None:
        self.orchestrator = orchestrator
        self.triggers = validate_triggers(triggers or [])
        for trigger in self.triggers:
            workflow = trigger.get("action", {}).get("workflow")
            if workflow and workflow not in orchestrator.workflows:
                raise TriggerError(f"触发器 {trigger['id']} 引用了未知工作流：{workflow}")
        self.state_file = Path(state_file) if state_file else (
            orchestrator.workspace / ".pasagent" / "triggers.json"
        )
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.poll_interval = max(0.05, float(poll_interval or 1.0))
        self._lock = threading.RLock()
        self._firing: set = set()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._state: Dict[str, Dict[str, Any]] = self._load_state()

    def _load_state(self) -> Dict[str, Dict[str, Any]]:
        if not self.state_file.exists():
            return {}
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
        except Exception:
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(key): value for key, value in data.items() if isinstance(value, dict)}

    def _save_state(self) -> None:
        with self._lock:
            payload = json.dumps(self._state, ensure_ascii=False, indent=2)
            tmp = self.state_file.with_suffix(".json.tmp")
            tmp.write_text(payload, encoding="utf-8")
            tmp.replace(self.state_file)

    def list_triggers(self) -> List[Dict[str, Any]]:
        with self._lock:
            results: List[Dict[str, Any]] = []
            for trigger in self.triggers:
                row = copy.deepcopy(trigger)
                row["state"] = copy.deepcopy(self._state.get(trigger["id"], {}))
                results.append(row)
            return results

    def _task_active(self, task_id: str) -> bool:
        if not task_id:
            return False
        try:
            task = self.orchestrator.get_task(task_id)
        except Exception:
            return False
        return task.get("status") in ("pending", "running")

    def _due(self, trigger: Dict[str, Any], now: datetime) -> bool:
        if not trigger.get("enabled"):
            return False
        state = self._state.get(trigger["id"], {})
        trigger_type = trigger["type"]
        if trigger_type == "interval":
            if self._task_active(str(state.get("last_task_id") or "")):
                return False
            next_run_text = state.get("next_run")
            if not next_run_text:
                return True
            try:
                next_run = _parse_time(next_run_text, "next_run")
            except TriggerError:
                return True
            return next_run <= now
        if trigger_type == "once":
            if state.get("last_run"):
                return False
            run_at = _parse_time(trigger["run_at"], "run_at")
            return run_at <= now
        return False

    def _build_variables(self, trigger: Dict[str, Any], extra: Optional[Dict[str, Any]], now: datetime) -> Dict[str, Any]:
        variables: Dict[str, Any] = {
            "now": _iso(now),
            "trigger_id": trigger["id"],
        }
        if extra:
            variables.update(extra)
        return variables

    def _fire(
        self,
        trigger: Dict[str, Any],
        variables: Dict[str, Any],
        *,
        wait: bool,
    ) -> Dict[str, Any]:
        action = trigger.get("action") or {}
        metadata = {"trigger": trigger["id"], "trigger_type": trigger["type"]}
        raw_input = str(action.get("input") or "")
        rendered_input = render_text(raw_input, variables) if raw_input else ""
        if action.get("workflow"):
            return self.orchestrator.run_workflow(
                str(action["workflow"]),
                rendered_input,
                variables=variables,
                wait=wait,
                metadata=metadata,
            )
        prompt_template = str(action.get("prompt") or "")
        prompt = render_text(prompt_template, variables)
        if not prompt.strip():
            raise TriggerError(f"触发器 {trigger['id']} prompt 渲染为空")
        return self.orchestrator.submit_agent(
            name=f"trigger:{trigger['id']}",
            prompt=prompt,
            agent=str(action.get("agent") or "default"),
            metadata=metadata,
            wait=wait,
        )

    def _record_fire(
        self,
        trigger: Dict[str, Any],
        now: datetime,
        task: Optional[Dict[str, Any]],
        error: str,
    ) -> None:
        with self._lock:
            previous = dict(self._state.get(trigger["id"], {}))
            new_state: Dict[str, Any] = {
                "last_run": _iso(now),
                "run_count": int(previous.get("run_count") or 0) + 1,
                "last_task_id": str(task.get("id") or "") if task else "",
                "last_error": error,
            }
            if trigger["type"] == "interval":
                new_state["next_run"] = _iso(
                    now + timedelta(seconds=float(trigger["every_seconds"]))
                )
            elif trigger["type"] == "once":
                new_state["next_run"] = None
            elif "next_run" in previous:
                new_state["next_run"] = previous["next_run"]
            self._state[trigger["id"]] = new_state

    def run_due(
        self,
        now: Any = None,
        *,
        wait: bool = False,
    ) -> List[Dict[str, Any]]:
        if now is None:
            now_dt = _now_utc()
        elif isinstance(now, datetime):
            now_dt = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
            now_dt = now_dt.astimezone(timezone.utc)
        else:
            now_dt = _parse_time(now, "now")
        results: List[Dict[str, Any]] = []
        with self._lock:
            due = [
                trigger for trigger in self.triggers
                if trigger["id"] not in self._firing and self._due(trigger, now_dt)
            ]
            for trigger in due:
                self._firing.add(trigger["id"])
        changed = False
        for trigger in due:
            variables = self._build_variables(trigger, None, now_dt)
            task: Optional[Dict[str, Any]] = None
            error = ""
            try:
                task = self._fire(trigger, variables, wait=wait)
                results.append(task)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                results.append({"ok": False, "trigger_id": trigger["id"], "error": error})
            finally:
                self._record_fire(trigger, now_dt, task, error)
                changed = True
                with self._lock:
                    self._firing.discard(trigger["id"])
        if changed:
            self._save_state()
        return results

    def emit_event(
        self,
        event_name: str,
        payload: Any = None,
        *,
        wait: bool = False,
    ) -> List[Dict[str, Any]]:
        if not isinstance(event_name, str) or not event_name.strip():
            raise TriggerError("事件名称不能为空")
        name = event_name.strip()
        now_dt = _now_utc()
        results: List[Dict[str, Any]] = []
        with self._lock:
            matches = [
                trigger for trigger in self.triggers
                if trigger.get("enabled")
                and trigger["type"] == "event"
                and trigger.get("event") == name
                and trigger["id"] not in self._firing
            ]
            for trigger in matches:
                self._firing.add(trigger["id"])
        changed = False
        for trigger in matches:
            extra = {
                "event": name,
                "payload": payload if payload is not None else {},
            }
            variables = self._build_variables(trigger, extra, now_dt)
            task: Optional[Dict[str, Any]] = None
            error = ""
            try:
                task = self._fire(trigger, variables, wait=wait)
                results.append(task)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                results.append({"ok": False, "trigger_id": trigger["id"], "error": error})
            finally:
                self._record_fire(trigger, now_dt, task, error)
                changed = True
                with self._lock:
                    self._firing.discard(trigger["id"])
        if changed:
            self._save_state()
        return results

    def start_scheduler(self, interval: Optional[float] = None) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            poll = max(0.05, float(interval or self.poll_interval))
            self._stop_event.clear()

            def loop() -> None:
                while not self._stop_event.is_set():
                    try:
                        self.run_due(wait=False)
                    except Exception:
                        pass
                    self._stop_event.wait(poll)

            self._thread = threading.Thread(
                target=loop,
                name="pasagent-trigger-scheduler",
                daemon=True,
            )
            self._thread.start()
            return True

    def stop_scheduler(self) -> None:
        self._stop_event.set()
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def close(self) -> None:
        self.stop_scheduler()

    def register_tools(self, registry: ToolRegistry) -> None:
        registry.register(ToolSpec(
            name="list_hub_triggers",
            description="列出 Hub 触发器配置与最近运行状态。",
            parameters={"type": "object", "properties": {}},
            handler=lambda args: self.list_triggers(),
            source="orchestration",
            risk="read",
            connector="orchestration",
        ))
        registry.register(ToolSpec(
            name="emit_hub_event",
            description="向 Hub 事件触发器发送事件；匹配的已启用触发器会创建任务。",
            parameters={
                "type": "object",
                "properties": {
                    "event": {"type": "string", "description": "事件名称"},
                    "payload": {"type": "object", "description": "事件负载，可被模板 {{payload}} 引用"},
                    "wait": {"type": "boolean", "description": "是否等待触发任务完成，默认 false"},
                },
                "required": ["event"],
            },
            handler=lambda args: self.emit_event(
                str(args.get("event") or ""),
                payload=args.get("payload") if isinstance(args.get("payload"), dict) else {},
                wait=bool(args.get("wait", False)),
            ),
            source="orchestration",
            risk="execute",
            connector="orchestration",
            requires_approval=True,
        ))
        registry.register(ToolSpec(
            name="run_due_triggers",
            description="立即检查并运行所有到期的 interval / once 触发器。",
            parameters={
                "type": "object",
                "properties": {
                    "wait": {"type": "boolean", "description": "是否等待触发任务完成，默认 false"},
                },
            },
            handler=lambda args: self.run_due(wait=bool(args.get("wait", False))),
            source="orchestration",
            risk="execute",
            connector="orchestration",
            requires_approval=True,
        ))