# -*- coding: utf-8 -*-
"""听写润色客户端：通过 LingoFuse 调用 pasAgent v3 的 LLM 服务。

定位：把一段 ASR/听写原始文本交给正在运行的 pasAgent v3
（llm_service / llm_proxy / llm_proxy_tool）做保守润色，只输出润色后的正文。
它是 zASR-zh-context 的可选 LLM 润色后端，也可以单独在命令行使用。

示例：
  python -X utf8 asr_polish.py --text "嗯，那个，预算五万元，周三下午三点半开会"
  python -X utf8 asr_polish.py --file 识别结果.txt --style meeting --json
  python -X utf8 asr_polish.py --text "..." --endpoint ipc:llm_service --server-app LLM_Service

依赖：本仓库的 lingofuse 包与 LingoFuse 运行时；需要已启动一个 pasAgent v3 LLM 服务。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

# 与 llm_test.py 一致：保证从 src/ 直接运行时可以导入本仓库的 lingofuse
_SRC_DIR = Path(__file__).resolve().parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from lingofuse import (  # noqa: E402
    register_p2p_notify,
    set_option,
)
from lingofuse._lf_native import (  # noqa: E402
    LF_Call,
    LF_ExitMainThread,
    LF_FreeData,
    LF_PrepareClient,
    LF_PrepareDone,
    LF_ResetPrepare,
    LF_SetPos,
    LF_Shutdown,
)
from lingofuse.core import DataHandle  # noqa: E402
from lingofuse.lf_io import cstr, read_json, write_json  # noqa: E402

DEFAULT_ENDPOINT = "ipc:llm_service"
DEFAULT_SERVER_APP = "LLM_Service"
DEFAULT_NOTIFY_API = "llm_stream"
DEFAULT_TIMEOUT_MS = 180000

STYLE_HINTS = {
    "dictation": "忠实听写整理：最小必要地补标点、顺句、去赘词，保持说话人的原意与语气。",
    "meeting": "会议记录：在忠实原意的前提下整理成清晰的会议书面表达，保留所有事实、数字与人名。",
    "note": "精简笔记：在不丢失关键信息的前提下让句子更紧凑清晰，不补充原文没有的内容。",
}

SYSTEM_PROMPT = """你是一个严谨的中文语音听写润色器。你的唯一任务是把用户提供的识别文本整理成通顺、准确、忠实原意的中文书面文本。

