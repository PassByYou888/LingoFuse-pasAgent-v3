#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Terminal UI for the pasAgent application hub (standard library only).

The TUI talks to a HubRuntime in-process, which makes it usable over SSH,
inside CI logs, or on Windows terminals where curses is unavailable.  It
supports a dashboard plus chat, background tasks, workflows, triggers,
checkpoints and hot reload.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from hub_checkpoint import CheckpointError
    from hub_config import HubConfig, HubConfigError
    from hub_eval import (
        EvalError,
        build_compat_matrix,
        build_metrics,
        format_compat_text,
        format_metrics_text,
        read_trace,
        replay_task,
    )
    from hub_orchestrator import OrchestrationError, WorkflowError
    from hub_runtime import HubRuntime
    from hub_triggers import TriggerError
except ImportError:  # pragma: no cover - package import fallback
    from .hub_checkpoint import CheckpointError  # type: ignore
    from .hub_config import HubConfig, HubConfigError  # type: ignore
    from .hub_eval import (  # type: ignore
        EvalError,
        build_compat_matrix,
        build_metrics,
        format_compat_text,
        format_metrics_text,
        read_trace,
        replay_task,
    )
    from .hub_orchestrator import OrchestrationError, WorkflowError  # type: ignore
    from .hub_runtime import HubRuntime  # type: ignore
    from .hub_triggers import TriggerError  # type: ignore


class TUIError(RuntimeError):
    """Raised for invalid TUI commands."""


HELP_TEXT = """可用命令：
  dashboard | d                 显示总览
  chat [@agent] <消息>          同步对话（默认 default 智能体）
  submit [@agent] <任务>        提交后台任务
  tasks [status]                列出任务（可按 running/succeeded/failed 过滤）
  task <id>                     查看任务详情
  cancel <id>                   取消任务
  resume <id>                   恢复失败/已取消的任务
  workflows                     列出工作流
  workflow <name> [input]       运行工作流（同步等待）
  triggers                      列出触发器
  run-due                       运行到期触发器
  event <name> [json]           发送事件
  checkpoints                   列出检查点
  rollback <checkpoint_id>      回滚检查点
  metrics                       任务成功率、耗时、令牌与成本摘要
  compat                        连接器兼容矩阵
  trace <id>                    查看任务结构化追踪记录
  replay <id>                   回放任务轨迹并校验一致性
  reload                        热重载配置
  clear                         清屏
  help | ?                      显示本帮助
  quit | exit | q               退出"""


