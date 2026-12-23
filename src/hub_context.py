#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Context, project rules, long-term memory and plan/todo support for the hub."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from agent_tools import ToolRegistry, ToolSpec


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "text":
                    parts.append(str(item.get("text") or ""))
                elif item.get("type") == "image_url":
                    parts.append("[图片附件]")
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    if content is None:
        return ""
    return str(content)


def estimate_tokens(text: str) -> int:
    text = text or ""
    return max(1, len(text) // 4) if text else 0


def _tokens(text: str) -> set:
    low = (text or "").lower()
    tokens = set(re.findall(r"[a-z0-9_]{2,}", low))
    for seq in re.findall(r"[\u4e00-\u9fff]+", low):
        if len(seq) == 1:
            tokens.add(seq)
        else:
            tokens.update(seq[i:i + 2] for i in range(len(seq) - 1))
    return tokens


class MemoryStore:
    """Append-only JSONL long-term memory with lightweight lexical recall."""

    def __init__(self, path: Optional[Path], *, max_entries: int = 1000) -> None:
        self.path = Path(path).expanduser() if path else None
        self.max_entries = max(1, int(max_entries))
        self._entries: List[Dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        if not self.path or not self.path.exists():
            return
        try:
            for line in self.path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict) and item.get("content"):
                    self._entries.append(item)
        except OSError:
            return
        if len(self._entries) > self.max_entries:
            self._entries = self._entries[-self.max_entries:]

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(self.path.suffix + ".tmp")
        with temp.open("w", encoding="utf-8") as fh:
            for entry in self._entries[-self.max_entries:]:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        temp.replace(self.path)

    def add(self, content: str, tags: Optional[List[str]] = None, source: str = "agent") -> Dict[str, Any]:
        text = (content or "").strip()
        if not text:
            raise ValueError("memory content 不能为空")
        entry = {
            "id": f"mem_{len(self._entries) + 1}_{int(datetime.now().timestamp())}",
            "content": text,
            "tags": [str(t) for t in (tags or []) if str(t).strip()],
            "source": source,
            "created_at": _now_iso(),
        }
        self._entries.append(entry)
        if len(self._entries) > self.max_entries:
            self._entries = self._entries[-self.max_entries:]
        self._save()
        return entry

    def search(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        query = (query or "").strip()
        if not query:
            return []
        q_tokens = _tokens(query)
        low_query = query.lower()
        scored: List[Tuple[float, Dict[str, Any]]] = []
        for index, entry in enumerate(self._entries):
            content = str(entry.get("content") or "")
            low_content = content.lower()
            score = 0.0
            if low_query and low_query in low_content:
                score += 4.0
            e_tokens = _tokens(content + " " + " ".join(entry.get("tags") or []))
            overlap = q_tokens & e_tokens
            score += float(len(overlap))
            if score > 0:
                scored.append((score + index * 1e-6, entry))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [entry for _, entry in scored[:max(1, int(limit))]]

    def memory_tools(self, registry: ToolRegistry) -> None:
        def memory_add(args: Dict[str, Any]) -> Dict[str, Any]:
            tags = args.get("tags")
            if isinstance(tags, str):
                tags = [t.strip() for t in tags.split(",") if t.strip()]
            if not isinstance(tags, list):
                tags = []
            entry = self.add(str(args.get("content") or ""), tags=tags, source="tool")
            return {"ok": True, "memory_id": entry["id"]}

        def memory_search(args: Dict[str, Any]) -> Dict[str, Any]:
            hits = self.search(str(args.get("query") or ""), limit=int(args.get("limit") or 5))
            return {"ok": True, "count": len(hits), "results": hits}

        registry.register(ToolSpec(
            name="memory_add",
            description="把一条跨会话长期记忆写入本地记忆库。",
            parameters={
                "type": "object",
                "properties": {
                    "content": {"type": "string", "description": "要记住的事实、偏好或结论"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["content"],
            },
            handler=memory_add,
            source="context",
            risk="write",
            connector="context:memory",
            language="python",
        ))
        registry.register(ToolSpec(
            name="memory_search",
            description="在长期记忆中按关键词检索相关条目。",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer"},
                },
                "required": ["query"],
            },
            handler=memory_search,
            source="context",
            risk="read",
            connector="context:memory",
            language="python",
        ))


class PlanStore:
    """Persistent plan/todo state available to the model as structured tools."""

    STATUSES = ("pending", "in_progress", "completed", "blocked")

    def __init__(self, path: Optional[Path]) -> None:
        self.path = Path(path).expanduser() if path else None
        self._items: List[Dict[str, Any]] = []
        self._updated_at = ""
        self._load()

    def _load(self) -> None:
        if not self.path or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if isinstance(data, dict):
            items = data.get("items")
            if isinstance(items, list):
                self._items = [i for i in items if isinstance(i, dict) and i.get("title")]
            self._updated_at = str(data.get("updated_at") or "")

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"updated_at": self._updated_at, "items": self._items}
        temp = self.path.with_suffix(self.path.suffix + ".tmp")
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(self.path)

    def get(self) -> Dict[str, Any]:
        return {"items": [dict(i) for i in self._items], "updated_at": self._updated_at}

    def update(self, items: Iterable[Any]) -> Dict[str, Any]:
        if not isinstance(items, (list, tuple)):
            raise ValueError("items 必须是计划条目数组")
        normalized: List[Dict[str, Any]] = []
        for index, raw in enumerate(items):
            if isinstance(raw, str):
                raw = {"title": raw}
            if not isinstance(raw, dict):
                raise ValueError("每个计划条目必须是对象或字符串")
            title = str(raw.get("title") or "").strip()
            if not title:
                raise ValueError("计划条目标题不能为空")
            status = str(raw.get("status") or "pending").lower()
            if status not in self.STATUSES:
                raise ValueError(f"无效计划状态：{status}；可选 {', '.join(self.STATUSES)}")
            note = str(raw.get("note") or "")
            normalized.append({
                "id": str(raw.get("id") or f"item-{index + 1}"),
                "title": title,
                "status": status,
                "note": note,
            })
        self._items = normalized
        self._updated_at = _now_iso()
        self._save()
        return self.get()

    def render(self, max_items: int = 30) -> str:
        if not self._items:
            return ""
        lines: List[str] = []
        for item in self._items[:max_items]:
            marker = {
                "pending": "[ ]",
                "in_progress": "[>]",
                "completed": "[x]",
                "blocked": "[!]",
            }.get(item.get("status", "pending"), "[ ]")
            line = f"{marker} {item.get('title')}"
            if item.get("note"):
                line += f"：{item['note']}"
            lines.append(line)
        return "\n".join(lines)

    def plan_tools(self, registry: ToolRegistry) -> None:
        def update_plan(args: Dict[str, Any]) -> Dict[str, Any]:
            items = args.get("items")
            if not isinstance(items, list):
                return {"ok": False, "error": "items 必须是数组"}
            data = self.update(items)
            return {"ok": True, "plan": data}

        def get_plan(_args: Dict[str, Any]) -> Dict[str, Any]:
            return {"ok": True, "plan": self.get(), "rendered": self.render()}

        registry.register(ToolSpec(
            name="update_plan",
            description="创建或更新当前任务的计划清单；每项含 title、status（pending/in_progress/completed/blocked）和可选 note。",
            parameters={
                "type": "object",
                "properties": {
                    "items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string"},
                                "status": {"type": "string"},
                                "note": {"type": "string"},
                            },
                            "required": ["title"],
                        },
                    }
                },
                "required": ["items"],
            },
            handler=update_plan,
            source="context",
            risk="write",
            connector="context:plan",
            language="python",
        ))
        registry.register(ToolSpec(
            name="get_plan",
            description="读取当前任务计划清单。",
            parameters={"type": "object", "properties": {}},
            handler=get_plan,
            source="context",
            risk="read",
            connector="context:plan",
            language="python",
        ))


