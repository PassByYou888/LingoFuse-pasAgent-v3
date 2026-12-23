#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Command-line entry point for the pasAgent application hub."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from hub_config import HubConfig, HubConfigError
from hub_eval import (
    EvalError,
    build_compat_matrix,
    build_metrics,
    read_trace,
    replay_task,
    run_benchmark,
)
from hub_policy import PermissionPolicy
from hub_runtime import HubRuntime


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pasagent_hub",
        description="pasAgent 应用中枢：统一模型、工具、权限、记忆、计划与多语言连接器。",
    )
    parser.add_argument(
        "--config",
        default="pasagent.hub.json",
        help="Hub JSON 配置文件路径（默认 pasagent.hub.json）",
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--manifest", action="store_true", help="输出能力清单 JSON")
    action.add_argument("--check", action="store_true", help="校验配置并输出诊断")
    action.add_argument("--list-tools", action="store_true", help="加载连接器并列出工具")
    action.add_argument("--health", action="store_true", help="检查连接器健康状态与安全策略")
    action.add_argument("--checkpoints", action="store_true", help="列出工具调用检查点")
    action.add_argument("--rollback", metavar="CHECKPOINT_ID", help="回滚到指定检查点的文件状态")
    action.add_argument("--workflows", action="store_true", help="列出已配置的工作流")
    action.add_argument("--list-tasks", action="store_true", help="列出编排任务记录")
    action.add_argument("--task", metavar="TASK_ID", help="读取单个任务状态")
    action.add_argument("--cancel-task", metavar="TASK_ID", help="取消任务")
    action.add_argument("--resume-task", metavar="TASK_ID", help="恢复失败或取消的任务")
    action.add_argument("--run-workflow", metavar="NAME", help="运行指定工作流")
    action.add_argument("--spawn-agent", metavar="PROMPT", help="启动子智能体任务")
    action.add_argument("--triggers", action="store_true", help="列出触发器与运行状态")
    action.add_argument("--run-due", action="store_true", help="运行到期的定时触发器")
    action.add_argument("--emit-event", metavar="EVENT_NAME", help="发送事件触发器")
    action.add_argument("--watch-triggers", action="store_true", help="启动触发器调度循环直到 Ctrl+C")
    action.add_argument("--metrics", action="store_true", help="输出任务成功率、耗时、令牌与成本报表")
    action.add_argument("--trace-task", metavar="TASK_ID", help="输出指定任务的结构化追踪记录")
    action.add_argument("--replay-task", metavar="TASK_ID", help="回放指定任务轨迹并校验一致性")
    action.add_argument("--compat-matrix", action="store_true", help="输出连接器兼容矩阵")
    action.add_argument(
        "--mcp-server",
        action="store_true",
        help="以 MCP stdio 服务端运行，向外部智能体暴露中枢工具",
    )
    action.add_argument(
        "--benchmark",
        nargs="?",
        const="__default__",
        metavar="SUITE_JSON",
        help="运行基准套件（省略路径时使用 evaluation.benchmark_file）并执行回归门禁",
    )
    action.add_argument("--prompt", help="执行单轮任务")
    action.add_argument("--interactive", action="store_true", help="进入多轮交互模式")
    parser.add_argument("--benchmark-output", metavar="PATH", help="基准报告输出 JSON 路径")
    parser.add_argument("--benchmark-baseline", metavar="PATH", help="与历史基准报告对比回归")
    parser.add_argument("--no-gate", action="store_true", help="运行基准但不以门禁结果决定退出码")
    parser.add_argument("--agent", default="default", help="子智能体名称（--spawn-agent 使用）")
    parser.add_argument("--workflow-input", default="", help="工作流 input 文本")
    parser.add_argument("--event-payload", default="", help="事件 payload（JSON 或纯文本）")
    parser.add_argument("--background", action="store_true", help="异步提交任务，不等待完成")
    parser.add_argument("--image", action="append", default=[], help="随 --prompt 发送的图片路径，可重复")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    parser.add_argument("--show-thinking", action="store_true", help="打印模型 reasoning 事件")
    parser.add_argument("--ask-approval", action="store_true", help="需要审批时在终端询问 y/n")
    return parser


def _terminal_approval(tool_name: str, risk: str, arguments: Dict[str, Any]) -> bool:
    preview = json.dumps(arguments, ensure_ascii=False)[:300]
    try:
        answer = input(
        f"允许工具 {tool_name}（风险：{risk}，含工作区外写入二次确认）执行吗？"
        f"参数：{preview} [y/N] "
    )
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


def _load_config(path: str) -> HubConfig:
    try:
        return HubConfig.load(path)
    except HubConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        raise SystemExit(2)


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not (
        args.manifest or args.check or args.list_tools or args.health
        or args.checkpoints or args.rollback
        or args.workflows or args.list_tasks or args.task or args.cancel_task
        or args.resume_task or args.run_workflow is not None or args.spawn_agent is not None
        or args.triggers or args.run_due or args.emit_event or args.watch_triggers
        or args.metrics or args.trace_task or args.replay_task or args.compat_matrix
        or args.benchmark is not None
        or args.mcp_server
        or args.prompt is not None or args.interactive
    ):
        parser.print_help()
        return 2
    config = _load_config(args.config)

    if args.manifest:
        policy = PermissionPolicy(
            str(config.agent.get("permission_mode") or "standard"),
            **config.policy_kwargs(),
        )
        print(json.dumps(config.manifest(policy), ensure_ascii=False, indent=2))
        return 0

    if args.checkpoints:
        store = config.build_checkpoint_store()
        if store is None:
            print(json.dumps({"ok": True, "enabled": False, "checkpoints": []}, ensure_ascii=False, indent=2))
            return 0
        print(json.dumps({
            "ok": True,
            "enabled": True,
            "count": store.count(),
            "checkpoints": store.list(limit=50),
        }, ensure_ascii=False, indent=2))
        return 0

    if args.rollback:
        store = config.build_checkpoint_store()
        if store is None:
            print(json.dumps({"ok": False, "error": "检查点功能未启用"}, ensure_ascii=False, indent=2))
            return 1
        try:
            report = store.rollback(args.rollback)
        except Exception as exc:
            print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False, indent=2))
            return 1
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.check:
        report = config.check()
        report["manifest"] = config.manifest()
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1

    callback = _terminal_approval if args.ask_approval else None
    runtime = HubRuntime(config, approval_callback=callback)
    try:
        if args.mcp_server:
            from hub_mcp_server import serve_stdio

            return serve_stdio(runtime)

        if args.list_tools:
            payload = {
                "manifest": runtime.manifest(),
                "tools": runtime.list_tools(),
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0

        if args.health:
            report = runtime.health()
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report.get("ok") else 1

        def _orchestration_ready() -> bool:
            if runtime.orchestrator is None:
                print(json.dumps(
                    {"ok": False, "error": "orchestration 已在配置中禁用"},
                    ensure_ascii=False,
                    indent=2,
                ))
                return False
            return True

        if args.metrics:
            if not _orchestration_ready():
                return 1
            try:
                report = build_metrics(runtime)
            except EvalError as exc:
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
                return 1
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0

        if args.trace_task:
            if not _orchestration_ready():
                return 1
            try:
                runtime.orchestrator.get_task(args.trace_task)
            except Exception as exc:
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
                return 1
            records = read_trace(config, args.trace_task, limit=0)
            payload = {
                "ok": True,
                "task_id": args.trace_task,
                "trace_file": str(config.evaluation_trace_file),
                "trace_enabled": bool(config.evaluation_enabled),
                "count": len(records),
                "records": records,
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0

        if args.replay_task:
            if not _orchestration_ready():
                return 1
            try:
                replay = replay_task(runtime, args.replay_task)
            except EvalError as exc:
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
                return 1
            print(json.dumps(replay, ensure_ascii=False, indent=2))
            return 0 if replay.get("ok") else 1

        if args.compat_matrix:
            try:
                matrix = build_compat_matrix(runtime)
            except EvalError as exc:
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
                return 1
            print(json.dumps(matrix, ensure_ascii=False, indent=2))
            return 0 if matrix.get("ok") else 1

        if args.benchmark is not None:
            if not _orchestration_ready():
                return 1
            suite_path = None if args.benchmark == "__default__" else args.benchmark
            try:
                report = run_benchmark(
                    runtime,
                    suite_path,
                    output_path=args.benchmark_output,
                    baseline_path=args.benchmark_baseline,
                    apply_gate=not args.no_gate,
                )
            except EvalError as exc:
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
                return 1
            print(json.dumps(report, ensure_ascii=False, indent=2))
            if args.no_gate:
                return 0
            return 0 if report.get("gate", {}).get("ok") else 1

        if args.workflows:
            if not _orchestration_ready():
                return 1
            payload = {
                "workflows": {
                    name: {
                        "description": str(definition.get("description") or ""),
                        "nodes": definition.get("nodes") or [],
                        "output": str(definition.get("output") or ""),
                    }
                    for name, definition in runtime.orchestrator.workflows.items()
                }
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0

        if args.list_tasks:
            if not _orchestration_ready():
                return 1
            print(json.dumps(
                runtime.orchestrator.list_tasks(limit=50),
                ensure_ascii=False,
                indent=2,
            ))
            return 0

        if args.task:
            if not _orchestration_ready():
                return 1
            try:
                task = runtime.orchestrator.get_task(args.task)
                print(json.dumps(task, ensure_ascii=False, indent=2))
                return 0
            except Exception as exc:
                print(json.dumps(
                    {"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                    ensure_ascii=False,
                    indent=2,
                ))
                return 1

        if args.cancel_task:
            if not _orchestration_ready():
                return 1
            try:
                result = runtime.orchestrator.cancel_task(args.cancel_task)
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0 if result.get("ok") else 1
            except Exception as exc:
                print(json.dumps(
                    {"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                    ensure_ascii=False,
                    indent=2,
                ))
                return 1

        if args.resume_task:
            if not _orchestration_ready():
                return 1
            try:
                result = runtime.orchestrator.resume_task(
                    args.resume_task,
                    wait=not args.background,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0 if result.get("status") in ("pending", "running", "succeeded") else 1
            except Exception as exc:
                print(json.dumps(
                    {"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                    ensure_ascii=False,
                    indent=2,
                ))
                return 1

        if args.run_workflow is not None:
            if not _orchestration_ready():
                return 1
            try:
                result = runtime.orchestrator.run_workflow(
                    args.run_workflow,
                    args.workflow_input,
                    wait=not args.background,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0 if result.get("status") in ("pending", "running", "succeeded") else 1
            except Exception as exc:
                print(json.dumps(
                    {"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                    ensure_ascii=False,
                    indent=2,
                ))
                return 1

        if args.spawn_agent is not None:
            if not _orchestration_ready():
                return 1
            try:
                result = runtime.orchestrator.submit_agent(
                    name="cli",
                    prompt=args.spawn_agent,
                    agent=args.agent,
                    wait=not args.background,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0 if result.get("status") in ("pending", "running", "succeeded") else 1
            except Exception as exc:
                print(json.dumps(
                    {"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                    ensure_ascii=False,
                    indent=2,
                ))
                return 1

        if args.triggers:
            if not _orchestration_ready():
                return 1
            print(json.dumps(
                runtime.triggers.list_triggers() if runtime.triggers is not None else [],
                ensure_ascii=False,
                indent=2,
            ))
            return 0

        if args.run_due:
            if not _orchestration_ready():
                return 1
            results = runtime.triggers.run_due(wait=not args.background) if runtime.triggers else []
            print(json.dumps(results, ensure_ascii=False, indent=2))
            return 0

        if args.emit_event:
            if not _orchestration_ready():
                return 1
            raw_payload: Any = {}
            if args.event_payload.strip():
                try:
                    parsed_payload = json.loads(args.event_payload)
                    raw_payload = parsed_payload if isinstance(parsed_payload, dict) else {
                        "text": args.event_payload
                    }
                except json.JSONDecodeError:
                    raw_payload = {"text": args.event_payload}
            results = (
                runtime.triggers.emit_event(
                    args.emit_event,
                    payload=raw_payload,
                    wait=not args.background,
                )
                if runtime.triggers else []
            )
            print(json.dumps(results, ensure_ascii=False, indent=2))
            return 0

        if args.watch_triggers:
            if not _orchestration_ready():
                return 1
            if runtime.triggers is None:
                print(json.dumps({"ok": False, "error": "触发器未初始化"}, ensure_ascii=False, indent=2))
                return 1
            runtime.triggers.start_scheduler()
            print("触发器调度已启动；按 Ctrl+C 停止。")
            try:
                while True:
                    time.sleep(1.0)
            except KeyboardInterrupt:
                print()
            return 0

        agent = runtime.build_agent()
        if args.show_thinking:
            def on_event(event: Dict[str, Any]) -> None:
                if event.get("type") == "reasoning" and event.get("text"):
                    print(str(event.get("text")), end="", flush=True)
        else:
            on_event = None

        if args.prompt is not None:
            result = agent.run_turn(args.prompt, args.image or None, on_event=on_event)
            if args.json:
                print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
            else:
                print(result.answer)
                if not result.ok:
                    print(f"错误：{result.error}", file=sys.stderr)
            return 0 if result.ok else 1

        print("pasAgent Hub 交互模式；输入 exit 或 quit 退出，/health 查看连接器，/reload 热重载配置。")
        while True:
            try:
                text = input("你> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not text:
                continue
            if text.lower() in ("exit", "quit", "退出"):
                break
            if text.lower() in ("/health", "health", "/状态"):
                print(json.dumps(runtime.health(), ensure_ascii=False, indent=2))
                continue
            if text.lower() in ("/reload", "reload", "/重载"):
                try:
                    report = runtime.reload()
                    agent = runtime.build_agent()
                    print("配置已重载。")
                    print(json.dumps(report, ensure_ascii=False, indent=2))
                except Exception as exc:
                    print(f"重载失败：{exc}", file=sys.stderr)
                continue
            if text.lower() in ("/checkpoints", "checkpoints", "/检查点"):
                store = runtime.checkpoints
                if store is None:
                    print("检查点功能未启用。")
                else:
                    print(json.dumps(store.list(limit=20), ensure_ascii=False, indent=2))
                continue
            if text.lower().startswith("/rollback "):
                if runtime.checkpoints is None:
                    print("检查点功能未启用。", file=sys.stderr)
                    continue
                try:
                    print(json.dumps(runtime.checkpoints.rollback(text.split(None, 1)[1].strip()), ensure_ascii=False, indent=2))
                except Exception as exc:
                    print(f"回滚失败：{exc}", file=sys.stderr)
                continue
            lowered = text.lower()
            if lowered in ("/tasks", "/任务"):
                if runtime.orchestrator is None:
                    print("编排功能未启用。")
                else:
                    print(json.dumps(runtime.orchestrator.list_tasks(limit=20), ensure_ascii=False, indent=2))
                continue
            if lowered.startswith("/task "):
                if runtime.orchestrator is None:
                    print("编排功能未启用。")
                    continue
                try:
                    print(json.dumps(runtime.orchestrator.get_task(text.split(None, 1)[1].strip()), ensure_ascii=False, indent=2))
                except Exception as exc:
                    print(f"读取任务失败：{exc}", file=sys.stderr)
                continue
            if lowered.startswith("/cancel "):
                if runtime.orchestrator is None:
                    print("编排功能未启用。")
                    continue
                try:
                    print(json.dumps(runtime.orchestrator.cancel_task(text.split(None, 1)[1].strip()), ensure_ascii=False, indent=2))
                except Exception as exc:
                    print(f"取消任务失败：{exc}", file=sys.stderr)
                continue
            if lowered.startswith("/resume "):
                if runtime.orchestrator is None:
                    print("编排功能未启用。")
                    continue
                try:
                    print(json.dumps(runtime.orchestrator.resume_task(text.split(None, 1)[1].strip(), wait=True), ensure_ascii=False, indent=2))
                except Exception as exc:
                    print(f"恢复任务失败：{exc}", file=sys.stderr)
                continue
            if lowered in ("/workflows", "/工作流"):
                if runtime.orchestrator is None:
                    print("编排功能未启用。")
                else:
                    print(json.dumps(sorted(runtime.orchestrator.workflows.keys()), ensure_ascii=False))
                continue
            if lowered.startswith("/workflow "):
                if runtime.orchestrator is None:
                    print("编排功能未启用。")
                    continue
                parts = text.split(None, 2)
                payload = parts[1] if len(parts) > 1 else ""
                wf_input = parts[2] if len(parts) > 2 else ""
                try:
                    print(json.dumps(runtime.orchestrator.run_workflow(payload, wf_input, wait=True), ensure_ascii=False, indent=2))
                except Exception as exc:
                    print(f"运行工作流失败：{exc}", file=sys.stderr)
                continue
            if lowered in ("/triggers", "/触发器"):
                if runtime.triggers is None:
                    print("触发器未启用。")
                else:
                    print(json.dumps(runtime.triggers.list_triggers(), ensure_ascii=False, indent=2))
                continue
            if lowered in ("/run-due", "/运行到期"):
                if runtime.triggers is None:
                    print("触发器未启用。")
                else:
                    print(json.dumps(runtime.triggers.run_due(wait=True), ensure_ascii=False, indent=2))
                continue
            result = agent.run_turn(text, None, on_event=on_event)
            if args.json:
                print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
            else:
                print(f"助手> {result.answer}")
                if not result.ok:
                    print(f"错误：{result.error}", file=sys.stderr)
        return 0
    finally:
        runtime.close()


if __name__ == "__main__":
    raise SystemExit(main())