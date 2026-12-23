# -*- coding: utf-8 -*-
import contextlib
import io
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from agent_tools import ToolRegistry, ToolSpec  # noqa: E402
from hub_config import HubConfig, HubConfigError  # noqa: E402
from hub_context import (  # noqa: E402
    HubContext,
    MemoryStore,
    PlanStore,
    content_to_text,
)
from hub_mcp import (  # noqa: E402
    HttpMCPClient,
    StdioMCPClient,
    _mcp_result_to_tool_result,
    add_http_mcp_tools,
    add_stdio_mcp_tools,
)
from hub_policy import PermissionPolicy  # noqa: E402
from hub_runtime import HubRuntime  # noqa: E402
import pasagent_hub  # noqa: E402


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def list_model_records(self):
        return [{"id": "fake-model"}]

    def stream_chat(self, model, messages, **kwargs):
        self.requests.append({"model": model, "messages": messages, "kwargs": kwargs})
        response = self.responses.pop(0) if self.responses else {"type": "content", "text": "done"}
        yield response


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class HubConfigTests(unittest.TestCase):
    def test_config_manifest_is_language_unbounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "pasagent.hub.json"
            cfg_path.write_text(json.dumps({
                "version": 1,
                "workspace": ".",
                "agent": {"provider": "local", "permission_mode": "readonly"},
                "sources": {
                    "builtin": {"enabled": True},
                    "lingofuse": {"enabled": "auto", "language": "go", "endpoint": "ipc:agent"},
                    "mcp_servers": [
                        {"id": "rust-tools", "language": "rust", "command": ["rust-mcp"]},
                        {"id": "off", "language": "java", "command": ["java-mcp"], "enabled": False},
                    ],
                },
            }), encoding="utf-8")
            cfg = HubConfig.load(cfg_path)
            self.assertEqual(cfg.workspace, root.resolve())
            manifest = cfg.manifest()
            self.assertEqual(manifest["kind"], "pasagent-hub-capability-manifest")
            self.assertEqual(manifest["permission"]["mode"], "readonly")
            self.assertTrue(manifest["extensibility"]["new_language_requires_core_change"] is False)
            self.assertEqual(manifest["extensibility"]["language_connectors"], "unbounded")
            self.assertIn("go", manifest["languages"])
            self.assertIn("rust", manifest["languages"])
            self.assertNotIn("java", manifest["languages"])
            self.assertEqual(len(manifest["connectors"]), 4)

    def test_invalid_config_version_and_shapes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(HubConfigError):
                HubConfig({"version": 2}, path=root / "x.json")
            with self.assertRaises(HubConfigError):
                HubConfig({"sources": {"mcp_servers": [{"language": "python"}]}}, path=root / "x.json")
            with self.assertRaises(HubConfigError):
                HubConfig({"sources": {"mcp_servers": [
                    {"id": "a", "command": "x"}, {"id": "a", "command": "y"}
                ]}}, path=root / "x.json")

    def test_check_reports_missing_workspace_and_bad_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = HubConfig({
                "version": 1,
                "workspace": "missing-dir",
                "agent": {"permission_mode": "wild"},
            }, path=root / "pasagent.hub.json")
            report = cfg.check()
            self.assertFalse(report["ok"])
            self.assertTrue(any("工作区不存在" in i for i in report["issues"]))
            self.assertTrue(any("permission_mode" in i for i in report["issues"]))


