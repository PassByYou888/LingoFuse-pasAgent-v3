#!/usr/bin/env python3

import argparse
import json
import logging
import os
import queue
import shlex
import signal
import sys
import threading
import time
import traceback
import uuid
from typing import Any, Dict, List, Optional

from lingofuse import Server, set_option, check_uid, to_tp2p_uid
from lingofuse.core import DataHandle
from lingofuse._lf_native import LF_UID_Sequenced_Notify
from lingofuse.options import set_opt_debug
from lingofuse.lf_io import cstr, write_json

from llm_common.attachments import (
    Attachment,
    AttachmentError,
    build_user_content,
    placeholder_for,
    validate_attachments,
)
from llm_common.banner import join_list, print_banner, redact
from llm_common.capabilities import (
    SERVER_KIND_PROXY,
    build_capabilities,
    build_response,
    split_supported,
)
from llm_common.headers import (
    load_key_from_file,
    parse_extra_headers,
)
from llm_common.logging_setup import setup_logging
from llm_common.option_sanitizer import sanitize_options
from llm_common.runtime import (
    get_example_invocation,
    get_invocation_name,
)
from llm_common.session_base import SessionState
from llm_common.sse_client import OpenAIStreamClient

try:
    from providers import (
        ProviderConfigError,
        normalize_response_format,
        resolve_capabilities,
        resolve_provider,
    )
    _HAS_PROVIDERS = True
except ImportError:
    _HAS_PROVIDERS = False
    ProviderConfigError = RuntimeError  # type: ignore
    normalize_response_format = None  # type: ignore
    resolve_capabilities = None  # type: ignore
    resolve_provider = None  # type: ignore


DEFAULT_ENDPOINT = "ipc:llm_service"
DEFAULT_APP_NAME = "LLM_Service"
DEFAULT_NOTIFY_API = "llm_stream"

DEFAULT_BACKEND_URL = "http://127.0.0.1:1234/v1"
DEFAULT_BACKEND_MODEL = ""
DEFAULT_BACKEND_KEY = "lm-studio"
DEFAULT_BACKEND_KEY_FILE = ""
DEFAULT_BACKEND_AUTH_HEADER = "Authorization"
DEFAULT_BACKEND_AUTH_SCHEME = "Bearer"
DEFAULT_BACKEND_EXTRA_HEADERS = ""
DEFAULT_BACKEND_TIMEOUT = 300

DEFAULT_MAX_HISTORY = 512
DEFAULT_MAX_SESSIONS = 1024
DEFAULT_SESSION_TIMEOUT = 1800

DEFAULT_LOG_LEVEL = "INFO"
DEFAULT_VISION = False

SERVER_KIND = SERVER_KIND_PROXY
UID_BYTES = 32

SESSION_CLOSE_REASON_CONSOLE = "console"
SESSION_CLOSE_REASON_CLIENT = "client"
SESSION_CLOSE_REASON_SHUTDOWN = "shutdown"

logger = logging.getLogger("llm_proxy")


class ProxyConfig:

    def __init__(self) -> None:
        self.endpoint: str = DEFAULT_ENDPOINT
        self.app_name: str = DEFAULT_APP_NAME
        self.notify_api: str = DEFAULT_NOTIFY_API

        self.provider: str = "local"
        self.backend_url: str = DEFAULT_BACKEND_URL
        self.backend_model: str = DEFAULT_BACKEND_MODEL
        self.backend_key: str = DEFAULT_BACKEND_KEY
        self.backend_key_file: str = DEFAULT_BACKEND_KEY_FILE
        self.backend_auth_header: str = DEFAULT_BACKEND_AUTH_HEADER
        self.backend_auth_scheme: str = DEFAULT_BACKEND_AUTH_SCHEME
        self.backend_extra_headers: Dict[str, str] = {}
        self.backend_timeout: int = DEFAULT_BACKEND_TIMEOUT

        self.max_history: int = DEFAULT_MAX_HISTORY
        self.max_sessions: int = DEFAULT_MAX_SESSIONS
        self.session_timeout: int = DEFAULT_SESSION_TIMEOUT

        self.vision: bool = DEFAULT_VISION

        self.log_level: str = DEFAULT_LOG_LEVEL


CONFIG = ProxyConfig()


