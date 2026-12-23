#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for relay resilience: retry, fallback, rate limiting and token stats."""

from __future__ import annotations

import json
import os
import sys
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "src"))

from agent_tools import ToolRegistry, ToolSpec  # noqa: E402
from relay_gateway import (  # noqa: E402
    GatewayStats,
    RateLimiter,
    RetryPolicy,
    is_retryable_backend_error,
    merge_usage,
    normalize_usage,
)
from relay_server import (  # noqa: E402
    RelayConfig,
    RelayError,
    RelayHTTPServer,
    RelayService,
    build_arg_parser,
    config_from_args,
)


class GatewayPrimitiveTests(unittest.TestCase):
    def test_retry_policy_backoff(self):
        policy = RetryPolicy(max_retries=2, backoff_ms=100, max_backoff_ms=250)
        self.assertEqual(policy.total_attempts, 3)
        self.assertEqual(policy.delay_seconds(0), 0.1)
        self.assertEqual(policy.delay_seconds(1), 0.2)
        self.assertEqual(policy.delay_seconds(2), 0.25)
        self.assertEqual(RetryPolicy(max_retries=0).total_attempts, 1)
        self.assertEqual(RetryPolicy(max_retries=-3).total_attempts, 1)

    def test_usage_normalization_and_merge(self):
        self.assertEqual(
            normalize_usage({"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14}),
            {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
        )
        self.assertEqual(
            normalize_usage({"input_tokens": 3, "output_tokens": 2}),
            {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
        )
        self.assertIsNone(normalize_usage(None))
        self.assertIsNone(normalize_usage({"prompt_tokens": 0, "completion_tokens": 0}))
        merged = merge_usage(
            {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
            {"prompt_tokens": 5, "completion_tokens": 4, "total_tokens": 9},
        )
        self.assertEqual(merged, {"prompt_tokens": 7, "completion_tokens": 5, "total_tokens": 12})

    def test_rate_limiter_sliding_window(self):
        limiter = RateLimiter(2, window_seconds=60)
        self.assertTrue(limiter.try_acquire(now=1.0)[0])
        self.assertTrue(limiter.try_acquire(now=2.0)[0])
        allowed, retry_after = limiter.try_acquire(now=3.0)
        self.assertFalse(allowed)
        self.assertAlmostEqual(retry_after, 58.0)
        self.assertTrue(limiter.try_acquire(now=61.5)[0])
        disabled = RateLimiter(0)
        self.assertTrue(disabled.enabled is False)
        self.assertEqual(disabled.try_acquire(), (True, 0.0))

    def test_retryable_error_classification(self):
        class Err(Exception):
            def __init__(self, status_code=None, retryable=None):
                super().__init__("boom")
                self.status_code = status_code
                self.retryable = retryable

        self.assertTrue(is_retryable_backend_error(Err(status_code=0)))
        self.assertTrue(is_retryable_backend_error(Err(status_code=429)))
        self.assertTrue(is_retryable_backend_error(Err(status_code=503)))
        self.assertFalse(is_retryable_backend_error(Err(status_code=400)))
        self.assertFalse(is_retryable_backend_error(Err(status_code=401)))
        self.assertFalse(is_retryable_backend_error(Err(retryable=False)))

    def test_stats_snapshot(self):
        stats = GatewayStats()
        stats.record_request()
        stats.record_attempt("local")
        stats.record_retry("local")
        stats.record_latency("local", 12.5)
        stats.record_usage("local", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})
        stats.record_request_ok("local")
        snap = stats.snapshot()
        self.assertEqual(snap["requests"], {"total": 1, "ok": 1, "failed": 0})
        self.assertEqual(snap["retries"], 1)
        self.assertEqual(snap["tokens"]["total_tokens"], 15)
        self.assertEqual(snap["providers"]["local"]["avg_latency_ms"], 12.5)
        self.assertEqual(snap["providers"]["local"]["prompt_tokens"], 10)


class GatewayUpstreamHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _body(self):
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

    def _send_sse(self, chunks):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.end_headers()
        for chunk in chunks:
            line = "data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n"
            self.wfile.write(line.encode("utf-8"))
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def do_GET(self):
        if self.path.endswith("/models"):
            self._send_json({"data": [
                {"id": "good"},
                {"id": "local-vision-vl"},
                {"id": "flaky"},
                {"id": "always-fail"},
                {"id": "stream-fail"},
                {"id": "tool-fail"},
            ]})
            return
        self._send_json({"error": "not found"}, status=404)

    def do_POST(self):
        body = self._body()
        self.server.requests.append(body)
        model = str(body.get("model") or "")
        counts = self.server.counts
        counts[model] = counts.get(model, 0) + 1
        attempt = counts[model]
        if model == "always-fail":
            self._send_json({"error": "always failing"}, status=503)
            return
        if model == "flaky" and attempt == 1:
            self._send_json({"error": "temporary failure"}, status=503)
            return
        if model == "stream-fail" and self.server.fail_stream_once:
            self.server.fail_stream_once = False
            self._send_json({"error": "stream temporary failure"}, status=503)
            return
        if model == "tool-fail":
            messages = body.get("messages") or []
            last = messages[-1] if messages else {}
            if last.get("role") == "tool":
                self._send_json({"error": "after tool failure"}, status=503)
                return
            tool_names = [
                (t.get("function") or {}).get("name")
                for t in body.get("tools") or []
                if isinstance(t, dict)
            ]
            if "mcp_echo" in tool_names:
                self._send_json({"choices": [{
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "call_fail_1",
                            "type": "function",
                            "function": {
                                "name": "mcp_echo",
                                "arguments": json.dumps({"text": "before-failure"}),
                            },
                        }],
                    },
                    "finish_reason": "tool_calls",
                }], "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3}})
                return
            self._send_json({"error": "missing tool"}, status=400)
            return
        if body.get("stream"):
            self._send_sse([
                {"choices": [{"delta": {"content": "流式"}}]},
                {"choices": [{"delta": {"content": "成功"}}]},
                {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}},
            ])
            return
        self._send_json({
            "choices": [{
                "message": {"role": "assistant", "content": f"{model}回答"},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 4, "completion_tokens": 3, "total_tokens": 7},
        })


class GatewayRelayTests(unittest.TestCase):
    def setUp(self):
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), GatewayUpstreamHandler)
        self.upstream.requests = []
        self.upstream.counts = {}
        self.upstream.fail_stream_once = True
        self.thread = threading.Thread(target=self.upstream.serve_forever, daemon=True)
        self.thread.start()
        self.upstream_url = f"http://127.0.0.1:{self.upstream.server_port}/v1"
        self.registry = ToolRegistry()
        self.executed = []

        def echo(args):
            self.executed.append(dict(args))
            return {"ok": True, "echo": args.get("text", "")}

        self.registry.register(ToolSpec(
            name="mcp_echo",
            description="Echo text.",
            parameters={
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
            handler=echo,
            source="mcp",
        ))
        self.services = []

    def tearDown(self):
        for service in self.services:
            service.close()
        self.upstream.shutdown()
        self.upstream.server_close()

    def _make_service(self, **kwargs):
        config = RelayConfig(
            providers=["local", "deepseek"],
            default_provider="local",
            overrides={
                "local": {"base_url": self.upstream_url, "api_key": "k", "model": "good"},
                "deepseek": {"base_url": self.upstream_url, "api_key": "k", "model": "deepseek-chat"},
            },
            timeout=10,
            max_steps=4,
            max_tool_result_chars=2000,
            mcp_mode="auto",
            max_retries=kwargs.pop("max_retries", 2),
            retry_backoff_ms=kwargs.pop("retry_backoff_ms", 0),
            retry_max_backoff_ms=0,
            **kwargs,
        )
        service = RelayService(config, registry=self.registry, env={})
        self.services.append(service)
        return service

    def test_retry_success_and_token_stats(self):
        service = self._make_service(max_retries=2)
        completion, mode = service.handle_chat({
            "model": "local/flaky",
            "messages": [{"role": "user", "content": "你好"}],
            "pasagent_mcp": False,
        })
        self.assertEqual(mode, "json")
        self.assertEqual(completion["choices"][0]["message"]["content"], "flaky回答")
        self.assertTrue(completion["pasagent"]["gateway"]["fallback_used"] is False)
        self.assertEqual(completion["pasagent"]["gateway"]["attempts"], 2)
        self.assertEqual(self.upstream.counts["flaky"], 2)
        stats = service.stats_payload()
        self.assertEqual(stats["object"], "pasagent.gateway_stats")
        self.assertEqual(stats["requests"]["ok"], 1)
        self.assertEqual(stats["retries"], 1)
        self.assertEqual(stats["tokens"]["total_tokens"], 7)
        self.assertEqual(stats["providers"]["local"]["total_tokens"], 7)
        self.assertEqual(stats["providers"]["local"]["attempts"], 2)
        self.assertEqual(stats["providers"]["local"]["errors"], 1)
        status = service.status()
        self.assertIn("gateway", status)
        self.assertIn("stats", status)
        self.assertEqual(status["gateway"]["retry"]["max_retries"], 2)

    def test_fallback_after_retry_exhausted(self):
        service = self._make_service(max_retries=1, fallbacks=["local/good"])
        completion, _ = service.handle_chat({
            "model": "local/always-fail",
            "messages": [{"role": "user", "content": "fallback"}],
            "pasagent_mcp": False,
        })
        gateway = completion["pasagent"]["gateway"]
        self.assertTrue(gateway["fallback_used"])
        self.assertEqual(gateway["fallback_index"], 1)
        self.assertEqual(gateway["fallback_from"], "local/always-fail")
        self.assertEqual(completion["choices"][0]["message"]["content"], "good回答")
        self.assertEqual(self.upstream.counts["always-fail"], 2)
        self.assertEqual(self.upstream.counts["good"], 1)
        stats = service.stats_payload()
        self.assertEqual(stats["fallbacks"], 1)
        self.assertEqual(stats["requests"]["ok"], 1)
        self.assertEqual(stats["providers"]["local"]["total_tokens"], 7)

    def test_fallback_on_vision_unsupported_to_local_vision(self):
        service = self._make_service(max_retries=0, fallbacks=["local/local-vision-vl"])
        image_message = [{
            "role": "user",
            "content": [
                {"type": "text", "text": "看图"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
            ],
        }]
        completion, _ = service.handle_chat({
            "model": "deepseek/deepseek-chat",
            "messages": image_message,
            "pasagent_mcp": False,
        })
        gateway = completion["pasagent"]["gateway"]
        self.assertTrue(gateway["fallback_used"])
        self.assertEqual(gateway["fallback_from"], "deepseek/deepseek-chat")
        self.assertEqual(completion["pasagent"]["provider"], "local")
        self.assertTrue(completion["pasagent"]["capabilities"]["vision_capable"])
        self.assertEqual(self.upstream.counts.get("deepseek-chat", 0), 0)

    def test_rate_limit_returns_429(self):
        service = self._make_service(max_retries=2, rate_limit_rpm=1)
        payload = {
            "model": "local/good",
            "messages": [{"role": "user", "content": "限流"}],
            "pasagent_mcp": False,
        }
        completion, _ = service.handle_chat(payload)
        self.assertEqual(completion["choices"][0]["message"]["content"], "good回答")
        with self.assertRaises(RelayError) as ctx:
            service.handle_chat(payload)
        self.assertEqual(ctx.exception.status, 429)
        self.assertEqual(ctx.exception.code, "rate_limited")
        self.assertIsNotNone(ctx.exception.retry_after)
        self.assertIn("retry_after", ctx.exception.to_payload()["error"])
        stats = service.stats_payload()
        self.assertEqual(stats["rate_limited"], 1)
        self.assertEqual(stats["providers"]["local"]["rate_limited"], 1)
        self.assertEqual(stats["requests"], {"total": 2, "ok": 1, "failed": 1})

    def test_stream_retry_and_usage_stats(self):
        service = self._make_service(max_retries=1)
        result, mode = service.handle_chat({
            "model": "local/stream-fail",
            "messages": [{"role": "user", "content": "流式"}],
            "stream": True,
            "pasagent_mcp": False,
        })
        self.assertEqual(mode, "sse-body")
        body = b"".join(result).decode("utf-8")
        self.assertIn("流式", body)
        self.assertIn("成功", body)
        self.assertIn("[DONE]", body)
        self.assertIn('"usage"', body)
        self.assertEqual(self.upstream.counts["stream-fail"], 2)
        stats = service.stats_payload()
        self.assertEqual(stats["retries"], 1)
        self.assertEqual(stats["tokens"]["total_tokens"], 5)
        self.assertEqual(stats["requests"]["ok"], 1)

    def test_stream_fallback_before_headers(self):
        service = self._make_service(
            max_retries=0, fallbacks=["local/good"]
        )
        result, mode = service.handle_chat({
            "model": "local/always-fail",
            "messages": [{"role": "user", "content": "流式 fallback"}],
            "stream": True,
            "pasagent_mcp": False,
        })
        self.assertEqual(mode, "sse-body")
        body = b"".join(result).decode("utf-8")
        self.assertIn("流式", body)
        self.assertIn('"fallback_used": true', body)
        self.assertIn('"fallback_from": "local/always-fail"', body)
        self.assertEqual(self.upstream.counts.get("always-fail"), 1)
        self.assertEqual(self.upstream.counts.get("good"), 1)
        self.assertEqual(service.stats_payload()["fallbacks"], 1)

    def test_no_fallback_after_mcp_tool_executed(self):
        service = self._make_service(
            max_retries=0, fallbacks=["local/good"]
        )
        with self.assertRaises(RelayError) as ctx:
            service.handle_chat({
                "model": "local/tool-fail",
                "messages": [{"role": "user", "content": "调用工具"}],
                "pasagent_mcp": True,
            })
        self.assertEqual(ctx.exception.code, "upstream_error_after_tools")
        self.assertEqual(self.executed, [{"text": "before-failure"}])
        models = [req["model"] for req in self.upstream.requests]
        self.assertEqual(models, ["tool-fail", "tool-fail"])
        self.assertEqual(self.upstream.counts.get("good", 0), 0)
        stats = service.stats_payload()
        self.assertEqual(stats["fallbacks"], 0)
        self.assertEqual(stats["requests"]["failed"], 1)

    def test_http_stats_endpoint_and_cli_config(self):
        service = self._make_service(max_retries=0)
        service.handle_chat({
            "model": "local/good",
            "messages": [{"role": "user", "content": "统计"}],
            "pasagent_mcp": False,
        })
        httpd = RelayHTTPServer(("127.0.0.1", 0), service)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{httpd.server_port}/v1/stats", timeout=5
            ) as resp:
                stats = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(stats["object"], "pasagent.gateway_stats")
            self.assertEqual(stats["tokens"]["total_tokens"], 7)
            self.assertEqual(stats["providers"]["local"]["requests"], 1)
        finally:
            httpd.shutdown()
            httpd.server_close()

        parser = build_arg_parser()
        args = parser.parse_args([
            "--max-retries", "3",
            "--retry-backoff-ms", "50",
            "--rate-limit-rpm", "30",
            "--fallback", "deepseek/deepseek-chat, local/good",
        ])
        config = config_from_args(args)
        self.assertEqual(config.max_retries, 3)
        self.assertEqual(config.retry_backoff_ms, 50)
        self.assertEqual(config.rate_limit_rpm, 30)
        self.assertEqual(config.fallbacks, ["deepseek/deepseek-chat", "local/good"])


if __name__ == "__main__":
    unittest.main()