class HubContext:
    """Assemble rules, memory, plan and compacted history for every model step."""

    def __init__(
        self,
        workspace: Path,
        *,
        rule_names: Optional[List[str]] = None,
        memory: Optional[MemoryStore] = None,
        plan: Optional[PlanStore] = None,
        max_rule_chars: int = 12000,
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.rule_names = list(rule_names or ["PASAGENT.md", "AGENTS.md"])
        self.memory = memory
        self.plan = plan
        self.max_rule_chars = max(1000, int(max_rule_chars))
        self.rules: List[Dict[str, str]] = []
        self.load_rules()

    def load_rules(self) -> List[Dict[str, str]]:
        rules: List[Dict[str, str]] = []
        remaining = self.max_rule_chars
        for name in self.rule_names:
            if not name or remaining <= 0:
                continue
            path = Path(name)
            if not path.is_absolute():
                path = self.workspace / path
            if not path.exists() or not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue
            if not text:
                continue
            text = text[:remaining]
            remaining -= len(text)
            rules.append({"name": str(name), "path": str(path), "text": text})
        self.rules = rules
        return rules

    def build_system_prompt(self, base_prompt: str, user_text: str = "") -> str:
        parts = [base_prompt.rstrip()]
        if self.rules:
            rule_text = "\n\n".join(
                f"规则文件 {r['name']}：\n{r['text']}" for r in self.rules
            )
            parts.append("[项目规则]\n" + rule_text)
        if self.plan is not None:
            rendered = self.plan.render()
            if rendered:
                parts.append("[当前计划]\n" + rendered)
        if self.memory is not None and user_text:
            hits = self.memory.search(user_text, limit=4)
            if hits:
                lines = [
                    f"- {str(h.get('content') or '')[:500]}" for h in hits
                ]
                parts.append("[相关长期记忆]\n" + "\n".join(lines))
        return "\n\n".join(p for p in parts if p)

    def compact_messages(self, messages: List[Dict[str, Any]], max_chars: int) -> List[Dict[str, Any]]:
        max_chars = max(800, int(max_chars))
        total = sum(len(content_to_text(m.get("content"))) for m in messages)
        if total <= max_chars:
            return list(messages)
        recent: List[Dict[str, Any]] = []
        recent_chars = 0
        recent_budget = int(max_chars * 0.65)
        for message in reversed(messages):
            chars = len(content_to_text(message.get("content"))) + 80
            if recent and recent_chars + chars > recent_budget:
                break
            if len(recent) >= 12 and recent_chars > recent_budget * 0.5:
                break
            recent.append(message)
            recent_chars += chars
        recent.reverse()
        older_count = len(messages) - len(recent)
        if older_count <= 0:
            return list(messages)
        older = messages[:older_count]
        summary_lines: List[str] = []
        for message in older:
            role = str(message.get("role") or "unknown")
            text = content_to_text(message.get("content")).replace("\n", " ").strip()
            if role == "assistant" and message.get("tool_calls"):
                names = []
                for call in message.get("tool_calls") or []:
                    if isinstance(call, dict):
                        fn = call.get("function") or {}
                        names.append(str(fn.get("name") or "?"))
                text = (text + " " if text else "") + f"[请求工具：{', '.join(names)}]"
            if role == "tool":
                name = str(message.get("name") or "tool")
                text = f"[{name}] {text}"
            summary_lines.append(f"{role}: {text[:400]}")
        summary_body = "\n".join(summary_lines)
        remaining = max_chars - recent_chars - 120
        if remaining < 200:
            remaining = 200
        summary_text = "[较早对话已压缩，共省略 %d 条消息]\n%s" % (
            older_count,
            summary_body[:remaining],
        )
        return [{"role": "system", "content": summary_text}, *recent]

    def build_messages(
        self,
        system_prompt: str,
        session_messages: List[Dict[str, Any]],
        max_history_chars: int,
    ) -> List[Dict[str, Any]]:
        remaining = max(800, int(max_history_chars) - len(system_prompt))
        compacted = self.compact_messages(session_messages, remaining)
        return [{"role": "system", "content": system_prompt}, *compacted]