class LLMProxyService:

    def __init__(self) -> None:
        self._sessions: Dict[str, SessionState] = {}
        self._sessions_lock = threading.Lock()
        self._shutdown = threading.Event()
        self._backend = OpenAIStreamClient(
            base_url=CONFIG.backend_url,
            api_key=CONFIG.backend_key,
            timeout=CONFIG.backend_timeout,
            auth_header=CONFIG.backend_auth_header,
            auth_scheme=CONFIG.backend_auth_scheme,
            extra_headers=CONFIG.backend_extra_headers,
        )
        self._resolved_model: str = CONFIG.backend_model or ""
        self._model_lock = threading.Lock()

        self.server = Server(
            CONFIG.app_name,
            "LingoFuse LLM Proxy - forwards to an OpenAI-compatible backend",
        )
        self._register_apis()

    def _capabilities(self) -> Dict[str, int]:
        return build_capabilities(
            set_system_message=0,
            attachments=1,
            vision=1 if CONFIG.vision else 0,
        )

    def resolve_model(self) -> str:
        with self._model_lock:
            if self._resolved_model:
                return self._resolved_model

        ids = self._backend.list_models()

        with self._model_lock:
            if self._resolved_model:
                return self._resolved_model
            if ids:
                self._resolved_model = ids[0]
                logger.info("Auto-selected backend model: %s",
                            self._resolved_model)
                return self._resolved_model
            logger.warning(
                "Could not auto-discover backend model; "
                "set LLM_PROXY_BACKEND_MODEL or --backend-model. "
                "Will retry on the next request."
            )
            return "unknown"

    def refresh_model(self) -> str:
        with self._model_lock:
            self._resolved_model = ""
        return self.resolve_model()

    def current_model(self) -> str:
        with self._model_lock:
            return self._resolved_model

    def _register_apis(self) -> None:
        @self.server.expose("generate", with_input=True)
        def generate(data: Dict[str, Any], *, _inp) -> Dict[str, Any]:
            return self._handle_generate(data, _inp)

        @self.server.expose("create_session", with_input=True)
        def create_session(data: Dict[str, Any], *, _inp) -> Dict[str, Any]:
            return self._handle_create_session(data, _inp)

        @self.server.expose("close_session", with_input=True)
        def close_session(data: Dict[str, Any], *, _inp) -> Dict[str, Any]:
            return self._handle_close_session(data, _inp)

        @self.server.expose("cancel_session", with_input=True)
        def cancel_session(data: Dict[str, Any], *, _inp) -> Dict[str, Any]:
            return self._handle_cancel_session(data, _inp)

        @self.server.expose("list_sessions", with_input=True)
        def list_sessions(data: Dict[str, Any], *, _inp) -> Dict[str, Any]:
            return self._handle_list_sessions(data, _inp)

        @self.server.expose("set_system_message")
        def set_system_message(data: Dict[str, Any]) -> Dict[str, Any]:
            return self._handle_set_system_message(data)

        @self.server.expose("get_api_capabilities")
        def get_api_capabilities(data: Dict[str, Any]) -> Dict[str, Any]:
            return self._handle_get_api_capabilities(data)

        @self.server.expose("health")
        def health(data: Dict[str, Any]) -> Dict[str, Any]:
            return self._handle_health(data)

        logger.info(
            "Registered APIs: generate, create_session, close_session, "
            "cancel_session, list_sessions, set_system_message "
            "(unsupported), get_api_capabilities, health"
        )

    @staticmethod
    def _read_caller_uid(inp) -> Optional[bytes]:
        try:
            uid = inp.get_p2p_uid()
        except Exception as e:
            logger.error("Failed to read caller UID from Input: %s", e)
            return None
        if not isinstance(uid, (bytes, bytearray)) or len(uid) != UID_BYTES:
            logger.error(
                "Input handle returned a malformed UID: type=%s len=%s",
                type(uid).__name__,
                len(uid) if hasattr(uid, "__len__") else "?",
            )
            return None
        uid_bytes = bytes(uid)
        if all(b == 0 for b in uid_bytes):
            logger.error("Input handle returned an all-zero UID")
            return None
        return uid_bytes

    def _count_sessions(self) -> int:
        with self._sessions_lock:
            return len(self._sessions)

    def _lookup(self, session_id: str) -> Optional[SessionState]:
        with self._sessions_lock:
            return self._sessions.get(session_id)

    def _create(self, client_uid: bytes,
                system_message: str = "") -> SessionState:
        sid = str(uuid.uuid4())
        sess = SessionState(
            session_id=sid,
            client_uid=client_uid,
            system_message=system_message,
            max_history=CONFIG.max_history,
        )
        with self._sessions_lock:
            self._sessions[sid] = sess
        return sess

    def _drop(self, session_id: str) -> Optional[SessionState]:
        with self._sessions_lock:
            return self._sessions.pop(session_id, None)

    def _handle_generate(self, data: Any, inp) -> Dict[str, Any]:
        if not isinstance(data, dict):
            return {"code": -1, "error": "generate expects a JSON object"}

        content = data.get("content", "") or ""
        prompt = data.get("prompt", "") or ""
        session_id = data.get("session_id")
        options_raw = data.get("options", {}) or {}
        attachments_raw = data.get("attachments")

        if not content and not prompt and not attachments_raw:
            return {"code": -1,
                    "error": "Missing content, prompt, or attachments"}
        if not isinstance(options_raw, dict):
            return {"code": -1, "error": "options must be a JSON object"}
        if session_id is not None and not isinstance(session_id, str):
            return {"code": -1, "error": "session_id must be a string"}

        caller_uid = self._read_caller_uid(inp)
        if caller_uid is None:
            return {"code": -1,
                    "error": "Cannot determine caller UID from Input "
                             "handle; the request was not routed "
                             "through the LingoFuse network"}

        try:
            attachments = validate_attachments(attachments_raw)
        except AttachmentError as e:
            return {"code": -1, "error": str(e)}

        has_image = any(a.kind == "image" for a in attachments)
        if has_image and not CONFIG.vision:
            return {
                "code": -1,
                "error": (
                    "Image attachments are not supported by this "
                    "server: --vision is disabled. Restart the proxy "
                    "with --vision and a vision-capable backend, or "
                    "remove the image attachments."
                ),
            }

        options = sanitize_options(
            options_raw,
            passthrough={
                "response_format": lambda v: isinstance(v, dict),
            },
            debug_log=(
                logger.debug
                if logger.isEnabledFor(logging.DEBUG)
                else None
            ),
        )

        sess: Optional[SessionState] = None
        cancel_event: Optional[threading.Event] = None
        mode: str

        if session_id:
            sess = self._lookup(session_id)
            if sess is None:
                return {"code": -1,
                        "error": f"Session not found: {session_id}"}
            if sess.client_uid != caller_uid:
                return {"code": -1,
                        "error": "Caller UID does not match the "
                                 "session owner"}
            with sess.lock:
                if sess.running:
                    return {"code": -1,
                            "error": f"Session already running: "
                                     f"{session_id}"}
                sess.client_uid = caller_uid
                cancel_event = threading.Event()
                sess.cancel_event = cancel_event
                sess.running = True
            mode = "continue"
        else:
            if self._count_sessions() >= CONFIG.max_sessions:
                return {"code": -1,
                        "error": f"Session limit reached "
                                 f"({CONFIG.max_sessions})"}
            sess = self._create(caller_uid)
            with sess.lock:
                cancel_event = threading.Event()
                sess.cancel_event = cancel_event
                sess.running = True
            mode = "new"

        task_id = str(uuid.uuid4())
        sess.touch()

        try:
            t = threading.Thread(
                target=self._run_generation,
                args=(sess, task_id, content, prompt,
                      options, attachments, cancel_event),
                name=f"llm-proxy-{task_id[:8]}",
                daemon=True,
            )
            t.start()
        except Exception as e:
            logger.error("Failed to start worker thread: %s", e)
            sess.end_run()
            return {"code": -1, "error": f"Failed to start task: {e}"}

        logger.info(
            "generate queued: mode=%s session=%s task=%s uid=%s "
            "attachments=%d response_format=%s",
            mode, sess.session_id, task_id,
            caller_uid.hex()[:8], len(attachments),
            "yes" if "response_format" in options else "no",
        )
        return {
            "code": 0,
            "session_id": sess.session_id,
            "task_id": task_id,
            "mode": mode,
        }

    def _handle_create_session(self, data: Any, inp) -> Dict[str, Any]:
        if not isinstance(data, dict):
            return {"code": -1,
                    "error": "create_session expects a JSON object"}

        caller_uid = self._read_caller_uid(inp)
        if caller_uid is None:
            return {"code": -1,
                    "error": "Cannot determine caller UID from Input "
                             "handle; the request was not routed "
                             "through the LingoFuse network"}

        system_message = data.get("system_message") or ""
        if not isinstance(system_message, str):
            return {"code": -1,
                    "error": "system_message must be a string"}
        if self._count_sessions() >= CONFIG.max_sessions:
            return {"code": -1,
                    "error": f"Session limit reached "
                             f"({CONFIG.max_sessions})"}
        sess = self._create(caller_uid, system_message)
        logger.info("Session created: %s (uid=%s, system_message=%d chars)",
                    sess.session_id, caller_uid.hex()[:8],
                    len(system_message))
        return {
            "code": 0,
            "session_id": sess.session_id,
            "client_uid_hex": caller_uid.hex(),
        }

    def _handle_close_session(self, data: Any, inp) -> Dict[str, Any]:
        if not isinstance(data, dict):
            return {"code": -1,
                    "error": "close_session expects a JSON object"}
        session_id = data.get("session_id")
        if not session_id or not isinstance(session_id, str):
            return {"code": -1, "error": "Missing session_id"}

        caller_uid = self._read_caller_uid(inp)
        if caller_uid is None:
            return {"code": -1,
                    "error": "Cannot determine caller UID from Input "
                             "handle"}

        sess = self._lookup(session_id)
        if sess is None:
            return {"code": -1,
                    "error": f"Session not found: {session_id}"}
        if sess.client_uid != caller_uid:
            return {"code": -1,
                    "error": "Caller UID does not match the session "
                             "owner"}

        self._drop(session_id)
        sess.request_cancel()
        self._emit(sess, {
            "type": "closed",
            "session_id": sess.session_id,
            "reason": SESSION_CLOSE_REASON_CLIENT,
        })
        logger.info("Session closed: %s", session_id)
        return {"code": 0, "status": "closed"}

    def _handle_cancel_session(self, data: Any, inp) -> Dict[str, Any]:
        if not isinstance(data, dict):
            return {"code": -1,
                    "error": "cancel_session expects a JSON object"}
        session_id = data.get("session_id")
        if not session_id or not isinstance(session_id, str):
            return {"code": -1, "error": "Missing session_id"}

        caller_uid = self._read_caller_uid(inp)
        if caller_uid is None:
            return {"code": -1,
                    "error": "Cannot determine caller UID from Input "
                             "handle"}

        sess = self._lookup(session_id)
        if sess is None:
            return {"code": -1,
                    "error": f"Session not found: {session_id}"}
        if sess.client_uid != caller_uid:
            return {"code": -1,
                    "error": "Caller UID does not match the session "
                             "owner"}

        ok = sess.request_cancel()
        logger.info("Cancel requested for session %s (running=%s)",
                    session_id, ok)
        return {"code": 0,
                "status": "cancel_requested" if ok else "no_active_task"}

    def _handle_list_sessions(self, data: Any, inp) -> Dict[str, Any]:
        caller_uid = self._read_caller_uid(inp)
        if caller_uid is None:
            return {"code": -1,
                    "error": "Cannot determine caller UID from Input "
                             "handle"}

        with self._sessions_lock:
            sessions = list(self._sessions.values())
        summaries = [
            s.to_summary() for s in sessions
            if s.client_uid == caller_uid
        ]
        return {"code": 0, "sessions": summaries,
                "count": len(summaries)}

    def _handle_set_system_message(self, data: Any) -> Dict[str, Any]:
        logger.info("set_system_message rejected: not supported by "
                    "llm_proxy (stateless forwarder)")
        return {
            "code": -1,
            "status": "unsupported",
            "error": (
                "set_system_message is not supported by llm_proxy.\n"
                "The system message is fixed at session creation.\n"
                "To change it, close the current session and create\n"
                "a new one with the desired system_message.\n"
            ),
        }

    def _handle_get_api_capabilities(self, data: Any) -> Dict[str, Any]:
        return build_response(SERVER_KIND, self._capabilities())

    def _handle_health(self, data: Any) -> Dict[str, Any]:
        with self._sessions_lock:
            sessions = list(self._sessions.values())
        idle = sum(1 for s in sessions if not s.running)
        running = sum(1 for s in sessions if s.running)

        auth_configured = bool(
            CONFIG.backend_auth_header and CONFIG.backend_key
        )

        with self._model_lock:
            resolved = self._resolved_model

        return {
            "code": 0,
            "status": "ok",
            "server_kind": SERVER_KIND,
            "provider": CONFIG.provider,
            "backend_url": CONFIG.backend_url,
            "backend_model": resolved or CONFIG.backend_model,
            "backend_auth_header": CONFIG.backend_auth_header,
            "backend_auth_scheme": CONFIG.backend_auth_scheme,
            "backend_auth_configured": auth_configured,
            "backend_extra_headers": list(
                CONFIG.backend_extra_headers.keys()
            ),
            "notify_api": CONFIG.notify_api,
            "set_system_message_supported": False,
            "attachments_supported": True,
            "vision_supported": bool(CONFIG.vision),
            "sessions_total": len(sessions),
            "sessions_idle": idle,
            "sessions_running": running,
            "session_limit": CONFIG.max_sessions,
            "session_timeout": CONFIG.session_timeout,
            "max_history": CONFIG.max_history,
            "api_capabilities": self._capabilities(),
        }

    def _run_generation(
        self,
        sess: SessionState,
        task_id: str,
        content: str,
        prompt: str,
        options: Dict[str, Any],
        attachments: List[Attachment],
        cancel_event: threading.Event,
    ) -> None:
        user_text = content + ("\n\n" + prompt if prompt else "")

        try:
            backend_content = build_user_content(
                text=user_text,
                attachments=attachments,
                vision_enabled=CONFIG.vision,
            )
        except AttachmentError as e:
            logger.error("Task %s: build_user_content failed: %s",
                         task_id, e)
            self._emit(sess, {
                "type": "error",
                "session_id": sess.session_id,
                "message": str(e),
            })
            self._emit(sess, {
                "type": "finish",
                "session_id": sess.session_id,
                "reason": "error",
            })
            return

        history_text = self._build_history_text(user_text, attachments)

        history = sess.snapshot()
        messages: List[Dict[str, Any]] = []
        if sess.system_message:
            messages.append({
                "role": "system",
                "content": sess.system_message,
            })
        messages.extend(history)
        messages.append({"role": "user", "content": backend_content})

        model = self.current_model() or CONFIG.backend_model
        if not model:
            model = self.resolve_model()

        run_options = dict(options)
        if (
            "response_format" in options
            and _HAS_PROVIDERS
            and normalize_response_format is not None
            and resolve_capabilities is not None
        ):
            try:
                provider_caps = resolve_capabilities(CONFIG.provider, model)
                normalized_rf, normalized_messages = normalize_response_format(
                    CONFIG.provider,
                    options.get("response_format"),
                    messages,
                    supports_json_schema=provider_caps.json_schema,
                )
            except ProviderConfigError as rf_error:
                logger.error("Task %s: invalid response_format: %s",
                             task_id, rf_error)
                self._emit(sess, {
                    "type": "error",
                    "session_id": sess.session_id,
                    "message": f"response_format invalid: {rf_error}",
                })
                self._emit(sess, {
                    "type": "finish",
                    "session_id": sess.session_id,
                    "reason": "error",
                })
                sess.end_run()
                return
            messages = normalized_messages
            if normalized_rf is None:
                run_options.pop("response_format", None)
            else:
                run_options["response_format"] = normalized_rf

        answer_pieces: List[str] = []
        think_pieces: List[str] = []
        error_message: Optional[str] = None

        try:
            try:
                for delta in self._backend.stream_chat(
                    model, messages, run_options,
                    cancel_event=cancel_event,
                ):
                    if cancel_event.is_set():
                        break
                    if "reasoning_content" in delta:
                        text = delta["reasoning_content"]
                        think_pieces.append(text)
                        self._emit(sess, {
                            "type": "think",
                            "session_id": sess.session_id,
                            "text": text,
                        })
                    if "content" in delta:
                        text = delta["content"]
                        answer_pieces.append(text)
                        self._emit(sess, {
                            "type": "chunk",
                            "session_id": sess.session_id,
                            "text": text,
                        })
            except Exception as e:
                error_message = str(e)
                logger.error("Task %s backend error: %s",
                             task_id, error_message)
                self._emit(sess, {
                    "type": "error",
                    "session_id": sess.session_id,
                    "message": error_message,
                })

            if error_message is None:
                sess.add_user(history_text)
                sess.add_assistant("".join(answer_pieces))

            if cancel_event.is_set():
                self._emit(sess, {
                    "type": "finish",
                    "session_id": sess.session_id,
                    "reason": "cancelled",
                })
            elif error_message is not None:
                self._emit(sess, {
                    "type": "finish",
                    "session_id": sess.session_id,
                    "reason": "error",
                })
            else:
                self._emit(sess, {
                    "type": "finish",
                    "session_id": sess.session_id,
                    "reason": "stop",
                })

            logger.info(
                "Task %s finished: session=%s chars=%d think_chars=%d "
                "attachments=%d response_format=%s cancelled=%s error=%s",
                task_id, sess.session_id,
                len("".join(answer_pieces)),
                len("".join(think_pieces)),
                len(attachments),
                "yes" if "response_format" in options else "no",
                cancel_event.is_set(),
                error_message is not None,
            )
        finally:
            try:
                sess.end_run()
            except Exception as e:
                logger.error(
                    "Task %s: failed to end_run session: %s",
                    task_id, e,
                )

    @staticmethod
    def _build_history_text(
        user_text: str,
        attachments: List[Attachment],
    ) -> str:
        if not attachments:
            return user_text
        parts: List[str] = []
        if user_text:
            parts.append(user_text)
        for att in attachments:
            if att.kind == "text":
                parts.append(
                    f'<attachment name="{att.name}">\n'
                    f'{att.text}\n'
                    f'</attachment>'
                )
            elif att.kind == "image":
                parts.append(placeholder_for(att))
        return "\n\n".join(parts)

    def _emit(self, sess: SessionState,
              payload: Dict[str, Any]) -> None:
        hnd = None
        try:
            hnd = DataHandle(CONFIG.notify_api)
            write_json(hnd.raw, payload)
            LF_UID_Sequenced_Notify(
                to_tp2p_uid(sess.client_uid), hnd.raw
            )
        except Exception as e:
            logger.warning("Notify to uid=%s failed: %s",
                           sess.client_uid.hex()[:8], e)
        finally:
            if hnd is not None:
                try:
                    hnd.free()
                except Exception:
                    pass

    def _watchdog_loop(self) -> None:
        while not self._shutdown.wait(timeout=5.0):
            now = time.time()
            expired: List[str] = []
            try:
                with self._sessions_lock:
                    for sid, sess in self._sessions.items():
                        if sess.running:
                            continue
                        if now - sess.last_active > CONFIG.session_timeout:
                            expired.append(sid)
                    for sid in expired:
                        self._sessions.pop(sid, None)
            except Exception as e:
                logger.error("Watchdog iteration failed: %s", e)
                continue
            for sid in expired:
                logger.info("Session %s expired by idle timeout", sid)

    def start(self) -> None:
        logger.info("Backend URL: %s", CONFIG.backend_url)
        if CONFIG.backend_auth_header and CONFIG.backend_key:
            logger.info(
                "Backend auth: header=%s scheme=%s token_chars=%d",
                CONFIG.backend_auth_header,
                CONFIG.backend_auth_scheme or "(none)",
                len(CONFIG.backend_key),
            )
        else:
            logger.info("Backend auth: disabled (no token)")
        if CONFIG.backend_extra_headers:
            logger.info("Backend extra headers: %s",
                        list(CONFIG.backend_extra_headers.keys()))
        self.resolve_model()

        threading.Thread(
            target=self._watchdog_loop,
            name="llm-proxy-watchdog",
            daemon=True,
        ).start()

        self.server.start(CONFIG.endpoint)
        logger.info("LLM Proxy service '%s' running on %s",
                    CONFIG.app_name, CONFIG.endpoint)

    def stop(self) -> None:
        self._shutdown.set()
        with self._sessions_lock:
            sessions = list(self._sessions.values())
        for sess in sessions:
            sess.request_cancel()
        try:
            self.server.stop(full_cleanup=True)
        except Exception as e:
            logger.warning("Server stop error: %s", e)

    def close_session_console(
        self, session_id: str
    ) -> str:
        sess = self._lookup(session_id)
        if sess is None:
            return f"session not found: {session_id}"
        self._drop(session_id)
        sess.request_cancel()
        self._emit(sess, {
            "type": "closed",
            "session_id": sess.session_id,
            "reason": SESSION_CLOSE_REASON_CONSOLE,
        })
        logger.info("Session %s closed via console", session_id)
        return f"session closed: {session_id}"

    def cancel_session_console(self, session_id: str) -> str:
        sess = self._lookup(session_id)
        if sess is None:
            return f"session not found: {session_id}"
        ok = sess.request_cancel()
        if not ok:
            return f"no active task for session: {session_id}"
        logger.info("Session %s cancel requested via console",
                    session_id)
        return f"cancel requested: {session_id}"


