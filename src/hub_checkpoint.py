#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tool-call checkpoint store with file rollback for pasAgent hub."""

from __future__ import annotations

import json
import re
import secrets
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

_CHECKPOINT_ID_RE = re.compile(r"^cp_[A-Za-z0-9_]+$")


class CheckpointError(RuntimeError):
    """Raised when a checkpoint cannot be created or rolled back."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class CheckpointStore:
    """Store before-state snapshots for file-writing tool calls.

    Each checkpoint lives in its own directory under ``directory`` with a
    ``meta.json`` file and an optional ``before.bin`` backup copy.  Rollback is
    explicit through :meth:`rollback` (or the hub CLI), and registry calls
    auto-restore on handler failure when ``auto_restore_on_failure`` is set.
    """

    def __init__(
        self,
        directory: Path,
        *,
        workspace: Optional[Path] = None,
        max_entries: int = 50,
        auto_restore_on_failure: bool = True,
    ) -> None:
        self.directory = Path(directory).expanduser().resolve()
        self.workspace = Path(workspace).expanduser().resolve() if workspace else None
        self.max_entries = max(1, int(max_entries or 50))
        self.auto_restore_on_failure = bool(auto_restore_on_failure)
        self.directory.mkdir(parents=True, exist_ok=True)

    def _target_path(self, raw_path: str) -> Path:
        candidate = Path(raw_path).expanduser()
        if not candidate.is_absolute():
            candidate = (self.workspace or Path.cwd()) / candidate
        return candidate.resolve()

    def _display_path(self, target: Path) -> str:
        if self.workspace is not None:
            try:
                return str(target.relative_to(self.workspace)).replace("\\", "/")
            except ValueError:
                pass
        return str(target)

    def _new_id(self) -> str:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        return f"cp_{stamp}_{secrets.token_hex(4)}"

    def _checkpoint_dir(self, checkpoint_id: str) -> Path:
        if not isinstance(checkpoint_id, str) or not _CHECKPOINT_ID_RE.match(checkpoint_id):
            raise CheckpointError(f"无效的检查点 ID：{checkpoint_id}")
        return self.directory / checkpoint_id

    def _write_meta(self, path: Path, meta: Dict[str, Any]) -> None:
        tmp = path / "meta.json.tmp"
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path / "meta.json")

    def capture_write(self, tool_name: str, arguments: Dict[str, Any]) -> str:
        """Snapshot the target file before a write tool mutates it."""
        raw_path = str((arguments or {}).get("path") or "").strip()
        if not raw_path:
            raise CheckpointError("写入工具缺少 path，无法创建检查点")
        target = self._target_path(raw_path)
        if target.exists() and target.is_dir():
            raise CheckpointError(f"目标为目录，无法创建文件检查点：{raw_path}")

        checkpoint_id = self._new_id()
        cp_dir = self.directory / checkpoint_id
        cp_dir.mkdir(parents=True, exist_ok=True)
        existed = target.exists()
        backup_name = None
        bytes_before = 0
        if existed:
            backup_name = "before.bin"
            shutil.copy2(target, cp_dir / backup_name)
            bytes_before = target.stat().st_size

        content = (arguments or {}).get("content")
        meta: Dict[str, Any] = {
            "id": checkpoint_id,
            "created_at": _utc_now(),
            "tool": tool_name,
            "path": str(target),
            "path_display": self._display_path(target),
            "existed": existed,
            "backup": backup_name,
            "bytes_before": bytes_before,
            "bytes_after": None,
            "append": bool((arguments or {}).get("append", False)),
            "content_length": len(content) if isinstance(content, str) else 0,
            "status": "captured",
        }
        self._write_meta(cp_dir, meta)
        self.prune()
        return checkpoint_id

    def _load_meta(self, checkpoint_id: str) -> Dict[str, Any]:
        cp_dir = self._checkpoint_dir(checkpoint_id)
        meta_path = cp_dir / "meta.json"
        if not meta_path.exists():
            raise CheckpointError(f"检查点不存在：{checkpoint_id}")
        try:
            return json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CheckpointError(f"检查点元数据损坏：{checkpoint_id}") from exc

    def mark_applied(self, checkpoint_id: str, result: Any) -> None:
        meta = self._load_meta(checkpoint_id)
        cp_dir = self._checkpoint_dir(checkpoint_id)
        meta["status"] = "applied"
        if isinstance(result, dict):
            bytes_written = result.get("bytes_written")
            if isinstance(bytes_written, int):
                meta["bytes_after"] = bytes_written
        self._write_meta(cp_dir, meta)

    def mark_failed(self, checkpoint_id: str, error: str = "") -> None:
        meta = self._load_meta(checkpoint_id)
        cp_dir = self._checkpoint_dir(checkpoint_id)
        meta["status"] = "failed"
        if error:
            meta["error"] = str(error)[:300]
        self._write_meta(cp_dir, meta)

    def rollback(self, checkpoint_id: str) -> Dict[str, Any]:
        """Restore the target file to its before-checkpoint state."""
        meta = self._load_meta(checkpoint_id)
        cp_dir = self._checkpoint_dir(checkpoint_id)
        target = Path(str(meta.get("path") or ""))
        if not str(target):
            raise CheckpointError(f"检查点缺少目标路径：{checkpoint_id}")
        existed = bool(meta.get("existed"))
        if existed:
            backup_name = str(meta.get("backup") or "")
            backup_path = cp_dir / backup_name
            if not backup_name or not backup_path.exists():
                raise CheckpointError(f"检查点备份缺失：{checkpoint_id}")
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_target = target.with_name(target.name + ".pasagent_restore.tmp")
            shutil.copy2(backup_path, tmp_target)
            tmp_target.replace(target)
            restored = True
            removed = False
        else:
            if target.exists():
                if target.is_dir():
                    raise CheckpointError(f"目标变为目录，拒绝自动删除：{target}")
                target.unlink()
                removed = True
            else:
                removed = False
            restored = False
        meta["status"] = "rolled_back"
        meta["rolled_back_at"] = _utc_now()
        self._write_meta(cp_dir, meta)
        return {
            "ok": True,
            "checkpoint_id": checkpoint_id,
            "path": meta.get("path_display") or str(target),
            "restored_existing": restored,
            "removed_created": removed,
        }

    def get(self, checkpoint_id: str) -> Dict[str, Any]:
        return self._load_meta(checkpoint_id)

    def list(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        entries: List[Dict[str, Any]] = []
        if not self.directory.exists():
            return entries
        for child in self.directory.iterdir():
            if not child.is_dir() or not _CHECKPOINT_ID_RE.match(child.name):
                continue
            meta_path = child / "meta.json"
            if not meta_path.exists():
                continue
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            entries.append(meta)
        entries.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
        if limit is not None and limit >= 0:
            entries = entries[:limit]
        return entries

    def count(self) -> int:
        return len(self.list())

    def prune(self) -> int:
        entries = self.list()
        removed = 0
        for meta in entries[self.max_entries:]:
            cp_id = str(meta.get("id") or "")
            if not _CHECKPOINT_ID_RE.match(cp_id):
                continue
            cp_dir = self.directory / cp_id
            try:
                shutil.rmtree(cp_dir)
                removed += 1
            except OSError:
                pass
        return removed