class PermissionPolicyTests(unittest.TestCase):
    def _spec(self, name, risk="read", requires_approval=False):
        return ToolSpec(
            name=name,
            description=name,
            parameters={"type": "object", "properties": {}},
            handler=lambda args: {"ok": True},
            risk=risk,
            requires_approval=requires_approval,
        )

    def test_readonly_blocks_write_and_execute(self):
        policy = PermissionPolicy("readonly")
        self.assertTrue(policy.authorize_tool(self._spec("read_it", "read"), {}).allowed)
        self.assertFalse(policy.authorize_tool(self._spec("write_it", "write"), {}).allowed)
        self.assertFalse(policy.authorize_tool(self._spec("exec_it", "execute"), {}).allowed)

    def test_standard_blocks_dangerous_command(self):
        policy = PermissionPolicy("standard")
        deny = policy.authorize_tool(
            self._spec("run_command", "execute"),
            {"command": "rm -rf /tmp/important"},
        )
        self.assertFalse(deny.allowed)
        self.assertIn("高危", deny.reason)
        allow = policy.authorize_tool(
            self._spec("run_command", "execute"),
            {"command": "echo hello"},
        )
        self.assertTrue(allow.allowed)

    def test_requires_approval_and_callback(self):
        spec = self._spec("run_python", "execute", requires_approval=True)
        standard = PermissionPolicy("standard")
        self.assertFalse(standard.authorize_tool(spec, {"code": "print(1)"}).allowed)
        calls = []

        def approve(tool, risk, args):
            calls.append((tool, risk))
            return True

        asked = PermissionPolicy("ask", approval_callback=approve)
        self.assertTrue(asked.authorize_tool(spec, {"code": "print(1)"}).allowed)
        self.assertEqual(calls, [("run_python", "execute")])
        trusted = PermissionPolicy("trusted")
        self.assertTrue(trusted.authorize_tool(spec, {"code": "print(1)"}).allowed)

    def test_audit_log_hides_large_argument_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = Path(tmp) / "audit.jsonl"
            policy = PermissionPolicy("standard", audit_file=audit)
            decision = policy.authorize_tool(
                self._spec("write_text_file", "write"),
                {"path": "a.txt", "content": "secret-payload"},
            )
            self.assertTrue(decision.allowed)
            event = json.loads(audit.read_text(encoding="utf-8").strip())
            self.assertEqual(event["tool"], "write_text_file")
            self.assertEqual(event["args_preview"]["path"], "a.txt")
            self.assertNotIn("secret-payload", json.dumps(event))
            self.assertIn("<str:", event["args_preview"]["content"])

    def test_registry_integration_blocks_handler(self):
        called = []

        def handler(args):
            called.append(args)
            return {"ok": True}

        registry = ToolRegistry()
        registry.register(ToolSpec(
            name="danger",
            description="danger",
            parameters={"type": "object", "properties": {}},
            handler=handler,
            risk="execute",
            requires_approval=True,
        ))
        result = registry.call("danger", {}, policy=PermissionPolicy("standard"))
        self.assertFalse(result["ok"])
        self.assertEqual(called, [])


