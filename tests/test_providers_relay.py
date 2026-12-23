# -*- coding: utf-8 -*-
import base64
import json
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from agent_tools import ToolRegistry, ToolSpec  # noqa: E402
from local_agent import AgentConfig, LocalAgent  # noqa: E402
from providers import (  # noqa: E402
    ProviderConfigError,
    normalize_response_format,
    parse_model_route,
    parse_response_format_arg,
    resolve_capabilities,
    resolve_provider,
    validate_structured_content,
)
from relay_server import (  # noqa: E402
    RelayConfig,
    RelayHTTPServer,
    RelayError,
    RelayService,
)

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII="
)


class ProviderTests(unittest.TestCase):
    def test_deepseek_resolution_and_capabilities(self):
        with self.assertRaises(ProviderConfigError):
            resolve_provider("deepseek", env={}, require_api_key=True)
        resolved = resolve_provider(
            "ds",
            api_key="ds-key",
            env={"DEEPSEEK_BASE_URL": "https://example.invalid/v1", "DEEPSEEK_MODEL": "deepseek-reasoner"},
        )
        self.assertEqual(resolved.name, "deepseek")
        self.assertEqual(resolved.base_url, "https://example.invalid/v1")
        self.assertEqual(resolved.model, "deepseek-reasoner")
        caps = resolve_capabilities("deepseek", "deepseek-reasoner")
        self.assertFalse(caps.vision)
        self.assertFalse(caps.json_schema)
        self.assertTrue(caps.tools)
        self.assertTrue(caps.mcp)

    def test_local_alias_and_model_route(self):
        resolved = resolve_provider(
            "lmstudio",
            model="qwen3-vl-4b-instruct",
            env={},
        )
        self.assertEqual(resolved.name, "local")
        self.assertEqual(resolved.base_url, "http://127.0.0.1:1234/v1")
        self.assertEqual(resolved.api_key, "lm-studio")
        caps = resolve_capabilities("local", "qwen3-vl-4b-instruct")
        self.assertTrue(caps.vision)
        self.assertEqual(
            parse_model_route("deepseek/deepseek-chat", "local", ["local", "deepseek"]),
            ("deepseek", "deepseek-chat"),
        )
        self.assertEqual(
            parse_model_route("Qwen/Qwen3-VL-4B-Instruct", "local", ["local", "deepseek"]),
            ("local", "Qwen/Qwen3-VL-4B-Instruct"),
        )
        self.assertEqual(
            parse_model_route("local:qwen3-vl-4b-instruct", "deepseek", ["local", "deepseek"]),
            ("local", "qwen3-vl-4b-instruct"),
        )

    def test_deepseek_structured_output_downgrade(self):
        rf = {
            "type": "json_schema",
            "json_schema": {
                "name": "math_answer",
                "schema": {
                    "type": "object",
                    "properties": {"answer": {"type": "integer"}},
                    "required": ["answer"],
                },
            },
        }
        messages = [{"role": "user", "content": "2+2 等于几？"}]
        normalized, new_messages = normalize_response_format(
            "deepseek", rf, messages, supports_json_schema=False
        )
        self.assertEqual(normalized, {"type": "json_object"})
        self.assertEqual(new_messages[0]["role"], "system")
        self.assertIn("JSON Schema", new_messages[0]["content"])
        self.assertEqual(new_messages[1], messages[0])
        # Local json_schema provider keeps the full schema request.
        local_rf, local_messages = normalize_response_format(
            "local", rf, messages, supports_json_schema=True
        )
        self.assertEqual(local_rf["type"], "json_schema")
        self.assertEqual(local_messages, messages)
        ok, parsed, err = validate_structured_content('{"answer": 4}', normalized)
        self.assertTrue(ok)
        self.assertEqual(parsed["answer"], 4)
        self.assertEqual(err, "")
        bad, _, bad_err = validate_structured_content("not json", normalized)
        self.assertFalse(bad)
        self.assertIn("合法 JSON", bad_err)
        self.assertEqual(parse_response_format_arg("json_object"), {"type": "json_object"})
        self.assertEqual(parse_response_format_arg("none"), None)


class StubVisionClient:
    def __init__(self, answer='{"answer": 42}'):
        self.calls = []
        self.answer = answer

    def list_models(self):
        return ["stub-model"]

    def stream_chat(self, model, messages, **kwargs):
        self.calls.append({"model": model, "messages": messages, "kwargs": kwargs})
        yield {"type": "content", "text": self.answer}


class LocalAgentProviderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp.name)
        (self.workspace / "tiny.png").write_bytes(TINY_PNG)

    def tearDown(self):
        self.tmp.cleanup()

    def test_deepseek_rejects_image_before_backend_call(self):
        config = AgentConfig(
            provider="deepseek",
            backend_url="http://127.0.0.1:9/v1",
            api_key="ds-key",
            model="deepseek-chat",
            workspace=str(self.workspace),
        )
        stub = StubVisionClient()
        agent = LocalAgent(config, client=stub)
        result = agent.run_turn("看看图片", ["tiny.png"])
        self.assertFalse(result.ok)
        self.assertIn("不支持图片", result.error)
        self.assertEqual(stub.calls, [])
        self.assertEqual(result.provider, "deepseek")

    def test_structured_output_ok_and_invalid(self):
        config = AgentConfig(
            backend_url="http://127.0.0.1:9/v1",
            model="stub-model",
            workspace=str(self.workspace),
            response_format={"type": "json_object"},
        )
        stub = StubVisionClient('{"answer": 42}')
        agent = LocalAgent(config, client=stub)
        result = agent.run_turn("返回 JSON")
        self.assertTrue(result.ok)
        self.assertTrue(result.structured_ok)
        rf_sent = stub.calls[0]["kwargs"]["response_format"]
        self.assertEqual(rf_sent["type"], "json_schema")
        self.assertEqual(rf_sent["json_schema"]["name"], "json_response")
        bad_stub = StubVisionClient("not json")
        bad_agent = LocalAgent(config, client=bad_stub)
        bad = bad_agent.run_turn("返回 JSON")
        self.assertFalse(bad.ok)
        self.assertFalse(bad.structured_ok)
        self.assertIn("合法 JSON", bad.structured_error)


class FakeUpstreamHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _json_body(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw.decode("utf-8"))

    def _send_json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.endswith("/models"):
            self._send_json({"data": [
                {"id": "local-vision-vl"},
                {"id": "local-text"},
            ]})
            return
        self._send_json({"error": "not found"}, status=404)

    def do_POST(self):
        body = self._json_body()
        self.server.requests.append(body)
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunks = [
                {"choices": [{"delta": {"content": "流式"}}]},
                {"choices": [{"delta": {"content": "回答"}}]},
            ]
            for chunk in chunks:
                self.wfile.write(("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode("utf-8"))
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return
        messages = body.get("messages") or []
        last = messages[-1] if messages else {}
        if last.get("role") == "tool":
            content = "工具结果 " + str(last.get("content"))
            self._send_json({"choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}]})
            return
        user_text = json.dumps(messages[-1] if messages else {}, ensure_ascii=False)
        names = [
            (t.get("function") or {}).get("name")
            for t in body.get("tools") or []
            if isinstance(t, dict)
        ]
        if ("tool" in user_text.lower() or "调用" in user_text) and "mcp_echo" in names:
            self._send_json({"choices": [{
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "mcp_echo",
                            "arguments": json.dumps({"text": "hi"}),
                        },
                    }],
                },
                "finish_reason": "tool_calls",
            }]})
            return
        if "json" in user_text.lower():
            self._send_json({"choices": [{
                "message": {"role": "assistant", "content": '{"answer": 42}'},
                "finish_reason": "stop",
            }]})
            return
        self._send_json({"choices": [{
            "message": {"role": "assistant", "content": "上游回答"},
            "finish_reason": "stop",
        }]})