def print_service_banner() -> None:
    if CONFIG.backend_auth_header and CONFIG.backend_key:
        auth_display = (
            f"{CONFIG.backend_auth_header}: "
            f"{CONFIG.backend_auth_scheme + ' ' if CONFIG.backend_auth_scheme else ''}"
            f"{redact(CONFIG.backend_key)}"
        )
    else:
        auth_display = "(disabled)"

    extra_display = (
        ", ".join(CONFIG.backend_extra_headers.keys())
        if CONFIG.backend_extra_headers else "(none)"
    )

    caps = build_capabilities(
        set_system_message=0,
        attachments=1,
        vision=1 if CONFIG.vision else 0,
    )
    supported, unsupported = split_supported(caps)

    print_banner(
        "LINGOFUSE LLM PROXY",
        [
            [
                ("Service kind", SERVER_KIND),
                ("Service endpoint", CONFIG.endpoint),
                ("Service app name", CONFIG.app_name),
                ("Notify API name", CONFIG.notify_api),
                ("Routing model", "UID-addressed (v4.0)"),
                ("Backend URL", CONFIG.backend_url),
                ("Backend model",
                 CONFIG.backend_model or "(auto-discover)"),
                ("Backend auth", auth_display),
                ("Backend extra headers", extra_display),
                ("Backend timeout (s)", CONFIG.backend_timeout),
                ("Backend transport", "http.client"),
                ("Max history per session", CONFIG.max_history),
                ("Max sessions", CONFIG.max_sessions),
                ("Session idle timeout(s)", CONFIG.session_timeout),
                ("set_system_message",
                 "unsupported (llm_service-only)"),
                ("Attachments",
                 "enabled (text always, image when --vision)"),
                ("Vision",
                 "enabled" if CONFIG.vision else "disabled"),
                ("Structured Output",
                 "enabled (options.response_format forwarded)"),
                ("Log level", CONFIG.log_level),
            ],
            [
                ("Supported APIs", join_list(supported)),
                ("Unsupported APIs", join_list(unsupported)),
            ],
        ],
    )


