#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Command-line entry point for the pasAgent application hub."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from hub_config import HubConfig, HubConfigError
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
    action.add_argument("--prompt", help="执行单轮任务")
    action.add_argument("--interactive", action="store_true", help="进入多轮交互模式")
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