class ContextAndPlanTests(unittest.TestCase):
    def test_memory_add_search_and_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory.jsonl"
            memory = MemoryStore(path)
            memory.add("pasAgent 中枢需要支持多语言连接器", tags=["hub", "language"])
            memory.add("项目 UI 必须使用 Delphi 或 Lazarus 设计器", tags=["ui"])
            hits = memory.search("多语言 连接器", limit=2)
            self.assertTrue(hits)
            self.assertIn("多语言", hits[0]["content"])
            reloaded = MemoryStore(path)
            self.assertEqual(len(reloaded.search("设计器", limit=2)), 1)

    def test_plan_store_roundtrip_and_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            plan = PlanStore(path)
            data = plan.update([
                {"title": "设计中枢契约", "status": "completed"},
                {"title": "接 LingoFuse", "status": "in_progress", "note": "等待多语言"},
            ])
            self.assertEqual(len(data["items"]), 2)
            self.assertIn("[x] 设计中枢契约", plan.render())
            with self.assertRaises(ValueError):
                plan.update([{"title": "bad", "status": "unknown"}])
            reloaded = PlanStore(path)
            self.assertEqual(len(reloaded.get()["items"]), 2)

    def test_context_injects_rules_memory_plan_and_compacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            _write(workspace / "PASAGENT.md", "规则：先规划，再执行。")
            memory = MemoryStore(workspace / ".pasagent" / "memory.jsonl")
            memory.add("用户喜欢中文回答")
            plan = PlanStore(workspace / ".pasagent" / "plan.json")
            plan.update([{"title": "测试上下文", "status": "in_progress"}])
            context = HubContext(workspace, rule_names=["PASAGENT.md"], memory=memory, plan=plan)
            prompt = context.build_system_prompt("基础提示", "你喜欢什么语言")
            self.assertIn("规则：先规划，再执行。", prompt)
            self.assertIn("[当前计划]", prompt)
            self.assertIn("用户喜欢中文回答", prompt)

            messages = [
                {"role": "user", "content": "旧问题 " * 300},
                {"role": "assistant", "content": "旧回答 " * 300},
                {"role": "user", "content": "最近的问题"},
                {"role": "assistant", "content": "最近的回答"},
            ]
            compacted = context.build_messages("系统提示", messages, max_history_chars=1000)
            self.assertEqual(compacted[0]["role"], "system")
            self.assertTrue(any("较早对话已压缩" in content_to_text(m.get("content")) for m in compacted))
            self.assertIn("最近的问题", content_to_text(compacted[-2].get("content")))

    def test_plan_and_memory_tools_registered(self):
        registry = ToolRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            memory = MemoryStore(root / "memory.jsonl")
            plan = PlanStore(root / "plan.json")
            memory.memory_tools(registry)
            plan.plan_tools(registry)
            self.assertIn("memory_add", registry.names())
            self.assertIn("update_plan", registry.names())
            added = registry.call("memory_add", {"content": "记住这个"})
            self.assertTrue(added["ok"])
            updated = registry.call("update_plan", {"items": [{"title": "任务"}]})
            self.assertTrue(updated["ok"])
            got = registry.call("get_plan", {})
            self.assertEqual(got["plan"]["items"][0]["title"], "任务")


class MCPStdioTests(unittest.TestCase):
    def _make_server(self, root: Path) -> Path:
        script = root / "mock_mcp.py"
        _write(script, r'''
import json
import sys

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        msg = json.loads(line)
    except Exception:
        continue
    method = msg.get("method")
    mid = msg.get("id")
    if mid is None:
        continue
    if method == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "mock", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "echo", "description": "Echo text",
                             "inputSchema": {"type": "object",
                                             "properties": {"text": {"type": "string"}},
                                             "required": ["text"]}}]}
    elif method == "tools/call":
        params = msg.get("params") or {}
        args = params.get("arguments") or {}
        if params.get("name") == "echo":
            result = {"content": [{"type": "text", "text": str(args.get("text", ""))}],
                      "isError": False}
        else:
            result = {"content": [{"type": "text", "text": "unknown"}], "isError": True}
    else:
        result = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": result}) + "\n")
    sys.stdout.flush()
''')
        return script

    def test_stdio_mcp_client_and_registry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = self._make_server(root)
            command = [sys.executable, "-X", "utf8", str(script)]
            client = StdioMCPClient(command, timeout_s=10)
            try:
                init = client.initialize()
                self.assertIn("capabilities", init)
                tools = client.list_tools()
                self.assertEqual(tools[0]["name"], "echo")
                result = client.call_tool("echo", {"text": "你好"})
                converted = _mcp_result_to_tool_result(result)
                self.assertTrue(converted["ok"])
                self.assertEqual(converted["result"], "你好")
            finally:
                client.close()

            registry = ToolRegistry()
            info = add_stdio_mcp_tools(registry, {
                "id": "mock",
                "language": "python",
                "command": command,
                "risk": "read",
                "timeout_s": 10,
            })
            try:
                self.assertTrue(info["ok"], info)
                self.assertIn("mcp__mock__echo", registry.names())
                spec = registry.tools["mcp__mock__echo"]
                self.assertEqual(spec.risk, "read")
                self.assertEqual(spec.connector, "mcp:mock")
                self.assertEqual(spec.language, "python")
                called = registry.call("mcp__mock__echo", {"text": "hub"})
                self.assertTrue(called["ok"])
                self.assertEqual(called["result"], "hub")
            finally:
                if info.get("client") is not None:
                    info["client"].close()

    def test_mcp_start_failure_is_structured(self):
        registry = ToolRegistry()
        info = add_stdio_mcp_tools(registry, {
            "id": "missing",
            "command": ["definitely-not-an-existing-command-xyz"],
        })
        self.assertFalse(info["ok"])
        self.assertIn("error", info)


class MockMcpHttpHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    requests = []

    def log_message(self, fmt, *args):
        return

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        msg = json.loads(raw.decode("utf-8"))
        headers = {k.lower(): v for k, v in self.headers.items()}
        type(self).requests.append({
            "path": self.path,
            "headers": headers,
            "message": msg,
        })
        mid = msg.get("id")
        method = msg.get("method")
        if mid is None:
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if method == "initialize":
            result = {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "mock-http", "version": "1"},
            }
        elif method == "tools/list":
            result = {"tools": [{
                "name": "echo",
                "description": "Echo over HTTP",
                "inputSchema": {
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "required": ["text"],
                },
            }]}
        elif method == "tools/call":
            params = msg.get("params") or {}
            args = params.get("arguments") or {}
            if params.get("name") == "echo":
                result = {
                    "content": [{"type": "text", "text": str(args.get("text", ""))}],
                    "isError": False,
                }
            else:
                result = {
                    "content": [{"type": "text", "text": "unknown"}],
                    "isError": True,
                }
        else:
            result = {}
        payload = json.dumps(
            {"jsonrpc": "2.0", "id": mid, "result": result},
            ensure_ascii=False,
        )
        if self.path.startswith("/sse"):
            body = ("event: message\ndata: " + payload + "\n\n").encode("utf-8")
            content_type = "text/event-stream"
        else:
            body = payload.encode("utf-8")
            content_type = "application/json"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        if method == "initialize":
            self.send_header("Mcp-Session-Id", "mock-session-42")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class MCPHttpTests(unittest.TestCase):
    def setUp(self):
        MockMcpHttpHandler.requests = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), MockMcpHttpHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_http_json_session_header_and_registry(self):
        client = HttpMCPClient(
            self.base + "/json",
            headers={"X-Test": "1"},
            timeout_s=5,
        )
        init = client.initialize()
        self.assertIn("capabilities", init)
        tools = client.list_tools()
        self.assertEqual(tools[0]["name"], "echo")
        result = client.call_tool("echo", {"text": "中文"})
        converted = _mcp_result_to_tool_result(result)
        self.assertTrue(converted["ok"])
        self.assertEqual(converted["result"], "中文")
        calls = MockMcpHttpHandler.requests
        self.assertTrue(all(c["headers"].get("x-test") == "1" for c in calls))
        init_index = next(i for i, c in enumerate(calls) if c["message"].get("method") == "initialize")
        later = calls[init_index + 1:]
        self.assertTrue(later)
        self.assertTrue(all(c["headers"].get("mcp-session-id") == "mock-session-42" for c in later))

        registry = ToolRegistry()
        info = add_http_mcp_tools(registry, {
            "id": "remote",
            "transport": "http",
            "url": self.base + "/json",
            "language": "python",
            "risk": "read",
            "headers": {"X-Test": "1"},
            "timeout_s": 5,
        })
        try:
            self.assertTrue(info["ok"], info)
            self.assertEqual(info["transport"], "mcp-http")
            self.assertIn("mcp__remote__echo", registry.names())
            called = registry.call("mcp__remote__echo", {"text": "hub"})
            self.assertTrue(called["ok"])
            self.assertEqual(called["result"], "hub")
        finally:
            if info.get("client") is not None:
                info["client"].close()

    def test_http_sse_response(self):
        client = HttpMCPClient(self.base + "/sse", timeout_s=5)
        self.assertIn("capabilities", client.initialize())
        self.assertEqual(client.list_tools()[0]["name"], "echo")
        result = client.call_tool("echo", {"text": "sse"})
        converted = _mcp_result_to_tool_result(result)
        self.assertTrue(converted["ok"])
        self.assertEqual(converted["result"], "sse")