_SHUTDOWN = threading.Event()
_console_stop_event = threading.Event()
_console_thread: Optional[threading.Thread] = None
_config_lock = threading.RLock()

_MUTABLE_FIELDS = {
    'session_timeout': 'int > 0 (seconds)',
    'max_sessions':    'int > 0',
    'max_history':     'int >= 2',
    'vision':          'bool',
}


def _parse_bool(value: str) -> bool:
    v = value.strip().lower()
    if v in ('1', 'true', 'yes', 'on'):
        return True
    if v in ('0', 'false', 'no', 'off'):
        return False
    raise ValueError(
        f"expected one of true/false, 1/0, yes/no, on/off; got {value!r}"
    )


def _console_cmd_help(_service) -> str:
    return "\n".join([
        "Available commands:",
        "  help / ? / h                 show this help",
        "  status / show / info         show configuration and runtime stats",
        "  sessions / list              list all active sessions",
        "  close <sid>                  close a session (cancels in-flight run)",
        "  cancel <sid>                 cancel the in-flight generation",
        "  model                        show the current backend model",
        "  model refresh                force a backend model re-discovery",
        "  health                       print the health JSON",
        "  set <key> <value>            change a mutable field",
        "  debug on|off|toggle          toggle verbose logger output",
        "  debug:<text>                 dispatch a C4 console command",
        "  quit / exit / q              stop the service and exit",
        "",
        "Mutable fields (set <key> <value>):",
        "  session_timeout  int > 0     idle timeout, seconds",
        "  max_sessions     int > 0     maximum concurrent sessions",
        "  max_history      int >= 2    max messages per session (next trim)",
        "  vision           bool        enable/disable image attachments",
        "",
        "All other startup fields are frozen; 'status' reports the full list.",
    ])


