# -*- coding: utf-8 -*-
"""Phase 9 tests: task event bus, SSE task streaming and Web stream client."""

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
from hub_events import TaskEventBus  # noqa: E402
from hub_runtime import HubRuntime  # noqa: E402
from hub_server import HubServerApp, create_http_server  # noqa: E402


VIEWER_TOKEN = "stream-viewer-token"
OPERATOR_TOKEN = "stream-operator-token"
ADMIN_TOKEN = "stream-admin-token"


class SlowStreamClient:
    """Yield delayed content chunks so subscribers see live streaming events."""

    def __init__(self, chunks=("Hello", " ", "streamed", " world"), delay=0.08):
        self.chunks = list(chunks)
        self.delay = float(delay)
        self.calls = 0

    def stream_chat(self, model, messages, **kwargs):
        self.calls += 1
        for chunk in self.chunks:
            time.sleep(self.delay)
            yield {"type": "content", "text": chunk}


def write_hub_config(path, workspace, *, deployment=None):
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
            "subagents": {
                "researcher": {
                    "description": "测试研究子智能体",
                    "max_steps": 3,
                    "tools": ["read_text_file"],
                }
            },
            "workflows": {
                "brief": {
                    "description": "测试工作流",
                    "nodes": [
                        {
                            "id": "step1",
                            "type": "agent",
                            "prompt": "总结：{{input}}",
                        }
                    ],
                    "output": "{{nodes.step1.answer}}",
                }
            },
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
                {"token": "env:PASAGENT_STREAM_VIEWER_TOKEN", "user": "viewer",
                 "role": "viewer", "tenant": "default"},
                {"token": "env:PASAGENT_STREAM_OPERATOR_TOKEN", "user": "operator",
                 "role": "operator", "tenant": "default"},
                {"token": "env:PASAGENT_STREAM_ADMIN_TOKEN", "user": "admin",
                 "role": "admin", "tenant": "default"},
            ],
        },
        "tenants": {},
    }


def parse_sse(text):
    events = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        if not block.strip():
            continue
        name = "message"
        data_lines = []
        frame_id = None
        for line in block.splitlines():
            if not line or line.startswith(":"):
                continue
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
            elif line.startswith("id:"):
                frame_id = line[3:].strip()
        if not data_lines:
            continue
        events.append((name, json.loads("\n".join(data_lines)), frame_id))
    return events


class TaskEventBusTests(unittest.TestCase):
    def test_publish_replay_close_and_bounds(self):
        bus = TaskEventBus(max_events_per_task=3, max_tasks=2)
        for index in range(5):
            bus.publish("task_a", {"type": "content", "text": f"chunk-{index}"})
        events, closed = bus.snapshot("task_a", after=0)
        self.assertFalse(closed)
        self.assertEqual([event["seq"] for event in events], [3, 4, 5])
        self.assertEqual([event["text"] for event in events], ["chunk-2", "chunk-3", "chunk-4"])
        after, _ = bus.snapshot("task_a", after=4)
        self.assertEqual([event["seq"] for event in after], [5])

        bus.close("task_a")
        self.assertTrue(bus.is_closed("task_a"))
        waiting, closed = bus.wait("task_a", after=99, timeout=0.2)
        self.assertEqual(waiting, [])
        self.assertTrue(closed)

        # A new publish reopens the task stream (used after task resume).
        bus.publish("task_a", {"type": "task_started", "attempt": 2})
        events, closed = bus.snapshot("task_a", after=5)
        self.assertEqual(events[0]["seq"], 6)
        self.assertFalse(closed)

        bus.publish("task_b", {"type": "message"})
        bus.publish("task_c", {"type": "message"})
        self.assertLessEqual(bus.stats()["tasks"], 2)


class StreamingOrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.config_path = write_hub_config(self.root / "hub.json", self.workspace)

    def tearDown(self):
        self.tmp.cleanup()

    def test_chat_task_publishes_stream_events_and_replays_after_finish(self):
        runtime = HubRuntime(HubConfig.load(self.config_path))
        runtime.client = SlowStreamClient(delay=0.03)
        try:
            session = runtime.chat_sessions.create(agent="default")
            submitted = runtime.orchestrator.submit_chat(
                session["id"], "请流式回答", wait=False
            )
            task = runtime.orchestrator.wait_task(submitted["id"], timeout=10)
            self.assertEqual(task["status"], "succeeded", task.get("error"))

            events, closed = runtime.orchestrator.events.snapshot(submitted["id"], after=0)
            self.assertTrue(closed)
            types = [event["type"] for event in events]
            self.assertEqual(types[0], "task_started")
            self.assertIn("stage", types)
            self.assertIn("content", types)
            self.assertIn("turn_end", types)
            self.assertEqual(types[-1], "task_finished")
            seqs = [event["seq"] for event in events]
            self.assertEqual(seqs, sorted(seqs))
            self.assertEqual(len(seqs), len(set(seqs)))
            answer = "".join(
                str(event.get("text") or "")
                for event in events
                if event["type"] == "content"
            )
            self.assertEqual(answer, "Hello streamed world")
            terminal = events[-1]
            self.assertEqual(terminal["status"], "succeeded")
            self.assertEqual(terminal["answer"], "Hello streamed world")
            self.assertEqual(terminal["session_id"], session["id"])
        finally:
            runtime.close()


class SessionStreamHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir(parents=True, exist_ok=True)
        self._old_env = {}
        for key, value in {
            "PASAGENT_STREAM_VIEWER_TOKEN": VIEWER_TOKEN,
            "PASAGENT_STREAM_OPERATOR_TOKEN": OPERATOR_TOKEN,
            "PASAGENT_STREAM_ADMIN_TOKEN": ADMIN_TOKEN,
        }.items():
            self._old_env[key] = os.environ.get(key)
            os.environ[key] = value
        self.config_path = write_hub_config(
            self.root / "hub.json", self.workspace, deployment=tokens_config()
        )
        self.app = HubServerApp(self.config_path, host="127.0.0.1", port=0)
        for runtime in self.app.runtimes.values():
            runtime.client = SlowStreamClient(delay=0.04)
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

    def _json_request(self, method, path, body=None, token=None):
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
                return response.status, dict(response.headers), response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, dict(exc.headers), exc.read().decode("utf-8")
            finally:
                exc.close()

    def _sse_request(self, path, token=None):
        headers = {"Accept": "text/event-stream"}
        if token:
            headers["Authorization"] = "Bearer " + token
        request = urllib.request.Request(self.base_url + path, method="GET", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, dict(response.headers), response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, dict(exc.headers), exc.read().decode("utf-8")
            finally:
                exc.close()

    def test_session_message_sse_stream_auth_and_replay(self):
        status, _, body = self._json_request(
            "POST", "/api/sessions", {"agent": "default"}, token=OPERATOR_TOKEN
        )
        self.assertEqual(status, 200, body)
        session_id = json.loads(body)["session"]["id"]

        status, _, body = self._json_request(
            "POST",
            f"/api/sessions/{session_id}/messages",
            {"message": "流式测试", "wait": False},
            token=OPERATOR_TOKEN,
        )
        self.assertEqual(status, 200, body)
        payload = json.loads(body)
        task_id = payload["task_id"]
        self.assertIn(payload["task"]["status"], ("pending", "running", "succeeded"))

        # Viewer can subscribe, and the stream replays content then closes.
        status, headers, stream_text = self._sse_request(
            f"/api/tasks/{task_id}/events", token=VIEWER_TOKEN
        )
        self.assertEqual(status, 200, stream_text)
        content_type = {k.lower(): v for k, v in headers.items()}.get("content-type", "")
        self.assertTrue(content_type.startswith("text/event-stream"), content_type)
        events = parse_sse(stream_text)
        names = [name for name, _, _ in events]
        self.assertEqual(names[0], "open")
        self.assertIn("task_started", names)
        self.assertIn("content", names)
        self.assertIn("task_finished", names)
        self.assertEqual(names[-1], "stream_end")
        answer = "".join(
            str(payload_item.get("text") or "")
            for name, payload_item, _ in events
            if name == "content"
        )
        self.assertEqual(answer, "Hello streamed world")
        finished = [item for name, item, _ in events if name == "task_finished"][-1]
        self.assertEqual(finished["status"], "succeeded")
        self.assertEqual(finished["answer"], "Hello streamed world")

        # Replay from a sequence cursor skips earlier events.
        all_ids = [
            int(frame_id)
            for name, _, frame_id in events
            if frame_id is not None and name != "stream_end"
        ]
        cursor = all_ids[-2] if len(all_ids) >= 2 else 0
        status, _, replay_text = self._sse_request(
            f"/api/tasks/{task_id}/events?after={cursor}", token=VIEWER_TOKEN
        )
        self.assertEqual(status, 200, replay_text)
        replay = parse_sse(replay_text)
        replay_seqs = [
            int(item["seq"])
            for name, item, _ in replay
            if name not in ("open", "stream_end") and "seq" in item
        ]
        self.assertTrue(replay_seqs)
        self.assertTrue(all(seq > cursor for seq in replay_seqs))

        # Auth and missing-task boundaries.
        status, _, body = self._sse_request(f"/api/tasks/{task_id}/events", token=None)
        self.assertEqual(status, 401, body)
        status, _, body = self._sse_request(
            "/api/tasks/task_missing/events", token=VIEWER_TOKEN
        )
        self.assertEqual(status, 404, body)

    def test_streaming_manifest_and_console_assets(self):
        status, _, body = self._json_request(
            "GET", "/api/manifest", token=VIEWER_TOKEN
        )
        self.assertEqual(status, 200, body)
        manifest = json.loads(body)
        self.assertEqual(manifest["hub_version"], "0.11.0")
        self.assertEqual(manifest["chat_sessions"]["streaming"], "sse")
        self.assertEqual(
            manifest["chat_sessions"]["events_path"], "/api/tasks/{task_id}/events"
        )
        self.assertIn("sse-events", manifest["interfaces"])
        self.assertTrue(manifest["mcp_server"]["resources"])
        self.assertTrue(manifest["mcp_server"]["prompts"])

        html = self._json_request("GET", "/", token=VIEWER_TOKEN)[2]
        self.assertIn('id="chat-wait"', html)
        app_js = self._json_request("GET", "/static/app.js", token=VIEWER_TOKEN)[2]
        self.assertIn("streamTaskEvents", app_js)
        self.assertIn("/events", app_js)
        self.assertIn("getReader", app_js)


if __name__ == "__main__":
    unittest.main()