class HubTUI:
    """Line-oriented interactive shell for a HubRuntime."""

    def __init__(
        self,
        config_path: str | Path,
        *,
        color: bool = True,
    ) -> None:
        self.config_path = Path(config_path).expanduser().resolve()
        self.config = HubConfig.load(self.config_path)
        self.runtime = HubRuntime(self.config)
        self.color = bool(color and sys.stdout.isatty() and not os.environ.get("NO_COLOR"))
        self.last_task_id: Optional[str] = None

    def close(self) -> None:
        try:
            self.runtime.close()
        except Exception:
            pass

    # ------------------------------------------------------------------ paint
    def _c(self, text: str, code: str) -> str:
        if not self.color:
            return text
        return f"\033[{code}m{text}\033[0m"

    def _title(self, text: str) -> str:
        return self._c(text, "1;36")

    def _ok(self, text: str) -> str:
        return self._c(text, "32")

    def _warn(self, text: str) -> str:
        return self._c(text, "33")

    def _bad(self, text: str) -> str:
        return self._c(text, "31")

    def _dim(self, text: str) -> str:
        return self._c(text, "90")

    def _rule(self, width: int = 64) -> str:
        return self._dim("-" * width)

    # ----------------------------------------------------------------- render
    def render_dashboard(self) -> str:
        health = self.runtime.health()
        manifest = self.runtime.manifest()
        orchestration = health.get("orchestration") or {}
        deployment = manifest.get("deployment") or {}
        evaluation = manifest.get("evaluation") or {}
        counts = orchestration.get("tasks") or {}
        lines: List[str] = []
        lines.append(self._title("pasAgent Hub TUI"))
        lines.append(self._rule())
        lines.append(f"版本      : {manifest.get('hub_version', '?')}  (schema {manifest.get('schema_version', '?')})")
        lines.append(f"工作区    : {manifest.get('workspace', '-')}")
        model = manifest.get("model") or {}
        lines.append(f"模型      : {model.get('provider', '-')} / {model.get('model', '-')}")
        lines.append(f"工具数    : {health.get('tools', 0)}")
        lines.append(f"编排      : {'启用' if orchestration.get('enabled', manifest.get('orchestration', {}).get('enabled')) else '禁用'}")
        lines.append(
            "任务      : 运行 %s / 排队 %s / 成功 %s / 失败 %s / 取消 %s / 总计 %s"
            % (
                counts.get("running", 0),
                counts.get("pending", 0),
                counts.get("succeeded", 0),
                counts.get("failed", 0),
                counts.get("cancelled", 0),
                orchestration.get("total_tasks", 0),
            )
        )
        trigger_count = orchestration.get("triggers")
        if not isinstance(trigger_count, int):
            trigger_count = len(trigger_count or [])
        lines.append(
            "工作流    : %s 个；子智能体 : %s 个（含 default）；触发器 : %s 条"
            % (
                len(orchestration.get("workflows") or []),
                len(orchestration.get("subagents") or []),
                trigger_count,
            )
        )
        lines.append(
            "部署摘要  : %s:%s 鉴权=%s 令牌=%s 租户=%s"
            % (
                deployment.get("host", "-"),
                deployment.get("port", "-"),
                "启用" if deployment.get("auth_enabled") else "关闭",
                deployment.get("token_count", 0),
                ",".join(deployment.get("tenants") or ["default"]),
            )
        )
        gate = evaluation.get("gate") or {}
        lines.append(
            "评测运营  : %s 套件=%s 单价组=%s 门禁成功率>=%s 最大失败=%s"
            % (
                "启用" if evaluation.get("enabled", True) else "关闭",
                Path(str(evaluation.get("benchmark_file") or "-")).name,
                len(evaluation.get("pricing_keys") or []),
                gate.get("min_success_rate", 1.0),
                gate.get("max_failures", 0),
            )
        )
        lines.append("")
        lines.append(self._title("连接器"))
        connectors = health.get("connectors") or []
        if not connectors:
            lines.append("  (无)")
        for connector in connectors:
            status = str(connector.get("status") or "unknown")
            shown = self._ok(status) if status == "up" else self._bad(status)
            extra = f"  error={connector.get('error')}" if connector.get("error") else ""
            lines.append(
                "  - %-14s %-12s %-10s %s%s"
                % (
                    connector.get("id", "?"),
                    connector.get("kind", "?"),
                    connector.get("language", "-"),
                    shown,
                    extra,
                )
            )
        lines.append(self._rule())
        lines.append(self._dim("输入 help 查看命令，quit 退出。"))
        return "\n".join(lines)

    def _task_line(self, task: Dict[str, Any]) -> str:
        status = str(task.get("status") or "?")
        colored = {
            "succeeded": self._ok,
            "failed": self._bad,
            "cancelled": self._warn,
        }.get(status, lambda s: self._c(s, "36"))(status)
        return "  %-31s %-10s %-10s %-9s %s" % (
            str(task.get("id", "?")),
            colored,
            str(task.get("kind", "?")),
            str(task.get("agent") or "workflow"),
            str(task.get("name") or ""),
        )

    def render_tasks(self, status: Optional[str] = None) -> str:
        orchestrator = self.runtime.orchestrator
        if orchestrator is None:
            return self._warn("编排功能未启用。")
        tasks = orchestrator.list_tasks(limit=50, status=status)
        lines = [self._title(f"任务列表（{status or '全部'}）"), self._rule(78)]
        if not tasks:
            lines.append("  (无)")
        for task in tasks:
            lines.append(self._task_line(task))
        lines.append(self._rule(78))
        lines.append(self._dim("使用 task <id> 查看详情，cancel <id> 取消，resume <id> 恢复。"))
        return "\n".join(lines)

    def render_task(self, task_id: str) -> str:
        orchestrator = self.runtime.orchestrator
        if orchestrator is None:
            return self._warn("编排功能未启用。")
        task = orchestrator.get_task(task_id)
        lines = [self._title(f"任务 {task.get('id')}"), self._rule()]
        for field in (
            "name",
            "kind",
            "status",
            "agent",
            "attempts",
            "parent_id",
            "created_at",
            "started_at",
            "finished_at",
            "error",
        ):
            lines.append(f"{field:<13}: {task.get(field)}")
        result = task.get("result") or {}
        answer = result.get("answer")
        if answer:
            lines.append("")
            lines.append(self._title("回答"))
            lines.append(str(answer))
        lines.append("")
        lines.append(self._title("原始结果"))
        lines.append(json.dumps(result, ensure_ascii=False, indent=2))
        metadata = task.get("metadata") or {}
        if metadata.get("nodes"):
            lines.append("")
            lines.append(self._title("工作流节点状态"))
            lines.append(json.dumps(metadata.get("nodes"), ensure_ascii=False, indent=2))
        return "\n".join(lines)

    def render_workflows(self) -> str:
        orchestrator = self.runtime.orchestrator
        if orchestrator is None or not orchestrator.workflows:
            return self._warn("尚未配置工作流。")
        lines = [self._title("工作流"), self._rule()]
        for name, definition in orchestrator.workflows.items():
            lines.append(f"- {name}: {definition.get('description') or '未填写描述'}")
            for node in definition.get("nodes") or []:
                depends = node.get("depends_on") or []
                dep_text = f" <- {','.join(depends)}" if depends else ""
                if node.get("type") == "tool":
                    detail = f"tool={node.get('tool')}"
                else:
                    detail = f"agent={node.get('agent') or 'default'}"
                lines.append(f"    * {node.get('id')} [{node.get('type')}] {detail}{dep_text}")
        return "\n".join(lines)

    def render_triggers(self) -> str:
        triggers = self.runtime.triggers
        if triggers is None:
            return self._warn("触发器功能未启用。")
        items = triggers.list_triggers()
        lines = [self._title("触发器"), self._rule(78)]
        if not items:
            lines.append("  (无)")
        for trigger in items:
            state = trigger.get("state") or {}
            action = trigger.get("action") or {}
            condition = (
                f"every {trigger.get('every_seconds')}s"
                if trigger.get("type") == "interval"
                else (f"at {trigger.get('run_at')}" if trigger.get("type") == "once" else f"on {trigger.get('event')}")
            )
            action_text = (
                f"workflow={action.get('workflow')}"
                if action.get("workflow")
                else f"prompt={str(action.get('prompt') or '')[:60]}"
            )
            lines.append(
                "  - %-16s %-4s %-10s %-24s %s"
                % (
                    trigger.get("id", "?"),
                    "on" if trigger.get("enabled") else "off",
                    trigger.get("type", "?"),
                    condition,
                    action_text,
                )
            )
            lines.append(
                self._dim(
                    "      runs=%s last=%s next=%s%s"
                    % (
                        state.get("run_count", 0),
                        state.get("last_run") or "-",
                        state.get("next_run") or "-",
                        (" error=" + str(state.get("last_error"))) if state.get("last_error") else "",
                    )
                )
            )
        return "\n".join(lines)

    def render_checkpoints(self) -> str:
        store = self.runtime.checkpoints
        if store is None:
            return self._warn("检查点功能未启用。")
        items = store.list(limit=50)
        lines = [self._title("检查点"), self._rule()]
        if not items:
            lines.append("  (无)")
        for item in items:
            lines.append(
                "  - %-18s %-20s %s  %s"
                % (
                    item.get("id", "?"),
                    item.get("tool", "-"),
                    item.get("relative_path") or item.get("path") or "-",
                    item.get("created_at", "-"),
                )
            )
        return "\n".join(lines)

    # ---------------------------------------------------------------- dispatch
    def handle_command(self, line: str) -> str:
        """Execute one command and return printable text (never raises)."""
        raw = line.strip()
        if not raw:
            return ""
        try:
            argv = shlex.split(raw, posix=False)
        except ValueError as exc:
            return self._bad(f"命令解析失败：{exc}")
        if not argv:
            return ""
        cmd = argv[0].lower()
        args = argv[1:]
        try:
            if cmd in ("quit", "exit", "q"):
                return "__QUIT__"
            if cmd in ("help", "?", "h"):
                return HELP_TEXT
            if cmd in ("dashboard", "d"):
                return self.render_dashboard()
            if cmd == "chat":
                return self._cmd_chat(args)
            if cmd == "submit":
                return self._cmd_submit(args)
            if cmd == "tasks":
                return self.render_tasks(args[0] if args else None)
            if cmd == "task":
                if not args:
                    raise TUIError("用法：task <id>")
                return self.render_task(args[0])
            if cmd == "cancel":
                if not args:
                    raise TUIError("用法：cancel <id>")
                orchestrator = self._orchestrator()
                result = orchestrator.cancel_task(args[0])
                return self._ok("已请求取消：") + f" {args[0]} status={result.get('status')}"
            if cmd == "resume":
                if not args:
                    raise TUIError("用法：resume <id>")
                orchestrator = self._orchestrator()
                task = orchestrator.resume_task(args[0], wait=False)
                self.last_task_id = task.get("id")
                return self._ok("已恢复任务：") + f" {task.get('id')} status={task.get('status')}"
            if cmd == "workflows":
                return self.render_workflows()
            if cmd == "workflow":
                if not args:
                    raise TUIError("用法：workflow <name> [input]")
                orchestrator = self._orchestrator()
                name = args[0]
                text = " ".join(args[1:]) if len(args) > 1 else ""
                task = orchestrator.run_workflow(name, text, wait=True)
                self.last_task_id = task.get("id")
                return self._format_finished(task)
            if cmd == "triggers":
                return self.render_triggers()
            if cmd == "run-due":
                triggers = self.runtime.triggers
                if triggers is None:
                    return self._warn("触发器功能未启用。")
                results = triggers.run_due(wait=True)
                if not results:
                    return "没有到期的触发器。"
                return "\n".join(
                    f"  - {item.get('trigger_id')}: task={item.get('task_id')} status={item.get('status')}"
                    for item in results
                )
            if cmd == "event":
                if not args:
                    raise TUIError("用法：event <name> [json-payload]")
                triggers = self.runtime.triggers
                if triggers is None:
                    return self._warn("触发器功能未启用。")
                payload: Any = {}
                if len(args) > 1:
                    raw_payload = " ".join(args[1:]).strip()
                    try:
                        payload = json.loads(raw_payload)
                    except json.JSONDecodeError as exc:
                        raise TUIError(f"事件负载不是合法 JSON：{exc}") from exc
                results = triggers.emit_event(args[0], payload, wait=True)
                if not results:
                    return "事件已发送，但没有命中的触发器。"
                return "\n".join(
                    f"  - {item.get('trigger_id')}: task={item.get('task_id')} status={item.get('status')}"
                    for item in results
                )
            if cmd == "checkpoints":
                return self.render_checkpoints()
            if cmd == "metrics":
                self._orchestrator()
                return format_metrics_text(build_metrics(self.runtime))
            if cmd == "compat":
                return format_compat_text(build_compat_matrix(self.runtime))
            if cmd == "trace":
                if not args:
                    raise TUIError("用法：trace <task_id>")
                self._orchestrator().get_task(args[0])
                records = read_trace(self.runtime.config, args[0], limit=0)
                return self._ok("结构化追踪记录：") + "\n" + json.dumps(
                    records, ensure_ascii=False, indent=2
                )
            if cmd == "replay":
                if not args:
                    raise TUIError("用法：replay <task_id>")
                result = replay_task(self.runtime, args[0])
                return (
                    self._ok("轨迹回放一致：") if result.get("ok")
                    else self._warn("轨迹回放发现不一致：")
                ) + "\n" + json.dumps(result, ensure_ascii=False, indent=2)
            if cmd == "rollback":
                if not args:
                    raise TUIError("用法：rollback <checkpoint_id>")
                store = self.runtime.checkpoints
                if store is None:
                    return self._warn("检查点功能未启用。")
                result = store.rollback(args[0])
                return (self._ok if result.get("ok") else self._bad)(
                    json.dumps(result, ensure_ascii=False, indent=2)
                )
            if cmd == "reload":
                health = self.runtime.reload()
                return self._ok("配置已重载。") + f" tools={health.get('tools')} ok={health.get('ok')}"
            if cmd == "clear":
                if self.color:
                    return "\033[2J\033[H"
                return "\n" * 40
            raise TUIError(f"未知命令：{cmd}（输入 help 查看帮助）")
        except (
            TUIError,
            OrchestrationError,
            WorkflowError,
            TriggerError,
            CheckpointError,
            EvalError,
        ) as exc:
            return self._bad(f"错误：{exc}")
        except Exception as exc:  # pragma: no cover - defensive boundary
            return self._bad(f"内部错误：{type(exc).__name__}: {exc}")

    def _orchestrator(self):
        orchestrator = self.runtime.orchestrator
        if orchestrator is None:
            raise TUIError("编排功能未启用")
        return orchestrator

    @staticmethod
    def _split_agent(args: List[str]) -> tuple[str, str]:
        if not args:
            raise TUIError("缺少消息内容")
        agent = "default"
        rest = list(args)
        if rest[0].startswith("@") and len(rest[0]) > 1:
            agent = rest[0][1:]
            rest = rest[1:]
        prompt = " ".join(rest).strip()
        if not prompt:
            raise TUIError("缺少消息内容")
        return agent, prompt

    def _format_finished(self, task: Dict[str, Any]) -> str:
        status = task.get("status")
        lines = [f"任务 {task.get('id')} 状态={status} 智能体={task.get('agent') or task.get('kind')}"]
        if status == "succeeded":
            answer = ((task.get("result") or {}).get("answer") or "").strip()
            lines.append(answer or "(无文本回答)")
            lines.append(self._ok("完成"))
        elif status == "cancelled":
            lines.append(self._warn("已取消"))
        else:
            lines.append(self._bad(f"错误：{task.get('error') or '未知错误'}"))
        return "\n".join(lines)

    def _cmd_chat(self, args: List[str]) -> str:
        agent, prompt = self._split_agent(args)
        orchestrator = self._orchestrator()
        task = orchestrator.submit_agent(
            name="tui-chat",
            prompt=prompt,
            agent=agent,
            metadata={"source": "tui"},
            wait=True,
        )
        self.last_task_id = task.get("id")
        return self._format_finished(task)

    def _cmd_submit(self, args: List[str]) -> str:
        agent, prompt = self._split_agent(args)
        orchestrator = self._orchestrator()
        task = orchestrator.submit_agent(
            name="tui-task",
            prompt=prompt,
            agent=agent,
            metadata={"source": "tui"},
            wait=False,
        )
        self.last_task_id = task.get("id")
        return self._ok("任务已提交：") + f" {task.get('id')} status={task.get('status')}"

    # -------------------------------------------------------------------- run
    def run(self) -> None:
        print(self.render_dashboard())
        while True:
            try:
                line = input(self._c("hub> ", "1;33"))
            except (EOFError, KeyboardInterrupt):
                print()
                break
            output = self.handle_command(line)
            if output == "__QUIT__":
                break
            if output:
                print(output)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hub_tui",
        description="pasAgent Hub 终端控制台（in-process，无需启动 HTTP 服务）。",
    )
    parser.add_argument("--config", default="pasagent.hub.json", help="Hub JSON 配置路径")
    parser.add_argument("--once", action="store_true", help="打印一次总览后退出")
    parser.add_argument("--command", default=None, help="执行一条命令后退出，例如 tasks 或 task <id>")
    parser.add_argument("--no-color", action="store_true", help="禁用 ANSI 颜色")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        tui = HubTUI(args.config, color=not args.no_color)
    except (HubConfigError, Exception) as exc:
        print(f"启动失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    try:
        if args.command:
            output = tui.handle_command(args.command)
            if output and output != "__QUIT__":
                print(output)
            return 0
        if args.once:
            print(tui.render_dashboard())
            return 0
        tui.run()
        return 0
    finally:
        tui.close()


if __name__ == "__main__":
    raise SystemExit(main())