def _console_cmd_status(service) -> str:
    with service._sessions_lock:
        total = len(service._sessions)
        idle = sum(1 for s in service._sessions.values()
                   if not s.running)
        running = total - idle
    watchdog_alive = (
        any(t.name == "llm-proxy-watchdog" and t.is_alive()
            for t in threading.enumerate())
    )
    model = service.current_model() or CONFIG.backend_model or "(not resolved)"
    return "\n".join([
        "=== LLM Proxy configuration ===",
        f"  endpoint           : {CONFIG.endpoint}",
        f"  app name           : {CONFIG.app_name}",
        f"  notify API         : {CONFIG.notify_api}",
        f"  server kind        : {SERVER_KIND}",
        f"  backend URL        : {CONFIG.backend_url}",
        f"  backend model      : {model}",
        f"  backend timeout    : {CONFIG.backend_timeout} s",
        f"  backend auth header: {CONFIG.backend_auth_header}",
        f"  backend auth scheme: {CONFIG.backend_auth_scheme or '(none)'}",
        f"  backend extra hdrs : {len(CONFIG.backend_extra_headers)}",
        f"  vision             : {CONFIG.vision}",
        f"  session timeout    : {CONFIG.session_timeout} s",
        f"  max sessions       : {CONFIG.max_sessions}",
        f"  max history        : {CONFIG.max_history}",
        f"  log level          : {CONFIG.log_level}",
        f"  timeout_ms         : {CONFIG.timeout_ms} "
        f"(declared but unused in llm_proxy)",
        "",
        "=== Runtime stats ===",
        f"  sessions total     : {total}",
        f"  sessions idle      : {idle}",
        f"  sessions running   : {running}",
        f"  watchdog alive     : {watchdog_alive}",
        "",
        f"Mutable at runtime  : {', '.join(sorted(_MUTABLE_FIELDS))}",
        "Frozen after startup: endpoint, app_name, notify_api,",
        "                      backend_url, backend_model, backend_key,",
        "                      backend_auth_header, backend_auth_scheme,",
        "                      backend_extra_headers, backend_timeout,",
        "                      log_level",
    ])


def _console_cmd_sessions(service) -> str:
    with service._sessions_lock:
        sessions = list(service._sessions.values())
    if not sessions:
        return "no sessions"
    now = time.time()
    lines = [
        f"{'session_id':36s}  {'uid[:8]':8s}  {'status':8s}  "
        f"{'msgs':>5s}  {'idle_s':>8s}"
    ]
    for s in sessions:
        status = "running" if s.running else "idle"
        idle_s = now - s.last_active
        lines.append(
            f"{s.session_id:36s}  {s.client_uid.hex()[:8]:8s}  "
            f"{status:8s}  {len(s.messages):5d}  {idle_s:8.1f}"
        )
    return "\n".join(lines)


def _console_cmd_model(service, arg: str) -> str:
    if arg.strip().lower() in ('refresh', 'reload', 're-discover'):
        try:
            new_model = service.refresh_model()
        except Exception as e:
            logger.exception("model refresh failed")
            return f"model refresh failed: {e}"
        return f"backend model re-discovered: {new_model}"
    model = service.current_model() or CONFIG.backend_model or "(not resolved)"
    return (f"backend model: {model}\n"
            f"hint: 'model refresh' forces re-discovery")


def _console_cmd_health(service) -> str:
    try:
        result = service._handle_health(None)
    except Exception as e:
        logger.exception("health() failed")
        return f"health check failed: {e}"
    return json.dumps(result, ensure_ascii=False, indent=2, default=str)


