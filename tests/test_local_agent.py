# -*- coding: utf-8 -*-
import base64
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from agent_tools import ToolRegistry, ToolSpec, register_builtin_tools  # noqa: E402
from local_agent import (  # noqa: E402
    AgentConfig,
    AgentSession,
    LocalAgent,
    OpenAICompatibleClient,
    build_user_content,
)

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII="
)


class StubClient:
    def __init__(self):
        self.calls = []

    def list_models(self):
        return ["stub-model"]

    def stream_chat(self, model, messages, **kwargs):
        self.calls.append({"model": model, "messages": messages, "kwargs": kwargs})
        if len(self.calls) == 1:
            yield {
                "type": "tool_calls",
                "calls": [{
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "calculate",
                        "arguments": json.dumps({"expression": "2+3*4"}),
                    },
                }],
            }
        else:
            yield {"type": "content", "text": "计算结果是 14。"}


class AgentCoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp.name)
        (self.workspace / "hello.txt").write_text("你好 pasAgent\nsecond line\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_builtin_tools_and_workspace_guard(self):
        registry = ToolRegistry()
        register_builtin_tools(registry, self.workspace)
        self.assertTrue(registry.call("calculate", {"expression": "(123*45)+7"})["result"] == 5542)
        listing = registry.call("list_directory", {"path": ".", "recursive": True})
        self.assertTrue(listing["ok"])
        names = [e["name"] for e in listing["entries"]]
        self.assertIn("hello.txt", names)
        read = registry.call("read_text_file", {"path": "hello.txt"})
        self.assertIn("pasAgent", read["content"])
        search = registry.call("search_text", {"query": "second"})
        self.assertEqual(search["matches"][0]["line"], 2)
        write = registry.call("write_text_file", {"path": "sub/new.txt", "content": "ok"})
        self.assertTrue(write["ok"])
        self.assertEqual((self.workspace / "sub" / "new.txt").read_text(encoding="utf-8"), "ok")
        escaped = registry.call("read_text_file", {"path": str(Path("..") / "outside.txt")})
        self.assertFalse(escaped["ok"])
        self.assertIn("超出工作区", escaped["error"])
        tz = registry.call("get_current_time", {"timezone": "Asia/Shanghai"})
        self.assertTrue(tz["ok"])
        self.assertIn("+08:00", tz["time"])

    def test_read_only_hides_write_tool(self):
        registry = ToolRegistry()
        register_builtin_tools(registry, self.workspace, allow_write=False)
        self.assertNotIn("write_text_file", registry.names())
        self.assertIn("read_text_file", registry.names())

    def test_build_image_content(self):
        image_path = self.workspace / "tiny.png"
        image_path.write_bytes(TINY_PNG)
        content = build_user_content(self.workspace, "看看这张图", ["tiny.png"])
        self.assertIsInstance(content, list)
        self.assertEqual(content[0]["type"], "text")
        self.assertEqual(content[1]["type"], "image_url")
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/png;base64,"))
        with self.assertRaises(Exception):
            build_user_content(self.workspace, "bad", ["missing.png"])

    def test_agent_multi_step_tool_loop(self):
        client = StubClient()
        config = AgentConfig(
            backend_url="http://127.0.0.1:9/v1",
            model="stub-model",
            workspace=str(self.workspace),
            max_steps=4,
        )
        agent = LocalAgent(config, client=client)
        result = agent.run_turn("请计算 2+3*4")
        self.assertTrue(result.ok)
        self.assertEqual(result.answer, "计算结果是 14。")
        self.assertEqual(result.steps, 2)
        self.assertEqual(result.tool_calls[0]["name"], "calculate")
        self.assertTrue(result.tool_calls[0]["ok"])
        self.assertEqual(len(client.calls), 2)
        self.assertTrue(any(m.get("role") == "tool" for m in agent.session.messages))
        self.assertEqual(client.calls[0]["kwargs"]["tools"][0]["type"], "function")
        self.assertIsNotNone(client.calls[1]["kwargs"]["tools"])

    def test_session_save_omits_images_by_default(self):
        session = AgentSession()
        content = [{"type": "text", "text": "图"}, {
            "type": "image_url",
            "image_url": {"url": "data:image/png;base64,AAAA"},
        }]
        session.add_user(content)
        path = self.workspace / "session.json"
        session.save(path)
        loaded = AgentSession.load(path)
        self.assertIn("image omitted", json.dumps(loaded.messages, ensure_ascii=False))
        session.save(path, persist_images=True)
        loaded2 = AgentSession.load(path)
        self.assertIn("data:image/png;base64,AAAA", json.dumps(loaded2.messages, ensure_ascii=False))

    def test_parallel_read_only_tool_calls(self):
        barrier = threading.Barrier(2)

        class ParallelClient:
            def __init__(self):
                self.calls = 0

            def stream_chat(self, model, messages, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    yield {
                        "type": "tool_calls",
                        "calls": [
                            {
                                "id": "call_a",
                                "type": "function",
                                "function": {"name": "slow_a", "arguments": "{}"},
                            },
                            {
                                "id": "call_b",
                                "type": "function",
                                "function": {"name": "slow_b", "arguments": "{}"},
                            },
                        ],
                    }
                else:
                    yield {"type": "content", "text": "并行工具完成"}

        registry = ToolRegistry()

        def handler(label):
            def run(args):
                barrier.wait(timeout=2)
                return {"ok": True, "result": label}
            return run

        for name in ("slow_a", "slow_b"):
            registry.register(ToolSpec(
                name=name,
                description="parallel test",
                parameters={"type": "object", "properties": {}},
                handler=handler(name),
                source="test",
                risk="read",
            ))
        config = AgentConfig(
            backend_url="http://127.0.0.1:9/v1",
            model="stub-model",
            workspace=str(self.workspace),
            max_steps=4,
            parallel_tool_calls=True,
            max_parallel_tool_calls=2,
        )
        client = ParallelClient()
        agent = LocalAgent(config, client=client, registry=registry)
        started = time.time()
        result = agent.run_turn("同时调用两个工具")
        elapsed = time.time() - started
        self.assertTrue(result.ok, result.error)
        self.assertLess(elapsed, 1.5)
        self.assertEqual(result.answer, "并行工具完成")
        self.assertEqual([item["name"] for item in result.tool_calls], ["slow_a", "slow_b"])
        self.assertTrue(all(item["ok"] and item.get("parallel") for item in result.tool_calls))

    def test_cancel_event_prevents_model_and_tool_calls(self):
        client = StubClient()
        config = AgentConfig(
            backend_url="http://127.0.0.1:9/v1",
            model="stub-model",
            workspace=str(self.workspace),
            max_steps=4,
        )
        agent = LocalAgent(config, client=client)
        cancel_event = threading.Event()
        cancel_event.set()
        result = agent.run_turn("请计算 2+3*4", cancel_event=cancel_event)
        self.assertFalse(result.ok)
        self.assertIn("任务已取消", result.error)
        self.assertEqual(client.calls, [])


class FakeOpenAIHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        if self.path.endswith("/models"):
            body = json.dumps({"data": [{"id": "fake-model"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        chunks = [
            {"choices": [{"delta": {"reasoning_content": "先想一下"}}]},
            {"choices": [{"delta": {"content": "你好"}}]},
            {"choices": [{"delta": {"tool_calls": [{
                "index": 0, "id": "c1",
                "function": {"name": "calculate", "arguments": "{\"expression\":"},
            }]}}]},
            {"choices": [{"delta": {"tool_calls": [{
                "index": 0,
                "function": {"arguments": "\"1+1\"}"},
            }]}}]},
        ]
        for chunk in chunks:
            self.wfile.write(("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode("utf-8"))
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


class OpenAICompatibleClientTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeOpenAIHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}/v1"
        self.client = OpenAICompatibleClient(self.base_url, "test-key", timeout=10)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_list_models_and_stream_chat(self):
        self.assertEqual(self.client.list_models(), ["fake-model"])
        events = list(self.client.stream_chat("fake-model", [{"role": "user", "content": "hi"}]))
        types = [e["type"] for e in events]
        self.assertIn("reasoning", types)
        self.assertIn("content", types)
        tool_events = [e for e in events if e["type"] == "tool_calls"]
        self.assertEqual(len(tool_events), 1)
        call = tool_events[0]["calls"][0]
        self.assertEqual(call["id"], "c1")
        self.assertEqual(call["function"]["name"], "calculate")
        self.assertEqual(call["function"]["arguments"], '{"expression":"1+1"}')


if __name__ == "__main__":
    unittest.main()