class HubRuntimeAndCLITests(unittest.TestCase):
    def _config(self, root: Path, mcp_servers=None, **agent_overrides):
        agent = {"provider": "local", "model": "fake-model", "permission_mode": "standard"}
        agent.update(agent_overrides)
        cfg_path = root / "pasagent.hub.json"
        cfg_path.write_text(json.dumps({
            "version": 1,
            "workspace": ".",
            "agent": agent,
            "context": {
                "rules": ["PASAGENT.md"],
                "memory_file": ".pasagent/memory.jsonl",
                "plan_file": ".pasagent/plan.json",
                "audit_file": ".pasagent/audit.jsonl",
            },
            "sources": {
                "builtin": {"enabled": True, "allow_write": True},
                "lingofuse": {"enabled": False},
                "mcp_servers": list(mcp_servers or []),
            },
        }, ensure_ascii=False), encoding="utf-8")
        return cfg_path

    def test_runtime_injects_context_and_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root / "PASAGENT.md", "工程规则：使用设计器，不允许纯代码 UI。")
            plan = PlanStore(root / ".pasagent" / "plan.json")
            plan.update([{"title": "初始化中枢", "status": "in_progress"}])
            memory = MemoryStore(root / ".pasagent" / "memory.jsonl")
            memory.add("用户要求中文回复")
            cfg = HubConfig.load(self._config(root))
            fake = FakeClient([{"type": "content", "text": "中枢已启动"}])
            runtime = HubRuntime(cfg, client=fake)
            try:
                agent = runtime.build_agent()
                result = agent.run_turn("用户要求什么语言回复，按计划开始")
                self.assertTrue(result.ok, result.error)
                self.assertEqual(result.answer, "中枢已启动")
                system_message = fake.requests[0]["messages"][0]["content"]
                self.assertIn("工程规则：使用设计器", system_message)
                self.assertIn("[当前计划]", system_message)
                self.assertIn("用户要求中文回复", system_message)
                tools = agent.registry.names()
                self.assertIn("update_plan", tools)
                self.assertIn("memory_search", tools)
                self.assertNotIn("run_python", tools)
            finally:
                runtime.close()

    def test_runtime_readonly_blocks_write_tool_via_agent_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = HubConfig.load(self._config(root, permission_mode="readonly"))
            call = {
                "type": "tool_calls",
                "calls": [{
                    "id": "c1",
                    "function": {
                        "name": "write_text_file",
                        "arguments": json.dumps({"path": "blocked.txt", "content": "x"}),
                    },
                }],
            }
            fake = FakeClient([call, {"type": "content", "text": "已阻止写入"}])
            runtime = HubRuntime(cfg, client=fake)
            try:
                agent = runtime.build_agent()
                result = agent.run_turn("写入文件")
                self.assertTrue(result.ok)
                self.assertEqual(len(result.tool_calls), 1)
                self.assertFalse(result.tool_calls[0]["ok"])
                self.assertFalse((root / "blocked.txt").exists())
                self.assertTrue((root / ".pasagent" / "audit.jsonl").exists())
            finally:
                runtime.close()

    def test_cli_check_and_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = self._config(root)
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = pasagent_hub.main(["--config", str(cfg_path), "--check"])
            self.assertEqual(code, 0)
            report = json.loads(buffer.getvalue())
            self.assertTrue(report["ok"])
            self.assertIn("manifest", report)
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = pasagent_hub.main(["--config", str(cfg_path), "--manifest"])
            self.assertEqual(code, 0)
            manifest = json.loads(buffer.getvalue())
            self.assertEqual(manifest["permission"]["mode"], "standard")

    def test_runtime_health_reload_http_mcp_and_relay(self):
        from relay_server import RelayConfig, RelayService

        MockMcpHttpHandler.requests = []
        mcp_server = ThreadingHTTPServer(("127.0.0.1", 0), MockMcpHttpHandler)
        mcp_thread = threading.Thread(target=mcp_server.serve_forever, daemon=True)
        mcp_thread.start()
        url = f"http://127.0.0.1:{mcp_server.server_port}/json"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _write(root / "PASAGENT.md", "规则：先检查连接器。")
                server_one = {
                    "id": "remote",
                    "transport": "streamable-http",
                    "url": url + "?token=secret",
                    "language": "python",
                    "risk": "read",
                    "timeout_s": 5,
                }
                cfg_path = self._config(root, mcp_servers=[server_one])
                cfg = HubConfig.load(cfg_path)
                runtime = HubRuntime(cfg)
                try:
                    health = runtime.health()
                    self.assertTrue(health["ok"], health)
                    kinds = {c["id"]: c for c in health["connectors"]}
                    self.assertEqual(kinds["remote"]["status"], "up")
                    self.assertTrue(kinds["remote"]["connected"])
                    self.assertIn("mcp__remote__echo", kinds["remote"]["registered"])
                    self.assertEqual(kinds["lingofuse:pascal"]["status"], "disabled")
                    manifest = runtime.manifest()
                    server_manifest = manifest["connectors"][-1]
                    self.assertEqual(server_manifest["kind"], "mcp-http")
                    self.assertNotIn("secret", server_manifest["details"]["url"])
                    self.assertEqual(manifest["diagnostics"]["mcp_servers"][0]["transport"], "mcp-http")

                    server_two = dict(server_one)
                    server_two["id"] = "remote2"
                    cfg_path = self._config(root, mcp_servers=[server_two])
                    reloaded = runtime.reload()
                    self.assertTrue(reloaded["ok"], reloaded)
                    self.assertIn("mcp__remote2__echo", runtime.registry.names())
                    self.assertNotIn("mcp__remote__echo", runtime.registry.names())
                    self.assertIsInstance(runtime.build_agent().registry, ToolRegistry)

                    buffer = io.StringIO()
                    with contextlib.redirect_stdout(buffer):
                        code = pasagent_hub.main(["--config", str(cfg_path), "--health"])
                    self.assertEqual(code, 0)
                    cli_report = json.loads(buffer.getvalue())
                    self.assertTrue(cli_report["ok"])
                    cli_connectors = {c["id"]: c for c in cli_report["connectors"]}
                    self.assertIn("mcp__remote2__echo", cli_connectors["remote2"]["registered"])

                    relay = RelayService(
                        RelayConfig(
                            providers=["local"],
                            default_provider="local",
                            overrides={"local": {
                                "base_url": "http://127.0.0.1:9/v1",
                                "api_key": "test-key",
                                "model": "fake-model",
                            }},
                            hub_config=str(cfg_path),
                        ),
                        env={},
                    )
                    try:
                        status = relay.status()
                        self.assertIn("hub", status)
                        self.assertIn("connectors", status["hub"])
                        self.assertEqual(status["hub"]["diagnostics"]["mcp_servers"][0]["id"], "remote2")
                        self.assertIn("mcp__remote2__echo", status["mcp"]["tool_names"])
                        self.assertIn("write_text_file", status["mcp"]["tool_names"])
                        caps = relay.capabilities_payload()
                        self.assertEqual(caps["object"], "pasagent.capabilities")
                        self.assertIn("hub", caps)
                        self.assertIs(relay.policy, relay.hub_runtime.policy)
                        called = relay.registry.call(
                            "mcp__remote2__echo",
                            {"text": "relay"},
                            policy=relay.policy,
                        )
                        self.assertTrue(called["ok"], called)
                        self.assertEqual(called["result"], "relay")
                    finally:
                        relay.close()
                finally:
                    runtime.close()
        finally:
            mcp_server.shutdown()
            mcp_server.server_close()


if __name__ == "__main__":
    unittest.main()
