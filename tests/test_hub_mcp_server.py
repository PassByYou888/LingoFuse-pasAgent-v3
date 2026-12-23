# -*- coding: utf-8 -*-
"""Phase 7 tests: Hub MCP server over stdio CLI and HTTP /mcp endpoint."""

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from hub_config import HubConfig  # noqa: E402
from hub_mcp import HttpMCPClient, MCPHttpError  # noqa: E402
from hub_mcp_server import (  # noqa: E402
    HubMCPHandler,
    PROTOCOL_VERSION,
    serve_stdio,
)
from hub_runtime import HubRuntime  # noqa: E402
from hub_server import HubServerApp, create_http_server  # noqa: E402


VIEWER_TOKEN = "mcp-viewer-token"
OPERATOR_TOKEN = "mcp-operator-token"
ADMIN_TOKEN = "mcp-admin-token"


def write_hub_config(path, workspace, *, deployment=None):
    data = {
        "version": 1,
        "workspace": str(workspace),
        "agent": {"provider": "local", "model": "fake", "max_steps": 3},
        "security": {
            "allow_outside_workspace": False,
            "checkpoints": {"enabled": False, "dir": ".pasagent/checkpoints"},
        },
        "orchestration": {
            "enabled": False,
            "tasks_dir": ".pasagent/tasks",
            "audit_file": ".pasagent/orchestration.jsonl",
            "trigger_state_file": ".pasagent/triggers.json",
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
                {
                    "token": "env:PASAGENT_MCP_VIEWER_TOKEN",
                    "user": "viewer",
                    "role": "viewer",
                    "tenant": "default",
                },
                {
                    "token": "env:PASAGENT_MCP_OPERATOR_TOKEN",
                    "user": "operator",
                    "role": "operator",
                    "tenant": "default",
                },
                {
                    "token": "env:PASAGENT_MCP_ADMIN_TOKEN",
                    "user": "admin",
                    "role": "admin",
                    "tenant": "default",
                },
            ],
        },
        "tenants": {},
    }


def _exchange(handler, message):
    raw = json.dumps(message, ensure_ascii=False)
    return handler.handle_json_line(raw)


class HubMCPServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir(parents=True, exist_ok=True)
        self._old_env = {}
        for key, value in {
            "PASAGENT_MCP_VIEWER_TOKEN": VIEWER_TOKEN,
            "PASAGENT_MCP_OPERATOR_TOKEN": OPERATOR_TOKEN,
            "PASAGENT_MCP_ADMIN_TOKEN": ADMIN_TOKEN,
        }.items():
            self._old_env[key] = os.environ.get(key)
            os.environ[key] = value
        self.config_path = write_hub_config(
            self.root / "hub.json", self.workspace, deployment=tokens_config()
        )
        self.config = HubConfig.load(self.config_path)
        self.runtime = HubRuntime(self.config)

    def tearDown(self):
        self.runtime.close()
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    # ------------------------------------------------------------- manifest
    def test_manifest_declares_mcp_server_capability(self):
        manifest = self.config.manifest()
        self.assertEqual(manifest["hub_version"], "0.11.0")
        self.assertIn("mcp-server", manifest["interfaces"])
        self.assertIn("http-api", manifest["interfaces"])
        mcp_server = manifest["mcp_server"]
        self.assertTrue(mcp_server["enabled"])
        self.assertEqual(mcp_server["transports"], ["stdio", "http"])
        self.assertEqual(mcp_server["http_path"], "/mcp")
        self.assertEqual(mcp_server["protocol_version"], PROTOCOL_VERSION)
        self.assertTrue(mcp_server["http_auth_enabled"])
        self.assertTrue(mcp_server["policy_enforced"])

    # ------------------------------------------------------- JSON-RPC handler
    def test_handler_initialize_and_protocol_negotiation(self):
        handler = HubMCPHandler(self.runtime)
        init = _exchange(
            handler,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "test-client", "version": "1.0"},
                },
            },
        )
        self.assertEqual(init["jsonrpc"], "2.0")
        self.assertEqual(init["id"], 1)
        result = init["result"]
        self.assertEqual(result["protocolVersion"], "2024-11-05")
        self.assertEqual(result["serverInfo"], {"name": "pasagent-hub", "version": "0.11.0"})
        self.assertFalse(result["capabilities"]["tools"]["listChanged"])
        self.assertFalse(result["capabilities"]["resources"]["listChanged"])
        self.assertFalse(result["capabilities"]["prompts"]["listChanged"])
        self.assertIn("resources/list", result["instructions"])

        unknown = _exchange(
            handler,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "initialize",
                "params": {"protocolVersion": "1999-01-01"},
            },
        )
        self.assertEqual(unknown["result"]["protocolVersion"], PROTOCOL_VERSION)

        # Notifications never receive a response.
        self.assertIsNone(
            _exchange(
                handler,
                {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            )
        )
        self.assertIsNone(
            _exchange(handler, {"jsonrpc": "2.0", "method": "notifications/cancelled"})
        )
        self.assertEqual(_exchange(handler, {"jsonrpc": "2.0", "id": 3, "method": "ping"})["result"], {})

    def test_handler_tools_list_and_call_use_hub_registry(self):
        handler = HubMCPHandler(self.runtime)
        listed = _exchange(
            handler,
            {"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}},
        )
        tools = listed["result"]["tools"]
        by_name = {tool["name"]: tool for tool in tools}
        self.assertIn("calculate", by_name)
        self.assertIn("read_text_file", by_name)
        calc = by_name["calculate"]
        self.assertEqual(calc["inputSchema"]["type"], "object")
        self.assertIn("expression", calc["inputSchema"]["properties"])
        self.assertTrue(calc["annotations"]["readOnlyHint"])
        self.assertFalse(calc["annotations"]["destructiveHint"])
        write_tool = by_name.get("write_text_file")
        if write_tool is not None:
            self.assertFalse(write_tool["annotations"]["readOnlyHint"])
        self.assertEqual(
            [tool["name"] for tool in tools],
            sorted(tool["name"] for tool in tools),
        )

        called = _exchange(
            handler,
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "calculate", "arguments": {"expression": "(6*7)+1"}},
            },
        )
        result = called["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"]["ok"], True)
        self.assertIn("43", json.dumps(result["structuredContent"], ensure_ascii=False))
        self.assertEqual(result["content"][0]["type"], "text")
        self.assertIn("43", result["content"][0]["text"])

        unknown = _exchange(
            handler,
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "no_such_hub_tool", "arguments": {}},
            },
        )
        self.assertTrue(unknown["result"]["isError"])
        self.assertEqual(unknown["result"]["structuredContent"]["ok"], False)
        self.assertIn("未知工具", unknown["result"]["content"][0]["text"])

        # Tool failures from arguments are MCP tool errors, not JSON-RPC errors.
        bad_args = _exchange(
            handler,
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "calculate", "arguments": "not-an-object"},
            },
        )
        self.assertEqual(bad_args["error"]["code"], -32602)

        unknown_method = _exchange(
            handler,
            {"jsonrpc": "2.0", "id": 8, "method": "unknown/method"},
        )
        self.assertEqual(unknown_method["error"]["code"], -32601)

        resources = _exchange(
            handler,
            {"jsonrpc": "2.0", "id": 9, "method": "resources/list"},
        )
        resource_uris = {item["uri"] for item in resources["result"]["resources"]}
        self.assertIn("hub://manifest", resource_uris)
        self.assertIn("hub://health", resource_uris)
        self.assertIn("hub://tools", resource_uris)

        prompts = _exchange(
            handler,
            {"jsonrpc": "2.0", "id": 10, "method": "prompts/list"},
        )
        prompt_names = {item["name"] for item in prompts["result"]["prompts"]}
        self.assertIn("hub_tool_use", prompt_names)
        self.assertIn("hub_subagent_task", prompt_names)

    def test_handler_resources_prompts_and_errors(self):
        handler = HubMCPHandler(self.runtime)
        templates = _exchange(
            handler,
            {"jsonrpc": "2.0", "id": 20, "method": "resources/templates/list"},
        )
        template_uris = {
            item["uriTemplate"]
            for item in templates["result"]["resourceTemplates"]
        }
        self.assertIn("hub://sessions/{session_id}", template_uris)
        self.assertIn("hub://tasks/{task_id}/events", template_uris)

        manifest_read = _exchange(
            handler,
            {
                "jsonrpc": "2.0",
                "id": 21,
                "method": "resources/read",
                "params": {"uri": "hub://manifest"},
            },
        )
        content = manifest_read["result"]["contents"][0]
        self.assertEqual(content["mimeType"], "application/json")
        manifest_data = json.loads(content["text"])
        self.assertEqual(manifest_data["hub_version"], "0.11.0")
        self.assertTrue(manifest_data["mcp_server"]["resources"])

        tools_read = _exchange(
            handler,
            {
                "jsonrpc": "2.0",
                "id": 22,
                "method": "resources/read",
                "params": {"uri": "hub://tools"},
            },
        )
        tool_names = {
            item["name"]
            for item in json.loads(tools_read["result"]["contents"][0]["text"])["tools"]
        }
        self.assertIn("calculate", tool_names)

        missing = _exchange(
            handler,
            {
                "jsonrpc": "2.0",
                "id": 23,
                "method": "resources/read",
                "params": {"uri": "hub://no-such-resource"},
            },
        )
        self.assertEqual(missing["error"]["code"], -32002)

        invalid = _exchange(
            handler,
            {
                "jsonrpc": "2.0",
                "id": 24,
                "method": "resources/read",
                "params": {"uri": "http://example.com"},
            },
        )
        self.assertEqual(invalid["error"]["code"], -32602)

        prompt = _exchange(
            handler,
            {
                "jsonrpc": "2.0",
                "id": 25,
                "method": "prompts/get",
                "params": {
                    "name": "hub_tool_use",
                    "arguments": {
                        "tool": "calculate",
                        "arguments_json": '{"expression":"1+1"}',
                    },
                },
            },
        )
        message = prompt["result"]["messages"][0]
        self.assertEqual(message["role"], "user")
        self.assertIn("calculate", message["content"]["text"])
        self.assertIn("1+1", message["content"]["text"])

        missing_arg = _exchange(
            handler,
            {
                "jsonrpc": "2.0",
                "id": 26,
                "method": "prompts/get",
                "params": {"name": "hub_tool_use", "arguments": {}},
            },
        )
        self.assertEqual(missing_arg["error"]["code"], -32602)

        unknown_prompt = _exchange(
            handler,
            {
                "jsonrpc": "2.0",
                "id": 27,
                "method": "prompts/get",
                "params": {"name": "no_such_prompt", "arguments": {}},
            },
        )
        self.assertEqual(unknown_prompt["error"]["code"], -32602)

        workflow_disabled = _exchange(
            handler,
            {
                "jsonrpc": "2.0",
                "id": 28,
                "method": "prompts/get",
                "params": {
                    "name": "hub_workflow_run",
                    "arguments": {"workflow": "brief"},
                },
            },
        )
        self.assertEqual(workflow_disabled["error"]["code"], -32602)

    def test_orchestration_resources_and_prompt_validation(self):
        workspace2 = self.root / "workspace_orch"
        workspace2.mkdir(parents=True, exist_ok=True)
        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        raw["workspace"] = str(workspace2)
        raw["orchestration"] = {
            "enabled": True,
            "tasks_dir": ".pasagent/tasks",
            "audit_file": ".pasagent/orchestration.jsonl",
            "trigger_state_file": ".pasagent/triggers.json",
            "sessions_dir": ".pasagent/sessions",
            "subagents": {
                "researcher": {"description": "研究子智能体", "max_steps": 3},
            },
            "workflows": {
                "brief": {
                    "description": "简短工作流",
                    "nodes": [
                        {"id": "step1", "type": "agent", "prompt": "总结：{{input}}"}
                    ],
                    "output": "{{nodes.step1.answer}}",
                }
            },
            "triggers": [],
        }
        config_path = self.root / "hub_orch.json"
        config_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        runtime2 = HubRuntime(HubConfig.load(config_path))
        self.addCleanup(runtime2.close)
        handler = HubMCPHandler(runtime2)
        session = runtime2.chat_sessions.create(title="MCP 会话")
        session_read = _exchange(
            handler,
            {
                "jsonrpc": "2.0",
                "id": 30,
                "method": "resources/read",
                "params": {"uri": f"hub://sessions/{session['id']}"},
            },
        )
        session_data = json.loads(session_read["result"]["contents"][0]["text"])
        self.assertEqual(session_data["title"], "MCP 会话")

        workflow_prompt = _exchange(
            handler,
            {
                "jsonrpc": "2.0",
                "id": 31,
                "method": "prompts/get",
                "params": {
                    "name": "hub_workflow_run",
                    "arguments": {"workflow": "brief", "input": "今天进展"},
                },
            },
        )
        workflow_text = workflow_prompt["result"]["messages"][0]["content"]["text"]
        self.assertIn("brief", workflow_text)
        self.assertIn("今天进展", workflow_text)

        subagent_prompt = _exchange(
            handler,
            {
                "jsonrpc": "2.0",
                "id": 32,
                "method": "prompts/get",
                "params": {
                    "name": "hub_subagent_task",
                    "arguments": {"prompt": "整理资料", "agent": "researcher"},
                },
            },
        )
        subagent_text = subagent_prompt["result"]["messages"][0]["content"]["text"]
        self.assertIn("researcher", subagent_text)
        self.assertIn("整理资料", subagent_text)

        bad_agent = _exchange(
            handler,
            {
                "jsonrpc": "2.0",
                "id": 33,
                "method": "prompts/get",
                "params": {
                    "name": "hub_subagent_task",
                    "arguments": {"prompt": "x", "agent": "missing"},
                },
            },
        )
        self.assertEqual(bad_agent["error"]["code"], -32602)

        bad_workflow = _exchange(
            handler,
            {
                "jsonrpc": "2.0",
                "id": 34,
                "method": "prompts/get",
                "params": {
                    "name": "hub_workflow_run",
                    "arguments": {"workflow": "missing"},
                },
            },
        )
        self.assertEqual(bad_workflow["error"]["code"], -32602)

    def test_handler_parse_and_invalid_request_errors(self):
        handler = HubMCPHandler(self.runtime)
        parsed = handler.handle_json_line("{not json")
        self.assertEqual(parsed["error"]["code"], -32700)
        self.assertIsNone(parsed["id"])
        invalid = handler.handle(["batch"])
        self.assertEqual(invalid["error"]["code"], -32600)
        missing_method = handler.handle({"jsonrpc": "2.0", "id": 1})
        self.assertEqual(missing_method["error"]["code"], -32600)

    # ------------------------------------------------------------ stdio loop
    def test_stdio_serve_multiple_messages_and_blank_lines(self):
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "calculate", "arguments": {"expression": "2+2"}},
            },
        ]
        stdin = io.StringIO("\n" + "\n".join(json.dumps(m) for m in messages) + "\n\n")
        stdout = io.StringIO()
        code = serve_stdio(self.runtime, input_stream=stdin, output_stream=stdout)
        self.assertEqual(code, 0)
        lines = [line for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 3)
        responses = [json.loads(line) for line in lines]
        self.assertEqual([item["id"] for item in responses], [1, 2, 3])
        self.assertIn("tools", responses[1]["result"])
        self.assertFalse(responses[2]["result"]["isError"])

    def test_cli_mcp_server_subprocess_end_to_end(self):
        messages = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": PROTOCOL_VERSION},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "calculate", "arguments": {"expression": "sqrt(81)"}},
            },
        ]
        payload = "\n".join(json.dumps(item) for item in messages) + "\n"
        proc = subprocess.run(
            [
                sys.executable,
                str(SRC / "pasagent_hub.py"),
                "--config",
                str(self.config_path),
                "--mcp-server",
            ],
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 3, proc.stdout + proc.stderr)
        responses = [json.loads(line) for line in lines]
        self.assertEqual(responses[0]["result"]["serverInfo"]["name"], "pasagent-hub")
        names = {tool["name"] for tool in responses[1]["result"]["tools"]}
        self.assertIn("calculate", names)
        self.assertFalse(responses[2]["result"]["isError"])
        self.assertIn("9", json.dumps(responses[2]["result"]["structuredContent"]))

        # Parse errors still use JSON-RPC framing on stdout.
        bad = subprocess.run(
            [
                sys.executable,
                str(SRC / "pasagent_hub.py"),
                "--config",
                str(self.config_path),
                "--mcp-server",
            ],
            input="{bad json}\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(bad.returncode, 0, bad.stderr)
        parsed = json.loads(bad.stdout.strip().splitlines()[0])
        self.assertEqual(parsed["error"]["code"], -32700)

    # ---------------------------------------------- dispatch_mcp auth/roles
    def test_dispatch_mcp_auth_and_roles(self):
        app = HubServerApp(self.config_path, host="127.0.0.1", port=0)
        self.addCleanup(app.close)
        init_body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        status, payload = app.dispatch_mcp(init_body, token=None)
        self.assertEqual(status, 401)
        self.assertEqual(payload["error"]["code"], -32001)

        list_body = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        status, payload = app.dispatch_mcp(list_body, token=VIEWER_TOKEN)
        self.assertEqual(status, 200)
        self.assertIn("tools", payload["result"])

        call_body = {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "calculate", "arguments": {"expression": "1+1"}},
        }
        status, payload = app.dispatch_mcp(call_body, token=VIEWER_TOKEN)
        self.assertEqual(status, 403)
        self.assertIn("error", payload)

        status, payload = app.dispatch_mcp(
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            token=VIEWER_TOKEN,
        )
        self.assertEqual(status, 202)
        self.assertIsNone(payload)

        status, payload = app.dispatch_mcp(list_body, token=OPERATOR_TOKEN)
        self.assertEqual(status, 200)
        self.assertIn("tools", payload["result"])
        status, payload = app.dispatch_mcp(call_body, token=OPERATOR_TOKEN)
        self.assertEqual(status, 200)
        self.assertFalse(payload["result"]["isError"])
        self.assertTrue(payload["result"]["structuredContent"]["ok"])

    # ------------------------------------------- HTTP /mcp real round trip
    def test_http_mcp_endpoint_with_bearer_client_and_http_rejections(self):
        app = HubServerApp(self.config_path, host="127.0.0.1", port=0)
        httpd = create_http_server(app, host="127.0.0.1", port=0, quiet=True)
        thread = threading.Thread(
            target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()

        def stop():
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)
            app.close()

        self.addCleanup(stop)
        host, port = httpd.server_address[0], httpd.server_address[1]
        base = f"http://{host}:{port}"
        mcp_url = base + "/mcp"

        client = HttpMCPClient(
            mcp_url,
            headers={"Authorization": f"Bearer {OPERATOR_TOKEN}"},
            timeout_s=10,
        )
        init = client.initialize()
        self.assertEqual(init["protocolVersion"], PROTOCOL_VERSION)
        tools = client.list_tools()
        self.assertIn("calculate", {tool["name"] for tool in tools})
        called = client.call_tool("calculate", {"expression": "10*10"})
        self.assertFalse(called["isError"])
        self.assertIn("100", json.dumps(called["structuredContent"]))

        viewer_client = HttpMCPClient(
            mcp_url,
            headers={"Authorization": f"Bearer {VIEWER_TOKEN}"},
            timeout_s=10,
        )
        viewer_client.initialize()
        viewer_tools = viewer_client.list_tools()
        self.assertTrue(any(tool["name"] == "calculate" for tool in viewer_tools))
        with self.assertRaises(MCPHttpError) as ctx:
            viewer_client.call_tool("calculate", {"expression": "1+1"})
        self.assertIn("403", str(ctx.exception))

        no_auth_client = HttpMCPClient(mcp_url, timeout_s=10)
        with self.assertRaises(MCPHttpError) as ctx:
            no_auth_client.initialize()
        self.assertIn("401", str(ctx.exception))

        # Raw HTTP checks: GET rejected with 405, notification returns 202.
        with self.assertRaises(urllib.error.HTTPError) as get_ctx:
            urllib.request.urlopen(mcp_url, timeout=10)
        self.assertEqual(get_ctx.exception.code, 405)
        self.assertEqual(get_ctx.exception.headers.get("Allow"), "POST")
        get_ctx.exception.close()

        notify_body = json.dumps(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}
        ).encode("utf-8")
        request = urllib.request.Request(
            mcp_url,
            data=notify_body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {OPERATOR_TOKEN}",
            },
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            self.assertEqual(response.status, 202)
            self.assertEqual(response.read(), b"")

        # Parse errors get JSON-RPC error frames from the HTTP endpoint.
        bad_request = urllib.request.Request(
            mcp_url,
            data=b"{broken",
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {OPERATOR_TOKEN}",
            },
        )
        with self.assertRaises(urllib.error.HTTPError) as bad_ctx:
            urllib.request.urlopen(bad_request, timeout=10)
        self.assertEqual(bad_ctx.exception.code, 400)
        body = json.loads(bad_ctx.exception.read().decode("utf-8"))
        bad_ctx.exception.close()
        self.assertEqual(body["error"]["code"], -32700)

    def test_http_mcp_no_auth_loopback_mode(self):
        app = HubServerApp(self.config_path, host="127.0.0.1", port=0, no_auth=True)
        httpd = create_http_server(app, host="127.0.0.1", port=0, quiet=True)
        thread = threading.Thread(
            target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()

        def stop():
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)
            app.close()

        self.addCleanup(stop)
        host, port = httpd.server_address[0], httpd.server_address[1]
        client = HttpMCPClient(f"http://{host}:{port}/mcp", timeout_s=10)
        client.initialize()
        called = client.call_tool("calculate", {"expression": "7-3"})
        self.assertFalse(called["isError"])
        self.assertIn("4", json.dumps(called["structuredContent"]))


if __name__ == "__main__":
    unittest.main()