必须遵守：
1. 只做润色：删除口语赘词和重复、修正语序和断句、补全标点、让表达更通顺。
2. 禁止添加原文中不存在的事实、人名、地名、机构名、数字、日期、单位、评价或结论；禁止编造和扩写。不得合并、拆分或改变原句之间的逻辑关系和主语归属，不得把另起话题的分句并入前一句。
3. 不改变原文的人称、语气和核心意思，不要把口语强行改成公文、新闻稿或营销文案。
4. 严格保留所有专有名词、英文缩写、数字、金额、时间和单位；保留原文已有的阿拉伯数字、金额、时间和百分比写法，不要改回中文数字；如果用户提供了参考上下文，按参考上下文统一专名写法。
5. 只输出润色后的正文，不要输出解释、标题、列表符号、引号包裹、思维过程或 Markdown 代码块。
6. 如果原文已经通顺，可以只做最小必要修整或原样输出。
7. 尽量保持原文逗号/句号分隔的分句顺序与边界，只做局部通顺化，不要跨分句搬移信息或合并多个分句。"""


@dataclass
class PolishStreamState:
    finish_event: threading.Event
    lock: threading.Lock
    chunks: list[str]
    finish_reason: Optional[str] = None
    error_message: Optional[str] = None


def _remote_call(
    server_app: str,
    api_name: str,
    request_json: Dict[str, Any],
    timeout_ms: int,
) -> Optional[Dict[str, Any]]:
    hnd = None
    res_hnd = None
    try:
        hnd = DataHandle(api_name)
        write_json(hnd.raw, request_json)
        res_hnd = LF_Call(cstr(server_app), hnd.raw, timeout_ms)
    finally:
        if hnd is not None:
            try:
                hnd.free()
            except Exception:
                pass
    if not res_hnd:
        return None
    try:
        resp = DataHandle._from_raw(res_hnd, owned=True)
    except Exception:
        try:
            LF_FreeData(res_hnd)
        except Exception:
            pass
        return None
    try:
        LF_SetPos(resp.raw, 0)
        return read_json(resp.raw)
    except Exception:
        return None
    finally:
        try:
            resp.free()
        except Exception:
            pass


def _build_prompt(text: str, context: str = "", style: str = "dictation") -> str:
    style_line = STYLE_HINTS.get(style, STYLE_HINTS["dictation"])
    parts = [
        "【润色风格】" + style_line,
        "",
        "【听写原文】",
        text,
    ]
    if context.strip():
        parts += [
            "",
            "【参考上下文（只用于统一专名与理解话题，不得从中编造原文没有的事实）】",
            context.strip()[:2000],
        ]
    parts += ["", "请只输出润色后的正文："]
    return "\n".join(parts)


def _clean_output(text: str) -> str:
    s = (text or "").strip()
    if s.startswith("```"):
        lines = s.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        s = "\n".join(lines).strip()
    for prefix in ("润色后：", "润色后:", "整理后：", "整理后:", "正文：", "正文:"):
        if s.startswith(prefix):
            s = s[len(prefix):].strip()
    return s


def polish_via_pasagent(
    text: str,
    *,
    context: str = "",
    style: str = "dictation",
    endpoint: str = DEFAULT_ENDPOINT,
    server_app: str = DEFAULT_SERVER_APP,
    notify_api: str = DEFAULT_NOTIFY_API,
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
    thinking: bool = False,
) -> Dict[str, Any]:
    """Blocking polish call. Returns a JSON-serializable dict."""
    t0 = time.perf_counter()
    text = (text or "").strip()
    if not text:
        return {"ok": False, "error": "empty_text", "text": "", "provider": "pasagent"}

    state = PolishStreamState(threading.Event(), threading.Lock(), [])

    def on_llm_stream(_trigger, inp: DataHandle) -> None:
        try:
            if inp.get_size() == 0:
                return
            LF_SetPos(inp.raw, 0)
            data = read_json(inp.raw)
            if not isinstance(data, dict):
                return
            msg_type = data.get("type")
            if msg_type == "chunk":
                text_piece = data.get("text", "")
                if text_piece:
                    with state.lock:
                        state.chunks.append(text_piece)
            elif msg_type == "think":
                # 思考/推理内容不属于润色正文，直接忽略。
                return
            elif msg_type == "error":
                state.error_message = str(data.get("message", "unknown_error"))
                state.finish_event.set()
            elif msg_type == "finish":
                state.finish_reason = str(data.get("reason", "stop"))
                state.finish_event.set()
        except Exception as exc:  # noqa: BLE001 - callback must never hang caller
            state.error_message = "callback_error: %s: %s" % (type(exc).__name__, exc)
            state.finish_event.set()

    session_id: Optional[str] = None
    try:
        LF_ResetPrepare()
        set_option("Wait_Connection_ReadyOk", "True")
        register_p2p_notify(
            notify_api,
            on_llm_stream,
            "ASR polish stream callback (UID-addressed client)",
        )
        if LF_PrepareClient(cstr(endpoint), None) == -1:
            return {
                "ok": False,
                "error": "unable_to_connect_endpoint: %s" % endpoint,
                "text": "",
                "provider": "pasagent",
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
            }
        if LF_PrepareDone() != 1:
            return {
                "ok": False,
                "error": "lingofuse_prepare_failed",
                "text": "",
                "provider": "pasagent",
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
            }

        create_payload: Dict[str, Any] = {"system_message": SYSTEM_PROMPT}
        resp = _remote_call(server_app, "create_session", create_payload, timeout_ms)
        if not resp or resp.get("code") != 0 or not isinstance(resp.get("session_id"), str):
            return {
                "ok": False,
                "error": "create_session_failed: %s" % (resp,),
                "text": "",
                "provider": "pasagent",
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
            }
        session_id = resp["session_id"]

        user_content = _build_prompt(text, context=context, style=style)
        gen_payload = {
            "session_id": session_id,
            "content": user_content,
            "prompt": "",
            "options": {"thinking": bool(thinking)},
        }
        resp = _remote_call(server_app, "generate", gen_payload, timeout_ms)
        if not resp or resp.get("code") != 0:
            return {
                "ok": False,
                "error": "generate_failed: %s" % (resp,),
                "text": "",
                "provider": "pasagent",
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
            }

        wait_seconds = max(1.0, timeout_ms / 1000.0 + 5.0)
        if not state.finish_event.wait(timeout=wait_seconds):
            return {
                "ok": False,
                "error": "timeout_waiting_finish",
                "text": "",
                "provider": "pasagent",
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
            }
        if state.error_message:
            return {
                "ok": False,
                "error": state.error_message,
                "text": "",
                "provider": "pasagent",
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
            }

        with state.lock:
            raw_text = "".join(state.chunks)
        cleaned = _clean_output(raw_text)
        return {
            "ok": bool(cleaned),
            "error": "" if cleaned else "empty_response",
            "text": cleaned,
            "raw_text": raw_text,
            "provider": "pasagent",
            "endpoint": endpoint,
            "server_app": server_app,
            "finish_reason": state.finish_reason or "",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
        }
    finally:
        if session_id:
            try:
                _remote_call(
                    server_app,
                    "close_session",
                    {"session_id": session_id, "cancel_running": False},
                    min(timeout_ms, 10000),
                )
            except Exception:
                pass
        try:
            LF_ExitMainThread()
            LF_Shutdown()
        except Exception:
            pass


def _read_input(text: Optional[str], file_path: Optional[str]) -> str:
    if text is not None:
        return text
    if file_path:
        return Path(file_path).read_text(encoding="utf-8")
    if not sys.stdin.isatty():
        return sys.stdin.read()
    return ""


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="asr_polish.py",
        description="通过 pasAgent v3 的 LLM 服务润色中文听写文本（只输出润色后正文）。",
    )
    parser.add_argument("--text", "-t", help="待润色文本")
    parser.add_argument("--file", "-f", help="从 UTF-8 文本文件读取待润色文本")
    parser.add_argument("--context", "-c", default="", help="参考上下文（专名/话题/会议背景）")
    parser.add_argument("--style", choices=sorted(STYLE_HINTS), default="dictation", help="润色风格")
    parser.add_argument("--endpoint", default=os.environ.get("LINGOFUSE_ENDPOINT", DEFAULT_ENDPOINT),
                        help="LingoFuse 端点（默认 ipc:llm_service）")
    parser.add_argument("--server-app", default=os.environ.get("LLM_SERVER_APP", DEFAULT_SERVER_APP),
                        help="pasAgent v3 服务应用名（默认 LLM_Service）")
    parser.add_argument("--notify-api", default=os.environ.get("LLM_NOTIFY_API", DEFAULT_NOTIFY_API),
                        help="流式回调 API 名（默认 llm_stream）")
    parser.add_argument("--timeout", type=int, default=int(os.environ.get("LINGOFUSE_TIMEOUT", DEFAULT_TIMEOUT_MS)),
                        help="超时毫秒数（默认 180000）")
    parser.add_argument("--thinking", action="store_true", help="请求模型开启思考模式（默认关闭）")
    parser.add_argument("--json", action="store_true", help="输出 JSON 结果")
    parser.add_argument("--result-file", help="把 JSON 结果写入指定 UTF-8 文件（避免被 LingoFuse 原生日志混入 stdout）")
    args = parser.parse_args(argv)

    text = _read_input(args.text, args.file).strip()
    if not text:
        parser.error("请通过 --text、--file 或 stdin 提供文本")

    result = polish_via_pasagent(
        text,
        context=args.context,
        style=args.style,
        endpoint=args.endpoint,
        server_app=args.server_app,
        notify_api=args.notify_api,
        timeout_ms=args.timeout,
        thinking=args.thinking,
    )
    if args.result_file:
        Path(args.result_file).write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    if args.json and not args.result_file:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif result.get("ok"):
        print(result.get("text", ""))
    else:
        print("润色失败：" + str(result.get("error")), file=sys.stderr)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())