def _console_cmd_set(_service, tokens) -> str:
    if len(tokens) < 3:
        return "usage: set <key> <value>"
    key = tokens[1]
    value = ' '.join(tokens[2:])
    if key not in _MUTABLE_FIELDS:
        return (f"'{key}' cannot be changed at runtime "
                f"(frozen after startup); try 'status' for the full list")
    try:
        if key == 'session_timeout':
            n = int(value)
            if n <= 0:
                raise ValueError("must be a positive integer")
            with _config_lock:
                CONFIG.session_timeout = n
        elif key == 'max_sessions':
            n = int(value)
            if n <= 0:
                raise ValueError("must be a positive integer")
            with _config_lock:
                CONFIG.max_sessions = n
        elif key == 'max_history':
            n = int(value)
            if n < 2:
                raise ValueError("must be >= 2")
            with _config_lock:
                CONFIG.max_history = n
        elif key == 'vision':
            b = _parse_bool(value)
            with _config_lock:
                CONFIG.vision = b
        else:
            return f"internal error: no handler for '{key}'"
    except (ValueError, TypeError) as e:
        return f"invalid value for {key!r}: {e}"
    return f"{key} = {getattr(CONFIG, key)!r}"


def _console_cmd_debug_toggle(service, arg: str) -> str:
    v = arg.strip().lower()
    if v in ('on', 'true', '1', 'yes'):
        target = logging.DEBUG
    elif v in ('off', 'false', '0', 'no'):
        target = logging.INFO
    elif v in ('toggle', ''):
        target = (logging.INFO if logger.level == logging.DEBUG
                  else logging.DEBUG)
    else:
        return f"usage: debug on|off|toggle   (current: "\
               f"{logging.getLevelName(logger.level)})"
    with _config_lock:
        logger.setLevel(target)
        CONFIG.log_level = logging.getLevelName(target)
    return f"logger level = {logging.getLevelName(target)}"


def _console_cmd_debug_c4(payload: str) -> str:
    payload = payload.strip()
    if not payload:
        return ("usage: debug:<c4-console-command>   "
                "(e.g. debug:service, debug:tunnel, "
                "debug:HPC_Thread_Info)")
    try:
        set_opt_debug(payload)
    except Exception as e:
        logger.exception("set_opt_debug(%r) failed", payload)
        return f"set_opt_debug failed: {e}"
    return f"debug command dispatched: {payload!r}"


def _console_cmd_quit(_service) -> None:
    _console_stop_event.set()
    _SHUTDOWN.set()
    print("Shutting down...", flush=True)


def _dispatch_console_command(service, line: str) -> Optional[str]:
    line = line.strip()
    if not line:
        return None
    if line.lower().startswith('debug:'):
        return _console_cmd_debug_c4(line[len('debug:'):])
    try:
        tokens = shlex.split(line)
    except ValueError as e:
        return f"parse error: {e}"
    if not tokens:
        return None
    cmd = tokens[0].lower()
    if cmd in ('help', '?', 'h'):
        return _console_cmd_help(service)
    if cmd in ('status', 'show', 'info'):
        return _console_cmd_status(service)
    if cmd in ('sessions', 'list'):
        return _console_cmd_sessions(service)
    if cmd == 'close':
        sid = tokens[1] if len(tokens) > 1 else ''
        if not sid:
            return "usage: close <session_id>"
        try:
            return service.close_session_console(sid)
        except Exception as e:
            logger.exception("close_session_console failed")
            return f"close failed: {e}"
    if cmd == 'cancel':
        sid = tokens[1] if len(tokens) > 1 else ''
        if not sid:
            return "usage: cancel <session_id>"
        try:
            return service.cancel_session_console(sid)
        except Exception as e:
            logger.exception("cancel_session_console failed")
            return f"cancel failed: {e}"
    if cmd == 'model':
        arg = ' '.join(tokens[1:])
        try:
            return _console_cmd_model(service, arg)
        except Exception as e:
            logger.exception("model command failed")
            return f"model failed: {e}"
    if cmd == 'health':
        return _console_cmd_health(service)
    if cmd == 'set':
        return _console_cmd_set(service, tokens)
    if cmd == 'debug':
        arg = ' '.join(tokens[1:])
        return _console_cmd_debug_toggle(service, arg)
    if cmd in ('quit', 'exit', 'q'):
        _console_cmd_quit(service)
        return None
    return f"unknown command: {tokens[0]!r}; type 'help' for the list"


def _console_loop(service) -> None:
    while not _console_stop_event.is_set():
        try:
            line = sys.stdin.readline()
        except (EOFError, KeyboardInterrupt):
            break
        if line == '':
            logger.info("Console: EOF on stdin, command reader exiting")
            break
        if _console_stop_event.is_set():
            break
        try:
            response = _dispatch_console_command(service, line)
        except Exception as e:
            logger.exception("Console: command dispatch failed")
            response = f"command failed: {e}"
        if response:
            try:
                print(response, flush=True)
            except Exception:
                logger.exception("Console: failed to write response")


def _start_console(service) -> None:
    global _console_thread
    if not sys.stdin.isatty():
        logger.info("Console: stdin is not a TTY, command reader disabled")
        return
    print(
        "Interactive console ready. Type 'help' for commands, "
        "'quit' to exit.",
        flush=True,
    )
    _console_thread = threading.Thread(
        target=_console_loop,
        args=(service,),
        name="LLMProxyConsole",
        daemon=True,
    )
    _console_thread.start()
    logger.info("Console: interactive command reader started")


def _install_signal_handlers() -> None:
    def _handler(signum, frame):
        logger.info("Received signal %s; shutting down", signum)
        _SHUTDOWN.set()
    for sig in ("SIGINT", "SIGTERM"):
        s = getattr(signal, sig, None)
        if s is None:
            continue
        try:
            signal.signal(s, _handler)
        except (ValueError, OSError):
            pass


