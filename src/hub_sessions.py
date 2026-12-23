#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Persistent multi-turn chat sessions for the pasAgent application hub.

A chat session is a small JSON document under the configured sessions
directory.  It stores the OpenAI-style message history plus lightweight
metadata (title, agent, timestamps, turn count) so a hub restart does not lose
conversation context.  Image payloads are stripped before writing, matching
LocalAgent's session persistence rule.
"""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from local_agent import AgentSession


SESSION_ID_PATTERN = re.compile(r"^sess_[0-9a-f]{12}$")
DEFAULT_TITLE = "新会话"
MAX_TITLE_CHARS = 80


class ChatSessionError(ValueError):
    """Raised when a chat session operation is invalid."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _normalize_title(value: Any, *, limit: int = MAX_TITLE_CHARS) -> str:
    text = " ".join(str(value or "").split()).strip()
    if not text:
        return DEFAULT_TITLE
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _content_text(content: Any) -> str:
    """Extract readable text from a string or multimodal content list."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "\n".join(parts)
    if content is None:
        return ""
    return str(content)


def _summary(data: Dict[str, Any]) -> Dict[str, Any]:
    messages = data.get("messages")
    if not isinstance(messages, list):
        messages = []
    preview = ""
    for message in reversed(messages):
        if not isinstance(message, dict):
            continue
        if message.get("role") not in ("user", "assistant"):
            continue
        text = _content_text(message.get("content")).strip()
        if text:
            preview = text[:160]
            break
    return {
        "id": data.get("id", ""),
        "title": data.get("title", DEFAULT_TITLE),
        "agent": data.get("agent", "default"),
        "created_at": data.get("created_at", ""),
        "updated_at": data.get("updated_at", ""),
        "turn_count": int(data.get("turn_count") or 0),
        "message_count": len(messages),
        "model": data.get("model", ""),
        "profile": data.get("profile", ""),
        "preview": preview,
    }


class ChatSessionManager:
    """Manage persistent multi-turn chat sessions under one directory."""

    def __init__(self, directory: Path | str) -> None:
        self.directory = Path(directory).expanduser().resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self._locks_guard = threading.Lock()
        self._locks: Dict[str, threading.Lock] = {}

    # -- storage helpers -------------------------------------------------

    def _validate_id(self, session_id: str) -> str:
        value = str(session_id or "").strip()
        if not SESSION_ID_PATTERN.match(value):
            raise ChatSessionError("会话 ID 非法")
        return value

    def _session_path(self, session_id: str) -> Path:
        return self.directory / f"{self._validate_id(session_id)}.json"

    def _lock_for(self, session_id: str) -> threading.Lock:
        with self._locks_guard:
            lock = self._locks.get(session_id)
            if lock is None:
                lock = threading.Lock()
                self._locks[session_id] = lock
            return lock

    def _read(self, session_id: str) -> Dict[str, Any]:
        path = self._session_path(session_id)
        if not path.exists():
            raise ChatSessionError(f"会话不存在：{session_id}")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ChatSessionError(f"会话文件无法读取：{session_id}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
            raise ChatSessionError(f"会话文件格式无效：{session_id}")
        data["id"] = str(data.get("id") or session_id)
        data["title"] = str(data.get("title") or DEFAULT_TITLE)
        data["agent"] = str(data.get("agent") or "default")
        data["created_at"] = str(data.get("created_at") or "")
        data["updated_at"] = str(data.get("updated_at") or "")
        data["turn_count"] = int(data.get("turn_count") or 0)
        data["model"] = str(data.get("model") or "")
        data["profile"] = str(data.get("profile") or "")
        if not isinstance(data.get("metadata"), dict):
            data["metadata"] = {}
        return data

    def _write(self, data: Dict[str, Any]) -> None:
        session_id = self._validate_id(str(data.get("id") or ""))
        path = self._session_path(session_id)
        self.directory.mkdir(parents=True, exist_ok=True)
        tmp = self.directory / f".{session_id}.tmp"
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, path)

    # -- CRUD ------------------------------------------------------------

    def create(
        self,
        *,
        title: str = "",
        agent: str = "default",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        now = _utc_now()
        for _ in range(8):
            session_id = "sess_" + uuid.uuid4().hex[:12]
            path = self._session_path(session_id)
            if not path.exists():
                break
        else:  # pragma: no cover - astronomically unlikely
            raise ChatSessionError("无法生成唯一会话 ID")
        data = {
            "version": 1,
            "id": session_id,
            "title": _normalize_title(title),
            "agent": str(agent or "default").strip() or "default",
            "created_at": now,
            "updated_at": now,
            "turn_count": 0,
            "model": "",
            "profile": "",
            "metadata": dict(metadata or {}),
            "messages": [],
        }
        with self._lock_for(session_id):
            self._write(data)
        return {**_summary(data), "messages": []}

    def list(self, *, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        entries: List[Dict[str, Any]] = []
        for path in self.directory.glob("sess_*.json"):
            if path.name.startswith("."):
                continue
            session_id = path.stem
            if not SESSION_ID_PATTERN.match(session_id):
                continue
            try:
                data = self._read(session_id)
            except ChatSessionError:
                continue
            entries.append(_summary(data))
        entries.sort(key=lambda item: (item.get("updated_at", ""), item.get("id", "")), reverse=True)
        if limit is not None:
            entries = entries[: max(0, int(limit))]
        return entries

    def get(self, session_id: str) -> Dict[str, Any]:
        session_id = self._validate_id(session_id)
        with self._lock_for(session_id):
            data = self._read(session_id)
        return {**_summary(data), "metadata": dict(data.get("metadata") or {}), "messages": data["messages"]}

    def rename(self, session_id: str, title: str) -> Dict[str, Any]:
        session_id = self._validate_id(session_id)
        with self._lock_for(session_id):
            data = self._read(session_id)
            data["title"] = _normalize_title(title)
            data["updated_at"] = _utc_now()
            self._write(data)
        return self.get(session_id)

    def clear(self, session_id: str) -> Dict[str, Any]:
        session_id = self._validate_id(session_id)
        with self._lock_for(session_id):
            data = self._read(session_id)
            data["messages"] = []
            data["turn_count"] = 0
            data["updated_at"] = _utc_now()
            self._write(data)
        return self.get(session_id)

    def delete(self, session_id: str) -> bool:
        session_id = self._validate_id(session_id)
        with self._lock_for(session_id):
            path = self._session_path(session_id)
            if not path.exists():
                raise ChatSessionError(f"会话不存在：{session_id}")
            path.unlink()
        with self._locks_guard:
            self._locks.pop(session_id, None)
        return True

    def count(self) -> int:
        return len(self.list())

    # -- agent turn ------------------------------------------------------

    def run_turn(
        self,
        session_id: str,
        message: str,
        agent_name: str,
        agent_factory: Callable[..., Any],
        *,
        cancel_event: Optional[threading.Event] = None,
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
        task_id: str = "",
    ) -> Dict[str, Any]:
        """Run one agent turn against a persistent session.

        The session lock serializes concurrent turns for the same session.
        Message history is committed only when the turn succeeds, so a failed
        model request does not poison the next turn with an unanswered user
        message.
        """
        session_id = self._validate_id(session_id)
        prompt = str(message or "").strip()
        if not prompt:
            raise ChatSessionError("message 不能为空")
        with self._lock_for(session_id):
            data = self._read(session_id)
            previous_messages = list(data["messages"])
            session = AgentSession(previous_messages)
            agent = agent_factory(agent_name, session=session)
            if agent is None:
                raise ChatSessionError(f"无法创建智能体会话：{agent_name}")
            try:
                run_turn = getattr(agent, "run_turn")
                kwargs: Dict[str, Any] = {}
                if cancel_event is not None:
                    kwargs["cancel_event"] = cancel_event
                if on_event is not None:
                    kwargs["on_event"] = on_event
                try:
                    result = run_turn(prompt, **kwargs)
                except TypeError as exc:
                    # Backward compatibility for custom agents with the old signature.
                    if "cancel_event" not in str(exc) and "on_event" not in str(exc):
                        raise
                    result = run_turn(prompt)
                result_dict = result.to_dict() if hasattr(result, "to_dict") else dict(result)
                if result_dict.get("ok") and not (
                    cancel_event is not None and cancel_event.is_set()
                ):
                    saved = session.to_dict(
                        model=str(getattr(agent, "model", "") or ""),
                        profile=str(getattr(getattr(agent, "config", None), "profile", "") or ""),
                        persist_images=False,
                    )
                    data["messages"] = saved.get("messages") or []
                    data["model"] = saved.get("model") or ""
                    data["profile"] = saved.get("profile") or ""
                    data["agent"] = str(agent_name or data.get("agent") or "default")
                    data["turn_count"] = int(data.get("turn_count") or 0) + 1
                    data["updated_at"] = _utc_now()
                    if task_id:
                        data.setdefault("last_task_id", "")
                        data["last_task_id"] = task_id
                    if data.get("title") in ("", DEFAULT_TITLE):
                        data["title"] = _normalize_title(prompt, limit=48)
                    self._write(data)
                result_dict["session"] = _summary(data)
                return result_dict
            finally:
                close = getattr(agent, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        pass