class RelayTests(unittest.TestCase):
    def setUp(self):
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), FakeUpstreamHandler)
        self.upstream.requests = []
        self.upstream_thread = threading.Thread(target=self.upstream.serve_forever, daemon=True)
        self.upstream_thread.start()
        self.upstream_url = f"http://127.0.0.1:{self.upstream.server_port}/v1"

        self.registry = ToolRegistry()

        def echo(args):
            return {"ok": True, "echo": args.get("text", "")}

        self.registry.register(ToolSpec(
            name="mcp_echo",
            description="Echo text through an MCP-like tool.",
            parameters={
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
            handler=echo,
            source="mcp",
        ))
        self.config = RelayConfig(
            providers=["local", "deepseek", "openai"],
            default_provider="local",
            overrides={
                "local": {"base_url": self.upstream_url, "api_key": "local-key", "model": "local-vision-vl"},
                "deepseek": {"base_url": self.upstream_url, "api_key": "ds-key", "model": "deepseek-chat"},
                "openai": {"base_url": self.upstream_url, "api_key": "oa-key", "model": "gpt-4o-mini"},
            },
            timeout=10,
            max_steps=4,
            max_tool_result_chars=2000,
            mcp_mode="auto",
        )
        self.service = RelayService(self.config, registry=self.registry, env={})

    def tearDown(self):
        self.service.close()
        self.upstream.shutdown()
        self.upstream.server_close()

    def test_models_and_capabilities(self):
        status = self.service.status()
        self.assertTrue(status["ok"])
        self.assertEqual(status["default_provider"], "local")
        self.assertTrue(status["mcp"]["connected"])
        models = self.service.models_payload()
        ids = [m["id"] for m in models["data"]]
        self.assertIn("local/local-vision-vl", ids)
        self.assertIn("deepseek/deepseek-chat", ids)
        self.assertIn("openai/gpt-4o-mini", ids)
        caps = self.service.capabilities_payload()
        self.assertEqual(caps["object"], "pasagent.capabilities")
        self.assertTrue(caps["providers"]["openai"]["capabilities"]["vision_capable"])
        self.assertFalse(caps["providers"]["deepseek"]["capabilities"]["vision_capable"])

    def test_deepseek_text_and_structured_downgrade(self):
        completion, mode = self.service.handle_chat({
            "model": "deepseek/deepseek-chat",
            "messages": [{"role": "user", "content": "请用 json 回答"}],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "answer",
                    "schema": {
                        "type": "object",
                        "properties": {"answer": {"type": "integer"}},
                        "required": ["answer"],
                    },
                },
            },
        })
        self.assertEqual(mode, "json")
        self.assertEqual(completion["pasagent"]["provider"], "deepseek")
        self.assertTrue(completion["pasagent"]["structured_ok"])
        self.assertEqual(completion["choices"][0]["message"]["content"], '{"answer": 42}')
        upstream_req = self.upstream.requests[-1]
        self.assertEqual(upstream_req["model"], "deepseek-chat")
        self.assertEqual(upstream_req["response_format"], {"type": "json_object"})
        self.assertEqual(upstream_req["messages"][0]["role"], "system")
        self.assertIn("JSON Schema", upstream_req["messages"][0]["content"])

    def test_deepseek_rejects_image_but_local_vision_accepts(self):
        image_message = [{
            "role": "user",
            "content": [
                {"type": "text", "text": "看图"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
            ],
        }]
        with self.assertRaises(RelayError) as ctx:
            self.service.handle_chat({
                "model": "deepseek/deepseek-chat",
                "messages": image_message,
            })
        self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(ctx.exception.code, "vision_unsupported")
        completion, _ = self.service.handle_chat({
            "model": "local/local-vision-vl",
            "messages": image_message,
        })
        self.assertEqual(completion["choices"][0]["message"]["content"], "上游回答")
        self.assertTrue(completion["pasagent"]["capabilities"]["vision_capable"])

    def test_mcp_tool_injection_and_agent_loop(self):
        completion, _ = self.service.handle_chat({
            "model": "local/local-vision-vl",
            "messages": [{"role": "user", "content": "请调用 tool 测试"}],
        })
        message = completion["choices"][0]["message"]
        self.assertIn("工具结果", message["content"])
        self.assertIn("hi", message["content"])
        trace = completion["pasagent"]["tool_trace"]
        self.assertEqual(len(trace), 1)
        self.assertEqual(trace[0]["name"], "mcp_echo")
        self.assertTrue(trace[0]["ok"])
        # First upstream call had relay-injected MCP tool; second had tool result.
        first_req, second_req = self.upstream.requests[-2:]
        names = [t["function"]["name"] for t in first_req["tools"]]
        self.assertIn("mcp_echo", names)
        self.assertEqual(second_req["messages"][-1]["role"], "tool")
        self.assertIn('"echo": "hi"', second_req["messages"][-1]["content"])

    def test_http_health_models_and_stream(self):
        httpd = RelayHTTPServer(("127.0.0.1", 0), self.service)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{httpd.server_port}"
        try:
            with urllib.request.urlopen(base + "/health", timeout=5) as resp:
                health = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(health["ok"])
            req = urllib.request.Request(
                base + "/v1/chat/completions",
                data=json.dumps({
                    "model": "local/local-vision-vl",
                    "messages": [{"role": "user", "content": "流式测试"}],
                    "stream": True,
                    "pasagent_mcp": False,
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                body = resp.read().decode("utf-8")
            self.assertIn("流式", body)
            self.assertIn("回答", body)
            self.assertIn("[DONE]", body)
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()