def parse_args():
    invocation = get_example_invocation()

    epilog = (
        "Examples:\n"
        f"  {invocation}\n"
        f"  {invocation} --backend-url http://127.0.0.1:1234/v1\n"
        f"  {invocation} --backend-model qwen2.5-7b-instruct\n"
        f"  {invocation} --backend-key-file ./api_key.txt\n"
        f"  {invocation} --backend-auth-header api-key "
        f"--backend-auth-scheme \"\"\n"
        f"  {invocation} --backend-extra-headers "
        f"\"{{\\\"HTTP-Referer\\\": \\\"https://example.com\\\"}}\"\n"
        f"  {invocation} --vision --backend-url http://127.0.0.1:1234/v1\n"
        f"  {invocation} --log-level DEBUG\n"
        "\n"
        "Runtime console:\n"
        "  After the service is running, if stdin is a TTY, an "
        "interactive console is started. Type 'help' at the 'proxy>' "
        "prompt to see commands: help, status, sessions, close <sid>, "
        "cancel <sid>, model [refresh], health, set <key> <value>, "
        "debug on|off|toggle, debug:<text>, quit.\n"
        "\n"
        "Relationship with siblings:\n"
        "  llm_service.py      - local inference (llama.cpp)\n"
        "  llm_proxy.py        - pure text proxy (this file)\n"
        "  llm_proxy_tool.py   - proxy with server-side tools (LTB)\n"
        "  mcp_api_tool.py     - MCP tool gateway (Host-side)\n"
        "\n"
        "  All three LLM services share the default endpoint\n"
        "  ipc:llm_service and app name LLM_Service, so only ONE may\n"
        "  run at any time unless you override --endpoint and\n"
        "  --app-name.\n"
        "\n"
        "Routing model (v4.0 - UID-only):\n"
        "  A session is addressed by the client's 32-byte LingoFuse\n"
        "  session UID. The UID is injected by the framework into the\n"
        "  header of every inbound request, so the proxy learns it\n"
        "  from the Input DataHandle of the first create_session or\n"
        "  generate call, and refreshes it on every subsequent call.\n"
        "  All stream events are emitted with LF_UID_Sequenced_Notify.\n"
        "  There is no client_name field.\n"
        "\n"
        "Attachments:\n"
        "  A generate request may carry an `attachments` array whose\n"
        "  entries are of kind `text` or `image`. Text attachments\n"
        "  are always accepted. Image attachments require --vision\n"
        "  and a vision-capable backend (for example LM Studio with a\n"
        "  VLM loaded). When --vision is disabled, a request with an\n"
        "  image attachment is rejected with a clear error.\n"
        "\n"
        "Structured Output:\n"
        "  A generate request may carry options.response_format, an\n"
        "  OpenAI Structured Outputs object such as\n"
        "      {\"type\": \"json_schema\",\n"
        "       \"json_schema\": {\"name\": \"...\", \"strict\": true,\n"
        "                       \"schema\": {...}}}\n"
        "  or the simpler {\"type\": \"json_object\"}. llm_proxy does\n"
        "  not interpret the field; it forwards it verbatim to the\n"
        "  backend and lets the backend enforce the schema.\n"
        "\n"
        "Capability matrix (as returned by get_api_capabilities):\n"
        "  Common keys: generate, create_session, close_session,\n"
        "               cancel_session, list_sessions, health,\n"
        "               llm_stream, attachments, vision\n"
        "  Always 0 on this server: set_system_message\n"
        "\n"
        "Environment variables (read once at startup):\n"
        "  LLM_PROXY_ENDPOINT              - endpoint\n"
        "  LLM_PROXY_APP_NAME              - app name\n"
        "  LLM_PROXY_NOTIFY_API            - notify API name\n"
        "  LLM_PROXY_BACKEND_URL           - backend base URL\n"
        "  LLM_PROXY_BACKEND_MODEL         - backend model id\n"
        "  LLM_PROXY_BACKEND_KEY           - backend API key\n"
        "  LLM_PROXY_BACKEND_KEY_FILE      - file containing the key\n"
        "  LLM_PROXY_BACKEND_AUTH_HEADER   - auth header name\n"
        "  LLM_PROXY_BACKEND_AUTH_SCHEME   - auth scheme prefix\n"
        "  LLM_PROXY_BACKEND_EXTRA_HEADERS - extra headers as JSON\n"
        "  LLM_PROXY_BACKEND_TIMEOUT       - HTTP read timeout (s)\n"
        "  LLM_PROXY_MAX_HISTORY           - max messages per session\n"
        "  LLM_PROXY_MAX_SESSIONS          - max concurrent sessions\n"
        "  LLM_PROXY_SESSION_TIMEOUT       - idle timeout (s)\n"
        "  LLM_PROXY_VISION                - enable image attachments\n"
        "  LLM_PROXY_LOG_LEVEL             - DEBUG/INFO/WARNING/ERROR\n"
    )

    parser = argparse.ArgumentParser(
        prog=get_invocation_name(),
        description=(
            "LingoFuse LLM Proxy.\n"
            "\n"
            "Streaming to the backend uses http.client (not requests)\n"
            "to avoid the socket-level buffering that requests/urllib3\n"
            "apply to SSE responses.\n"
            "\n"
            "Both reasoning_content and content deltas are forwarded\n"
            "to the LingoFuse client as 'think' and 'chunk' events\n"
            "without any proxy-side policy.\n"
            "\n"
            "set_system_message is NOT supported by this proxy. To use\n"
            "a different system message, close the current session\n"
            "and create a new one with the desired system_message.\n"
            "\n"
            "Structured Output is supported as a passthrough field:\n"
            "options.response_format is forwarded verbatim to the\n"
            "backend. See the epilog for the accepted shapes.\n"
        ),
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        "--endpoint",
        default=os.environ.get("LLM_PROXY_ENDPOINT", DEFAULT_ENDPOINT),
        metavar="ADDRESS",
        help="LingoFuse service endpoint. Default: ipc:llm_service",
    )
    parser.add_argument(
        "--app-name",
        default=os.environ.get("LLM_PROXY_APP_NAME", DEFAULT_APP_NAME),
        metavar="NAME",
        help="LingoFuse application name. Default: LLM_Service",
    )
    parser.add_argument(
        "--notify-api",
        default=os.environ.get("LLM_PROXY_NOTIFY_API", DEFAULT_NOTIFY_API),
        metavar="NAME",
        help="Notify API name for streaming chunks. Default: llm_stream",
    )

    parser.add_argument(
        "--provider",
        default=os.environ.get("LLM_PROXY_PROVIDER", ""),
        metavar="NAME",
        help="模型服务 preset：local / deepseek / openai / custom；默认 local。",
    )
    parser.add_argument(
        "--backend-url",
        default=None,
        metavar="URL",
        help="Base URL of the OpenAI-compatible backend. "
             "Default: provider preset (local = http://127.0.0.1:1234/v1)",
    )
    parser.add_argument(
        "--backend-model",
        default=None,
        metavar="ID",
        help="Model id sent to the backend. Empty = auto-discover "
             "(or provider default model).",
    )
    parser.add_argument(
        "--backend-key",
        default=None,
        metavar="KEY",
        help="API key / token. Default: provider preset / environment variable.",
    )
    parser.add_argument(
        "--backend-key-file",
        default=os.environ.get("LLM_PROXY_BACKEND_KEY_FILE",
                               DEFAULT_BACKEND_KEY_FILE),
        metavar="PATH",
        help="File containing the API key; overrides --backend-key.",
    )
    parser.add_argument(
        "--backend-auth-header",
        default=os.environ.get("LLM_PROXY_BACKEND_AUTH_HEADER",
                               DEFAULT_BACKEND_AUTH_HEADER),
        metavar="NAME",
        help="Header carrying the token. Default: Authorization",
    )
    parser.add_argument(
        "--backend-auth-scheme",
        default=os.environ.get("LLM_PROXY_BACKEND_AUTH_SCHEME",
                               DEFAULT_BACKEND_AUTH_SCHEME),
        metavar="PREFIX",
        help="Scheme prefix. Empty string = raw token. Default: Bearer",
    )
    parser.add_argument(
        "--backend-extra-headers",
        default=os.environ.get("LLM_PROXY_BACKEND_EXTRA_HEADERS",
                               DEFAULT_BACKEND_EXTRA_HEADERS),
        metavar="JSON",
        help="Extra HTTP headers as JSON. Default: {}",
    )
    parser.add_argument(
        "--backend-timeout",
        type=int,
        default=int(os.environ.get("LLM_PROXY_BACKEND_TIMEOUT",
                                   DEFAULT_BACKEND_TIMEOUT)),
        metavar="SECONDS",
        help="HTTP read timeout for backend streaming. Default: 300",
    )

    parser.add_argument(
        "--max-history",
        type=int,
        default=int(os.environ.get("LLM_PROXY_MAX_HISTORY",
                                   DEFAULT_MAX_HISTORY)),
        metavar="N",
        help="Max messages retained per session. Default: 512",
    )
    parser.add_argument(
        "--max-sessions",
        type=int,
        default=int(os.environ.get("LLM_PROXY_MAX_SESSIONS",
                                   DEFAULT_MAX_SESSIONS)),
        metavar="N",
        help="Max concurrent sessions. Default: 1024",
    )
    parser.add_argument(
        "--session-timeout",
        type=int,
        default=int(os.environ.get("LLM_PROXY_SESSION_TIMEOUT",
                                   DEFAULT_SESSION_TIMEOUT)),
        metavar="SECONDS",
        help="Idle timeout for sessions. Default: 1800",
    )

    parser.add_argument(
        "--vision",
        dest="vision",
        action="store_true",
        default=os.environ.get("LLM_PROXY_VISION", "0").lower()
        in ("1", "true", "yes"),
        help="Enable image attachment forwarding. The backend must be "
             "a vision-capable model (VLM). Default: disabled.",
    )
    parser.add_argument(
        "--no-vision",
        dest="vision",
        action="store_false",
        help="Disable image attachment forwarding (default).",
    )

    parser.add_argument(
        "--log-level",
        default=os.environ.get("LLM_PROXY_LOG_LEVEL",
                               DEFAULT_LOG_LEVEL).upper(),
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Log verbosity. Default: INFO",
    )

    return parser.parse_args()


