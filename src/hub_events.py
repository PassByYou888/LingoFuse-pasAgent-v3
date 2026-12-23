#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""In-memory task event bus used by Hub streaming endpoints.

The orchestrator publishes normalized agent and task events as execution
progresses.  A task keeps an ordered replay buffer so a late SSE subscriber can
replay from the beginning (or from ``after=<seq>``) and then follow live events
until the task finishes.  Buffers are bounded per task and across tasks so a
long-running hub cannot grow memory without limit.
"""

from __future__ import annotations

import copy
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class TaskEventBus:
    """Thread-safe bounded event log with blocking tailing for SSE clients."""

    def __init__(
        self,
        *,
        max_events_per_task: int = 2000,
        max_tasks: int = 128,
    ) -> None:
        self.max_events_per_task = max(1, int(max_events_per_task))
        self.max_tasks = max(1, int(max_tasks))
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._buffers: "OrderedDict[str, List[Dict[str, Any]]]" = OrderedDict()
        self._seq: Dict[str, int] = {}
        self._closed: set[str] = set()

    def _evict_if_needed(self) -> None:
        while len(self._buffers) > self.max_tasks:
            victim = next(
                (task_id for task_id in self._buffers if task_id in self._closed),
                next(iter(self._buffers)),
            )
            self._buffers.pop(victim, None)
            self._seq.pop(victim, None)
            self._closed.discard(victim)

    def publish(self, task_id: str, event: Dict[str, Any]) -> Dict[str, Any]:
        """Append one event for ``task_id`` and wake waiting subscribers."""
        task_id = str(task_id or "").strip()
        if not task_id:
            raise ValueError("task_id 不能为空")
        if not isinstance(event, dict):
            raise ValueError("event 必须是对象")
        with self._condition:
            self._closed.discard(task_id)
            buffer = self._buffers.get(task_id)
            if buffer is None:
                buffer = []
                self._buffers[task_id] = buffer
            else:
                self._buffers.move_to_end(task_id)
            seq = int(self._seq.get(task_id, 0)) + 1
            self._seq[task_id] = seq
            record: Dict[str, Any] = {
                "seq": seq,
                "task_id": task_id,
                "ts": _utc_now(),
            }
            record.update(copy.deepcopy(event))
            if not str(record.get("type") or "").strip():
                record["type"] = "message"
            buffer.append(record)
            if len(buffer) > self.max_events_per_task:
                del buffer[: len(buffer) - self.max_events_per_task]
            self._evict_if_needed()
            self._condition.notify_all()
            return copy.deepcopy(record)

    def close(self, task_id: str) -> None:
        """Mark a task stream finished and wake subscribers."""
        task_id = str(task_id or "").strip()
        if not task_id:
            return
        with self._condition:
            if task_id not in self._buffers:
                self._buffers[task_id] = []
                self._evict_if_needed()
            self._closed.add(task_id)
            self._condition.notify_all()

    def snapshot(self, task_id: str, *, after: int = 0) -> Tuple[List[Dict[str, Any]], bool]:
        """Return buffered events with ``seq > after`` and the closed flag."""
        task_id = str(task_id or "").strip()
        after = max(0, int(after or 0))
        with self._condition:
            buffer = self._buffers.get(task_id) or []
            events = [
                copy.deepcopy(item)
                for item in buffer
                if int(item.get("seq") or 0) > after
            ]
            return events, task_id in self._closed

    def wait(
        self,
        task_id: str,
        *,
        after: int = 0,
        timeout: float = 15.0,
    ) -> Tuple[List[Dict[str, Any]], bool]:
        """Wait until new events exist, the stream closes, or timeout elapses."""
        task_id = str(task_id or "").strip()
        after = max(0, int(after or 0))
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._condition:
            while True:
                buffer = self._buffers.get(task_id) or []
                events = [
                    copy.deepcopy(item)
                    for item in buffer
                    if int(item.get("seq") or 0) > after
                ]
                closed = task_id in self._closed
                if events or closed:
                    return events, closed
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return [], False
                self._condition.wait(timeout=min(remaining, 0.5))

    def is_closed(self, task_id: str) -> bool:
        with self._condition:
            return str(task_id or "").strip() in self._closed

    def clear(self, task_id: str) -> None:
        task_id = str(task_id or "").strip()
        with self._condition:
            self._buffers.pop(task_id, None)
            self._seq.pop(task_id, None)
            self._closed.discard(task_id)
            self._condition.notify_all()

    def stats(self) -> Dict[str, int]:
        with self._condition:
            return {
                "tasks": len(self._buffers),
                "closed_tasks": len(self._closed),
                "buffered_events": sum(len(items) for items in self._buffers.values()),
            }