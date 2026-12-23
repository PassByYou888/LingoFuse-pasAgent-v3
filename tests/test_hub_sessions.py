# -*- coding: utf-8 -*-
"""Phase 8 tests: persistent multi-turn Hub chat sessions and HTTP API."""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from hub_config import HubConfig  # noqa: E402
from hub_orchestrator import OrchestrationError  # noqa: E402
from hub_runtime import HubRuntime  # noqa: E402
from hub_server import HubServerApp, create_http_server  # noqa: E402
from hub_sessions import ChatSessionError, ChatSessionManager  # noqa: E402


VIEWER_TOKEN = "session-viewer-token"
OPERATOR_TOKEN = "session-operator-token"
ADMIN_TOKEN = "session-admin-token"


class HistoryClient:
    """Echo every user message seen by the model so tests prove history."""

    def __init__(self):
        self.calls = []

    def stream_chat(self, model, messages, **kwargs):
        self.calls.append([dict(m) for m in messages])
        user_texts = []
        for message in messages:
            if message.get("role") != "user":
                continue
            content = message.get("content")
            if isinstance(content, list):
                text = "".join(
                    str(part.get("text") or "")
                    for part in content
                    if isinstance(part, dict) and part.get("type") == "text"
                )
            else:
                text = str(content or "")
            user_texts.append(text)
        yield {"type": "content", "text": "|".join(user_texts)}


class FlakyClient:
    """Fail on the first attempt that reaches call number ``fail_on``."""

    def __init__(self, fail_on=1):
        self.fail_on = fail_on
        self.calls = 0
        self.fail = True

    def stream_chat(self, model, messages, **kwargs):
        self.calls += 1
        if self.fail and self.calls == self.fail_on:
            raise RuntimeError("simulated backend failure")
        yield {"type": "content", "text": f"ok:{self.calls}"}


def write_hub_config(path, workspace, *, deployment=None, subagents=None):
    data = {
        "version": 1,
        "workspace": str(workspace),
        "agent": {"provider": "local", "model": "fake", "max_steps": 4},
        "security": {
            "allow_outside_workspace": False,
            "checkpoints": {"enabled": False, "dir": ".pasagent/checkpoints"},
        },
        "orchestration": {
            "enabled": True,
            "max_parallel_tasks": 2,
            "max_parallel_nodes": 2,
            "tasks_dir": ".pasagent/tasks",
            "audit_file": ".pasagent/orchestration.jsonl",
            "trigger_state_file": ".pasagent/triggers.json",
            "sessions_dir": ".pasagent/sessions",
            "subagents": subagents or {
                "researcher": {
                    "description": "测试研究子智能体",
                    "max_steps": 3,
                    "tools": ["read_text_file"],
                }
            },
            "workflows": {},
            "triggers": [],
        },
        "sources": {"builtin": {"enabled": True}, "mcp_servers": []},
    }
    if deployment is not None:
        data["deployment"] = deployment
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def tokens_config():
    return {
        "host": "127.0.0.1",
        "port": 19200,
        "auth": {
            "enabled": True,
            "tokens": [
                {"token": "env:PASAGENT_SESSION_VIEWER_TOKEN", "user": "viewer",
                 "role": "viewer", "tenant": "default"},
                {"token": "env:PASAGENT_SESSION_OPERATOR_TOKEN", "user": "operator",
                 "role": "operator", "tenant": "default"},
                {"token": "env:PASAGENT_SESSION_ADMIN_TOKEN", "user": "admin",
                 "role": "admin", "tenant": "default"},
            ],
        },
        "tenants": {},
    }


class HttpResult:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = {key.lower(): value for key, value in headers.items()}
        self.body = body

    def json(self):
        return json.loads(self.body)


class ChatSessionStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.manager = ChatSessionManager(self.root / "sessions")

    def tearDown(self):
        self.tmp.cleanup()

    def test_crud_persistence_and_validation(self):
        created = self.manager.create(title="第一会话", agent="researcher")
        session_id = created["id"]
        self.assertRegex(session_id, r"^sess_[0-9a-f]{12}$")
        self.assertEqual(created["title"], "第一会话")
        self.assertEqual(created["agent"], "researcher")
        self.assertEqual(created["messages"], [])
        self.assertTrue((self.root / "sessions" / f"{session_id}.json").exists())

        listed = self.manager.list()
        self.assertEqual([item["id"] for item in listed], [session_id])
        self.assertEqual(listed[0]["turn_count"], 0)

        renamed = self.manager.rename(session_id, "  新 标题  ")
        self.assertEqual(renamed["title"], "新 标题")
        loaded = self.manager.get(session_id)
        self.assertEqual(loaded["title"], "新 标题")

        with self.assertRaises(ChatSessionError):
            self.manager.get("../evil")
        with self.assertRaises(ChatSessionError):
            self.manager.get("sess_000000000000")

        self.assertTrue(self.manager.delete(session_id))
        with self.assertRaises(ChatSessionError):
            self.manager.get(session_id)
        self.assertEqual(self.manager.list(), [])


class MultiTurnSessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.config_path = write_hub_config(self.root / "hub.json", self.workspace)

    def tearDown(self):
        self.tmp.cleanup()

    def test_multi_turn_context_persists_and_resumes(self):
        runtime = HubRuntime(HubConfig.load(self.config_path))
        client = HistoryClient()
        runtime.client = client
        try:
            session = runtime.chat_sessions.create(agent="default")
            first = runtime.orchestrator.submit_chat(
                session["id"], "第一轮问题", wait=True
            )
            self.assertEqual(first["status"], "succeeded", first.get("error"))
            self.assertEqual(first["result"]["answer"], "第一轮问题")
            self.assertEqual(first["result"]["session"]["turn_count"], 1)
            self.assertEqual(first["kind"], "chat")

            second = runtime.orchestrator.submit_chat(
                session["id"], "第二轮问题", wait=True
            )
            self.assertEqual(second["status"], "succeeded", second.get("error"))
            self.assertIn("第一轮问题", second["result"]["answer"])
            self.assertIn("第二轮问题", second["result"]["answer"])
            stored = runtime.chat_sessions.get(session["id"])
            self.assertEqual(stored["turn_count"], 2)
            self.assertEqual(
                [m["role"] for m in stored["messages"]],
                ["user", "assistant", "user", "assistant"],
            )
            self.assertEqual(stored["title"], "第一轮问题")
        finally:
            runtime.close()

        # A fresh manager/runtime reads the same persisted session.
        reloaded = HubRuntime(HubConfig.load(self.config_path))
        try:
            again = reloaded.chat_sessions.get(session["id"])
            self.assertEqual(again["turn_count"], 2)
            self.assertEqual(len(again["messages"]), 4)
        finally:
            reloaded.close()

    def test_failed_turn_keeps_previous_history_and_can_resume(self):
        runtime = HubRuntime(HubConfig.load(self.config_path))
        client = FlakyClient(fail_on=1)
        runtime.client = client
        try:
            session = runtime.chat_sessions.create(agent="default")
            failed = runtime.orchestrator.submit_chat(
                session["id"], "会先失败的一轮", wait=True
            )
            self.assertEqual(failed["status"], "failed")
            stored = runtime.chat_sessions.get(session["id"])
            self.assertEqual(stored["turn_count"], 0)
            self.assertEqual(stored["messages"], [])

            client.fail = False
            resumed = runtime.orchestrator.resume_task(failed["id"], wait=True)
            self.assertEqual(resumed["status"], "succeeded", resumed.get("error"))
            stored = runtime.chat_sessions.get(session["id"])
            self.assertEqual(stored["turn_count"], 1)
            self.assertEqual(
                [m["role"] for m in stored["messages"]],
                ["user", "assistant"],
            )
        finally:
            runtime.close()

    def test_unknown_agent_and_session_errors(self):
        runtime = HubRuntime(HubConfig.load(self.config_path))
        runtime.client = HistoryClient()
        try:
            with self.assertRaises(ChatSessionError):
                runtime.chat_sessions.get("sess_000000000000")
            session = runtime.chat_sessions.create(agent="default")
            with self.assertRaises(OrchestrationError):
                runtime.orchestrator.submit_chat(
                    session["id"], "hi", agent="missing", wait=True
                )
        finally:
            runtime.close()


class SessionApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir(parents=True, exist_ok=True)
        self._old_env = {}
        for key, value in {
            "PASAGENT_SESSION_VIEWER_TOKEN": VIEWER_TOKEN,
            "PASAGENT_SESSION_OPERATOR_TOKEN": OPERATOR_TOKEN,
            "PASAGENT_SESSION_ADMIN_TOKEN": ADMIN_TOKEN,
        }.items():
            self._old_env[key] = os.environ.get(key)
            os.environ[key] = value
        self.config_path = write_hub_config(
            self.root / "hub.json", self.workspace, deployment=tokens_config()
        )
        self.app = HubServerApp(self.config_path, host="127.0.0.1", port=0)
        for runtime in self.app.runtimes.values():
            runtime.client = HistoryClient()
        self.httpd = create_http_server(self.app, host="127.0.0.1", port=0, quiet=True)
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        self.thread.start()
        host, port = self.httpd.server_address[0], self.httpd.server_address[1]
        self.base_url = f"http://{host}:{port}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        self.app.close()
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def _http(self, method, path, body=None, token=None):
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = "Bearer " + token
        request = urllib.request.Request(
            self.base_url + path, data=data, method=method, headers=headers
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return HttpResult(response.status, dict(response.headers), response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return HttpResult(exc.code, dict(exc.headers), exc.read().decode("utf-8"))
            finally:
                exc.close()

    def test_session_api_roles_history_and_chat_bridge(self):
        manifest = self._http("GET", "/api/manifest", token=VIEWER_TOKEN).json()
        self.assertEqual(manifest["hub_version"], "0.11.0")
        self.assertTrue(manifest["chat_sessions"]["enabled"])
        self.assertEqual(manifest["chat_sessions"]["api_prefix"], "/api/sessions")

        # Viewer can list, cannot create or mutate.
        listed = self._http("GET", "/api/sessions", token=VIEWER_TOKEN)
        self.assertEqual(listed.status, 200)
        self.assertEqual(listed.json()["sessions"], [])
        self.assertEqual(
            self._http("POST", "/api/sessions", {"title": "x"}, token=VIEWER_TOKEN).status,
            403,
        )

        created = self._http(
            "POST", "/api/sessions", {"agent": "researcher"}, token=OPERATOR_TOKEN
        )
        self.assertEqual(created.status, 200, created.body)
        session_id = created.json()["session"]["id"]

        first = self._http(
            "POST",
            f"/api/sessions/{session_id}/messages",
            {"message": "第一句"},
            token=OPERATOR_TOKEN,
        )
        self.assertEqual(first.status, 200, first.body)
        self.assertEqual(first.json()["task"]["status"], "succeeded")
        self.assertIn("第一句", first.json()["task"]["result"]["answer"])

        second = self._http(
            "POST",
            f"/api/sessions/{session_id}/messages",
            {"message": "第二句", "agent": "default"},
            token=OPERATOR_TOKEN,
        )
        self.assertEqual(second.status, 200, second.body)
        answer = second.json()["task"]["result"]["answer"]
        self.assertIn("第一句", answer)
        self.assertIn("第二句", answer)

        detail = self._http("GET", f"/api/sessions/{session_id}", token=VIEWER_TOKEN)
        self.assertEqual(detail.status, 200)
        detail_data = detail.json()["session"]
        self.assertEqual(detail_data["turn_count"], 2)
        self.assertEqual(len(detail_data["messages"]), 4)

        # Legacy /api/chat accepts session_id and uses the same session.
        legacy = self._http(
            "POST",
            "/api/chat",
            {"message": "第三句", "session_id": session_id},
            token=OPERATOR_TOKEN,
        )
        self.assertEqual(legacy.status, 200, legacy.body)
        self.assertEqual(legacy.json()["session_id"], session_id)
        self.assertEqual(legacy.json()["task"]["status"], "succeeded")
        detail = self._http("GET", f"/api/sessions/{session_id}", token=VIEWER_TOKEN).json()
        self.assertEqual(detail["session"]["turn_count"], 3)

        renamed = self._http(
            "PATCH",
            f"/api/sessions/{session_id}",
            {"title": "重命名会话"},
            token=OPERATOR_TOKEN,
        )
        self.assertEqual(renamed.status, 200, renamed.body)
        self.assertEqual(renamed.json()["session"]["title"], "重命名会话")

        cleared = self._http(
            "POST", f"/api/sessions/{session_id}/clear", {}, token=OPERATOR_TOKEN
        )
        self.assertEqual(cleared.status, 200, cleared.body)
        self.assertEqual(cleared.json()["session"]["messages"], [])

        deleted = self._http(
            "DELETE", f"/api/sessions/{session_id}", token=OPERATOR_TOKEN
        )
        self.assertEqual(deleted.status, 200, deleted.body)
        missing = self._http("GET", f"/api/sessions/{session_id}", token=VIEWER_TOKEN)
        self.assertEqual(missing.status, 404)
        invalid = self._http("GET", "/api/sessions/not-a-session", token=VIEWER_TOKEN)
        self.assertEqual(invalid.status, 400)

    def test_console_assets_expose_session_controls(self):
        index = self._http("GET", "/", token=VIEWER_TOKEN).body
        self.assertIn('id="chat-session"', index)
        self.assertIn('id="chat-new-btn"', index)
        app_js = self._http("GET", "/static/app.js", token=VIEWER_TOKEN).body
        self.assertIn("/api/sessions/", app_js)
        self.assertIn("refreshSessions", app_js)


if __name__ == "__main__":
    unittest.main()