def _init_global_config(args) -> None:
    CONFIG.endpoint = args.endpoint
    CONFIG.app_name = args.app_name
    CONFIG.notify_api = args.notify_api

    provider_name = (
        args.provider
        or os.environ.get("LLM_PROXY_PROVIDER", "")
        or "local"
    )
    legacy_url = (
        args.backend_url
        or os.environ.get("LLM_PROXY_BACKEND_URL")
        or None
    )
    legacy_model = (
        args.backend_model
        or os.environ.get("LLM_PROXY_BACKEND_MODEL")
        or None
    )
    legacy_key = (
        args.backend_key
        or os.environ.get("LLM_PROXY_BACKEND_KEY")
        or None
    )
    if _HAS_PROVIDERS and resolve_provider is not None:
        try:
            resolved = resolve_provider(
                provider_name,
                base_url=legacy_url,
                api_key=legacy_key,
                model=legacy_model,
                require_api_key=False,
            )
        except ProviderConfigError as e:
            print(f"[FATAL] {e}", file=sys.stderr)
            sys.exit(1)
        CONFIG.provider = resolved.name
        CONFIG.backend_url = resolved.base_url.rstrip("/")
        CONFIG.backend_model = resolved.model
        CONFIG.backend_key = resolved.api_key
    else:
        CONFIG.backend_url = (legacy_url or DEFAULT_BACKEND_URL).rstrip("/")
        CONFIG.backend_model = legacy_model or DEFAULT_BACKEND_MODEL
        CONFIG.backend_key = legacy_key or DEFAULT_BACKEND_KEY
    CONFIG.backend_key_file = args.backend_key_file
    CONFIG.backend_auth_header = args.backend_auth_header
    CONFIG.backend_auth_scheme = args.backend_auth_scheme
    CONFIG.backend_timeout = args.backend_timeout

    CONFIG.max_history = args.max_history
    CONFIG.max_sessions = args.max_sessions
    CONFIG.session_timeout = args.session_timeout

    CONFIG.vision = bool(args.vision)

    CONFIG.log_level = args.log_level

    try:
        CONFIG.backend_extra_headers = parse_extra_headers(
            args.backend_extra_headers
        )
    except ValueError as e:
        print(f"[FATAL] {e}", file=sys.stderr)
        sys.exit(1)

    if CONFIG.backend_key_file:
        try:
            CONFIG.backend_key = load_key_from_file(CONFIG.backend_key_file)
        except ValueError as e:
            print(f"[FATAL] {e}", file=sys.stderr)
            sys.exit(1)
    if _HAS_PROVIDERS and resolve_provider is not None:
        try:
            resolve_provider(
                CONFIG.provider,
                base_url=CONFIG.backend_url,
                api_key=CONFIG.backend_key,
                model=CONFIG.backend_model,
                require_api_key=True,
            )
        except ProviderConfigError as e:
            print(f"[FATAL] {e}", file=sys.stderr)
            sys.exit(1)


def main() -> int:
    args = parse_args()
    _init_global_config(args)
    setup_logging(CONFIG.log_level)
    print_service_banner()

    service: Optional[LLMProxyService] = None
    try:
        service = LLMProxyService()
        import atexit
        atexit.register(service.stop)
        _install_signal_handlers()
    except Exception as e:
        logger.error("Failed to construct service: %s", e)
        return 1

    try:
        service.start()
        logger.info(
            "Press Ctrl+C to stop, or type 'help' at the console."
        )
        _start_console(service)
        while not _SHUTDOWN.is_set():
            if _SHUTDOWN.wait(timeout=1.0):
                break
    except KeyboardInterrupt:
        logger.info("Interrupted by user")
    except Exception as e:
        logger.error("Service error: %s", e)
        return 1
    finally:
        logger.info("Shutting down")
        try:
            service.stop()
        except Exception as e:
            logger.error("Final stop error: %s", e)
    return 0


if __name__ == "__main__":
    sys.exit(main())