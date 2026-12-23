# -*- coding: utf-8 -*-
"""Phase 5 tests: deployment config, token auth, HTTP API, Web assets, TUI."""

import contextlib
import io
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

from hub_auth import AuthError, HubAuthManager  # noqa: E402
from hub_config import HubConfig, HubConfigError  # noqa: E402
from hub_secrets import SecretResolver  # noqa: E402
from hub_server import (  # noqa: E402
    HubServerApp,
    HubServerError,
    create_http_server,
    main as server_main,
)
from hub_tui import HubTUI, main as tui_main  # noqa: E402


VIEWER_TOKEN = "test-viewer-access"
OPERATOR_TOKEN = "test-operator-access"
ADMIN_TOKEN = "test-admin-access"
TEAM_B_TOKEN = "test-team-b-access"


class FakeTextClient:
    def __init__(self, prefix="fake"):
        self.prefix = prefix

    def stream_chat(self, model, messages, **kwargs):
        text = ""
        for message in reversed(messages):
            if message.get("role") != "user":
                continue
            content = message.get("content")
            if isinstance(content, list):
                text = "".join(
                    str(part.get("text") or "")
                    for part in content
                    if isinstance(part, dict)
                )
            else:
                text = str(content or "")
            break
        yield {"type": "content", "text": f"{self.prefix}:{text}"}


def write_hub_config(
    path,
    workspace,
    *,
    deployment=None,
    workflows=None,
    triggers=None,
    subagents=None,
    checkpoints=False,
):
    data = {
        "version": 1,
        "workspace": str(workspace),
        "agent": {"provider": "local", "model": "fake", "max_steps": 5},
        "security": {
            "allow_outside_workspace": False,
            "checkpoints": {"enabled": checkpoints, "dir": ".pasagent/checkpoints"},
        },
        "orchestration": {
            "enabled": True,
            "max_parallel_tasks": 2,
            "max_parallel_nodes": 2,
            "tasks_dir": ".pasagent/tasks",
            "audit_file": ".pasagent/orchestration.jsonl",
            "trigger_state_file": ".pasagent/triggers.json",
            "subagents": subagents or {
                "researcher": {
                    "description": "测试研究子智能体",
                    "max_steps": 3,
                    "tools": ["read_text_file"],
                }
            },
            "workflows": workflows or {
                "echo": {
                    "description": "测试用单节点工作流",
                    "nodes": [
                        {
                            "id": "answer",
                            "type": "agent",
                            "agent": "researcher",
                            "prompt": "回答：{{input}}",
                        }
                    ],
                    "output": "{{nodes.answer.answer}}",
                }
            },
            "triggers": triggers or [],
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
                {"token": "env:PASAGENT_TEST_VIEWER_TOKEN", "user": "viewer",
                 "role": "viewer", "tenant": "default"},
                {"token": "env:PASAGENT_TEST_OPERATOR_TOKEN", "user": "operator",
                 "role": "operator", "tenant": "default"},
                {"token": "env:PASAGENT_TEST_ADMIN_TOKEN", "user": "admin",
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


class Phase5DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir(parents=True, exist_ok=True)
        self._old_env = {}
        for key, value in {
            "PASAGENT_TEST_VIEWER_TOKEN": VIEWER_TOKEN,
            "PASAGENT_TEST_OPERATOR_TOKEN": OPERATOR_TOKEN,
            "PASAGENT_TEST_ADMIN_TOKEN": ADMIN_TOKEN,
            "PASAGENT_TEST_TEAM_B_TOKEN": TEAM_B_TOKEN,
        }.items():
            self._old_env[key] = os.environ.get(key)
            os.environ[key] = value

    def tearDown(self):
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    # ------------------------------------------------------------- auth/config
    def test_auth_manager_roles_tokens_and_public_summary(self):
        config_path = write_hub_config(
            self.root / "hub.json", self.workspace, deployment=tokens_config()
        )
        config = HubConfig.load(config_path)
        self.assertEqual(config.deployment_auth_enabled, True)
        self.assertEqual(config.deployment["tokens"], 3)
        self.assertEqual(config.deployment["roles"], ["admin", "operator", "viewer"])
        manifest = config.manifest()
        self.assertEqual(manifest["deployment"]["token_count"], 3)
        self.assertNotIn(VIEWER_TOKEN, json.dumps(manifest, ensure_ascii=False))
        self.assertNotIn("env:PASAGENT_TEST_VIEWER_TOKEN", json.dumps(manifest, ensure_ascii=False))

        manager = HubAuthManager(
            config.deployment_tokens,
            resolver=config.build_secret_resolver(),
            enabled=True,
        )
        principal = manager.authenticate(VIEWER_TOKEN)
        self.assertEqual((principal.user, principal.role, principal.tenant), ("viewer", "viewer", "default"))
        self.assertFalse(principal.anonymous)
        with self.assertRaises(AuthError) as missing:
            manager.authenticate(None)
        self.assertEqual(missing.exception.status, 401)
        with self.assertRaises(AuthError) as wrong:
            manager.authenticate("not-a-valid-token")
        self.assertEqual(wrong.exception.status, 401)
        HubAuthManager.require(principal, "viewer")
        with self.assertRaises(AuthError) as forbidden:
            HubAuthManager.require(principal, "admin")
        self.assertEqual(forbidden.exception.status, 403)

        anonymous = HubAuthManager([], resolver=config.build_secret_resolver(), enabled=False)
        anon_principal = anonymous.authenticate("")
        self.assertTrue(anon_principal.anonymous)
        self.assertEqual(anon_principal.role, "admin")

        summary = manager.public_summary()
        self.assertEqual(summary["token_count"], 3)
        self.assertNotIn(VIEWER_TOKEN, json.dumps(summary, ensure_ascii=False))

    def test_deployment_config_validation_and_check(self):
        bad_port = write_hub_config(
            self.root / "bad_port.json", self.workspace,
            deployment={"port": 70000},
        )
        with self.assertRaises(HubConfigError):
            HubConfig.load(bad_port)

        bad_role = write_hub_config(
            self.root / "bad_role.json", self.workspace,
            deployment={"auth": {"tokens": [
                {"token": "env:PASAGENT_TEST_VIEWER_TOKEN", "role": "root"}
            ]}},
        )
        with self.assertRaises(HubConfigError):
            HubConfig.load(bad_role)

        unknown_tenant = write_hub_config(
            self.root / "bad_tenant.json", self.workspace,
            deployment={"auth": {"tokens": [
                {"token": "env:PASAGENT_TEST_VIEWER_TOKEN", "role": "viewer", "tenant": "ghost"}
            ]}},
        )
        with self.assertRaises(HubConfigError):
            HubConfig.load(unknown_tenant)

        no_tokens = write_hub_config(
            self.root / "no_tokens.json", self.workspace,
            deployment={"host": "127.0.0.1", "auth": {"enabled": True, "tokens": []}},
        )
        report = HubConfig.load(no_tokens).check()
        self.assertTrue(report["ok"])
        self.assertTrue(any("未配置启用中的 token" in item for item in report["warnings"]))
        self.assertEqual(report["deployment_auth_enabled"], True)
        self.assertEqual(report["deployment_tenants"], ["default"])

        exposed = write_hub_config(
            self.root / "exposed.json", self.workspace,
            deployment={"host": "0.0.0.0", "auth": {"enabled": False}},
        )
        exposed_report = HubConfig.load(exposed).check()
        self.assertFalse(exposed_report["ok"])
        self.assertTrue(any("非回环地址部署必须启用" in item for item in exposed_report["issues"]))

        network = write_hub_config(
            self.root / "network.json", self.workspace,
            deployment={"host": "0.0.0.0", "auth": {"enabled": True, "tokens": [
                {"token": "env:PASAGENT_TEST_ADMIN_TOKEN", "role": "admin"}
            ]}},
        )
        network_report = HubConfig.load(network).check()
        self.assertTrue(network_report["ok"])
        self.assertTrue(any("回环地址" in item for item in network_report["warnings"]))

        example = ROOT / "pasagent.hub.example.json"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = server_main(["--config", str(example), "--check"])
        self.assertEqual(code, 0, out.getvalue())
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["deployment_manifest"]["token_count"], 3)
        self.assertEqual(payload["deployment_manifest"]["roles"], ["admin", "operator", "viewer"])

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = tui_main(["--config", str(write_hub_config(
                self.root / "tui_ok.json", self.workspace,
                deployment={"host": "127.0.0.1", "auth": {"enabled": True, "tokens": [
                    {"token": "env:PASAGENT_TEST_ADMIN_TOKEN", "role": "admin"}
                ]}},
            )), "--once", "--no-color"])
        self.assertEqual(code, 0)
        self.assertIn("pasAgent Hub TUI", out.getvalue())

    # ----------------------------------------------------------------- http api
    def _http(self, method, path, body=None, token=None, raw_body=None, headers=None):
        url = self.base_url + path
        data = None
        req_headers = {"Accept": "application/json"}
        if raw_body is not None:
            data = raw_body if isinstance(raw_body, bytes) else raw_body.encode("utf-8")
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
        if data is not None:
            req_headers["Content-Type"] = "application/json"
        if token:
            req_headers["Authorization"] = "Bearer " + token
        if headers:
            req_headers.update(headers)
        request = urllib.request.Request(url, data=data, method=method, headers=req_headers)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return HttpResult(response.status, dict(response.headers), response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return HttpResult(exc.code, dict(exc.headers), exc.read().decode("utf-8"))
            finally:
                exc.close()

    def _start_server(self, config_path):
        app = HubServerApp(config_path, host="127.0.0.1", port=0)
        for runtime in app.runtimes.values():
            runtime.client = FakeTextClient()
        httpd = create_http_server(app, host="127.0.0.1", port=0, quiet=True)
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        self.addCleanup(self._stop_server, httpd, thread, app)
        host, port = httpd.server_address[0], httpd.server_address[1]
        self.base_url = f"http://{host}:{port}"
        return app, httpd

    @staticmethod
    def _stop_server(httpd, thread, app):
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
        app.close()

    def test_http_api_roles_chat_tasks_workflows_triggers_and_assets(self):
        config_path = write_hub_config(
            self.root / "hub.json",
            self.workspace,
            deployment=tokens_config(),
            checkpoints=True,
            triggers=[
                {
                    "id": "build_done",
                    "type": "event",
                    "enabled": True,
                    "event": "build.done",
                    "action": {"prompt": "处理事件 {{event}}: {{payload}}"},
                },
                {
                    "id": "once_due",
                    "type": "once",
                    "enabled": True,
                    "run_at": "2026-01-01T00:00:00Z",
                    "action": {"prompt": "一次性任务 {{trigger_id}}"},
                },
            ],
        )
        app, _ = self._start_server(config_path)

        # Public health + static console assets
        healthz = self._http("GET", "/healthz")
        self.assertEqual(healthz.status, 200)
        self.assertEqual(healthz.json()["service"], "pasagent-hub")
        index = self._http("GET", "/")
        self.assertEqual(index.status, 200)
        self.assertIn("pasAgent Hub", index.body)
        self.assertIn('<script src="/static/app.js"></script>', index.body)
        self.assertIn("default-src 'self'", index.headers.get("content-security-policy", ""))
        self.assertEqual(index.headers.get("x-frame-options"), "DENY")
        self.assertEqual(index.headers.get("x-content-type-options"), "nosniff")
        app_js = self._http("GET", "/static/app.js")
        self.assertEqual(app_js.status, 200)
        self.assertIn("connect", app_js.body)
        styles = self._http("GET", "/static/styles.css")
        self.assertEqual(styles.status, 200)
        self.assertIn("--accent", styles.body)
        icon = self._http("GET", "/static/favicon.svg")
        self.assertEqual(icon.status, 200)
        missing_asset = self._http("GET", "/static/unknown.js")
        self.assertEqual(missing_asset.status, 404)

        # Authentication boundary
        self.assertEqual(self._http("GET", "/api/whoami").status, 401)
        whoami = self._http("GET", "/api/whoami", token=OPERATOR_TOKEN)
        self.assertEqual(whoami.status, 200)
        whoami_data = whoami.json()
        self.assertEqual(whoami_data["user"], "operator")
        self.assertEqual(whoami_data["role"], "operator")
        self.assertEqual(whoami_data["tenant"], "default")
        self.assertTrue(whoami_data["auth_enabled"])
        self.assertEqual(whoami_data["tenants"], ["default"])
        self.assertNotIn(OPERATOR_TOKEN, whoami.body)

        # Header alias X-Hub-Token is accepted
        alias = self._http("GET", "/api/health", headers={"X-Hub-Token": VIEWER_TOKEN})
        self.assertEqual(alias.status, 200)
        health = alias.json()
        self.assertTrue(health["ok"])
        self.assertIn("orchestration", health)

        # Viewer can read, cannot mutate
        self.assertEqual(self._http("GET", "/api/tasks", token=VIEWER_TOKEN).status, 200)
        viewer_post = self._http("POST", "/api/tasks", {"prompt": "hi"}, token=VIEWER_TOKEN)
        self.assertEqual(viewer_post.status, 403)
        self.assertEqual(self._http("GET", "/api/checkpoints", token=VIEWER_TOKEN).status, 403)

        # Operator: chat, tasks, workflow, triggers, events, checkpoints
        chat = self._http("POST", "/api/chat", {"message": "你好世界"}, token=OPERATOR_TOKEN)
        self.assertEqual(chat.status, 200, chat.body)
        chat_data = chat.json()
        self.assertEqual(chat_data["task"]["status"], "succeeded")
        self.assertIn("你好世界", chat_data["task"]["result"]["answer"])
        chat_task_id = chat_data["task_id"]

        background = self._http(
            "POST",
            "/api/tasks",
            {"prompt": "后台任务", "agent": "researcher", "name": "bg"},
            token=OPERATOR_TOKEN,
        )
        self.assertEqual(background.status, 200, background.body)
        bg_data = background.json()
        self.assertTrue(bg_data["ok"])
        self.assertIn("task_id", bg_data)

        listed = self._http("GET", "/api/tasks?limit=10", token=OPERATOR_TOKEN)
        self.assertEqual(listed.status, 200)
        tasks = listed.json()["tasks"]
        self.assertTrue(any(task["id"] == chat_task_id for task in tasks))
        detail = self._http("GET", f"/api/tasks/{chat_task_id}", token=OPERATOR_TOKEN)
        self.assertEqual(detail.status, 200)
        self.assertEqual(detail.json()["status"], "succeeded")
        missing_task = self._http("GET", "/api/tasks/no-such-task", token=OPERATOR_TOKEN)
        self.assertEqual(missing_task.status, 404)
        missing_cancel = self._http("POST", "/api/tasks/no-such-task/cancel", {}, token=OPERATOR_TOKEN)
        self.assertEqual(missing_cancel.status, 404)

        workflows = self._http("GET", "/api/workflows", token=OPERATOR_TOKEN).json()["workflows"]
        self.assertIn("echo", workflows)
        self.assertEqual(workflows["echo"]["nodes"][0]["agent"], "researcher")
        wf = self._http(
            "POST",
            "/api/workflows/echo/run",
            {"input": "工作流输入", "wait": True},
            token=OPERATOR_TOKEN,
        )
        self.assertEqual(wf.status, 200, wf.body)
        self.assertEqual(wf.json()["task"]["status"], "succeeded")
        self.assertIn("工作流输入", wf.json()["task"]["result"]["answer"])
        bad_wf = self._http("POST", "/api/workflows/missing/run", {"input": "x"}, token=OPERATOR_TOKEN)
        self.assertEqual(bad_wf.status, 404)

        subagents = self._http("GET", "/api/subagents", token=OPERATOR_TOKEN).json()["subagents"]
        self.assertIn("researcher", subagents)
        tools = self._http("GET", "/api/tools", token=OPERATOR_TOKEN).json()["tools"]
        self.assertTrue(any("name" in item for item in tools))
        manifest = self._http("GET", "/api/manifest", token=OPERATOR_TOKEN).json()
        self.assertEqual(manifest["hub_version"], "0.10.0")
        self.assertEqual(manifest["deployment"]["token_count"], 3)

        triggers = self._http("GET", "/api/triggers", token=OPERATOR_TOKEN).json()["triggers"]
        self.assertEqual({item["id"] for item in triggers}, {"build_done", "once_due"})
        run_due = self._http("POST", "/api/triggers/run-due", {}, token=OPERATOR_TOKEN)
        self.assertEqual(run_due.status, 200)
        self.assertTrue(run_due.json()["ok"])
        self.assertEqual(len(run_due.json()["results"]), 1)
        event = self._http(
            "POST",
            "/api/events",
            {"event": "build.done", "payload": {"n": 7}},
            token=OPERATOR_TOKEN,
        )
        self.assertEqual(event.status, 200, event.body)
        self.assertEqual(len(event.json()["results"]), 1)

        checkpoints = self._http("GET", "/api/checkpoints", token=OPERATOR_TOKEN)
        self.assertEqual(checkpoints.status, 200)
        self.assertTrue(checkpoints.json()["enabled"])
        self.assertEqual(checkpoints.json()["count"], 0)
        rollback_forbidden = self._http(
            "POST", "/api/checkpoints/rollback", {"checkpoint_id": "missing"}, token=OPERATOR_TOKEN
        )
        self.assertEqual(rollback_forbidden.status, 403)

        # Admin-only endpoints
        reload_forbidden = self._http("POST", "/api/reload", {}, token=OPERATOR_TOKEN)
        self.assertEqual(reload_forbidden.status, 403)
        reloaded = self._http("POST", "/api/reload", {}, token=ADMIN_TOKEN)
        self.assertEqual(reloaded.status, 200, reloaded.body)
        self.assertTrue(reloaded.json()["ok"])
        missing_rollback = self._http(
            "POST", "/api/checkpoints/rollback", {"checkpoint_id": "missing"}, token=ADMIN_TOKEN
        )
        self.assertEqual(missing_rollback.status, 400)

        # Malformed JSON and unknown routes
        malformed = self._http("POST", "/api/chat", raw_body="{not-json", token=OPERATOR_TOKEN)
        self.assertEqual(malformed.status, 400)
        unknown = self._http("GET", "/api/nope", token=OPERATOR_TOKEN)
        self.assertEqual(unknown.status, 404)

    def test_no_auth_loopback_and_startup_guards(self):
        config_no_tokens = write_hub_config(
            self.root / "no_auth.json",
            self.workspace,
            deployment={"host": "127.0.0.1", "port": 19200, "auth": {"enabled": True, "tokens": []}},
        )
        with self.assertRaises(HubServerError):
            HubServerApp(config_no_tokens, host="127.0.0.1", port=0)

        app = HubServerApp(config_no_tokens, no_auth=True, host="127.0.0.1", port=0)
        try:
            status, payload = app.dispatch_api("GET", "/api/whoami", token=None)
            self.assertEqual(status, 200)
            self.assertEqual(payload["role"], "admin")
            self.assertTrue(payload["anonymous"])
            self.assertFalse(payload["auth_enabled"])
        finally:
            app.close()

        with self.assertRaises(HubServerError):
            HubServerApp(config_no_tokens, no_auth=True, host="0.0.0.0", port=0)

        exposed_config = write_hub_config(
            self.root / "exposed_server.json",
            self.workspace,
            deployment={"host": "0.0.0.0", "port": 19200, "auth": {"enabled": False}},
        )
        with self.assertRaises(HubServerError):
            HubServerApp(exposed_config, host="0.0.0.0", port=0)

    def test_multi_tenant_runtime_and_task_isolation(self):
        workspace_b = self.root / "workspace_b"
        workspace_b.mkdir(parents=True, exist_ok=True)
        tenant_b_config = write_hub_config(
            self.root / "tenant_b.json",
            workspace_b,
            deployment={"host": "127.0.0.1", "auth": {"enabled": True, "tokens": []}},
        )
        main_config = write_hub_config(
            self.root / "main.json",
            self.workspace,
            deployment={
                "host": "127.0.0.1",
                "auth": {"enabled": True, "tokens": [
                    {"token": "env:PASAGENT_TEST_ADMIN_TOKEN", "user": "admin",
                     "role": "admin", "tenant": "default"},
                    {"token": "env:PASAGENT_TEST_TEAM_B_TOKEN", "user": "team-b-operator",
                     "role": "operator", "tenant": "team-b"},
                ]},
                "tenants": {"team-b": str(tenant_b_config)},
            },
        )
        app = HubServerApp(main_config)
        try:
            for runtime in app.runtimes.values():
                runtime.client = FakeTextClient()
            self.assertEqual(app.deployment_summary()["tenants"], ["default", "team-b"])
            self.assertEqual(set(app.runtimes.keys()), {"default", "team-b"})

            status, whoami = app.dispatch_api("GET", "/api/whoami", token=TEAM_B_TOKEN)
            self.assertEqual(status, 200)
            self.assertEqual(whoami["tenant"], "team-b")
            self.assertEqual(whoami["tenants"], ["default", "team-b"])

            status, manifest_b = app.dispatch_api("GET", "/api/manifest", token=TEAM_B_TOKEN)
            self.assertEqual(status, 200)
            self.assertEqual(Path(manifest_b["workspace"]).resolve(), workspace_b.resolve())

            status, created = app.dispatch_api(
                "POST", "/api/tasks", {"prompt": "租户B任务", "wait": True}, token=TEAM_B_TOKEN
            )
            self.assertEqual(status, 200, created)
            task_id = created["task_id"]
            self.assertEqual(created["task"]["status"], "succeeded")
            self.assertTrue((workspace_b / ".pasagent" / "tasks" / f"{task_id}.json").exists())
            self.assertFalse((self.workspace / ".pasagent" / "tasks" / f"{task_id}.json").exists())

            status, list_default = app.dispatch_api("GET", "/api/tasks", token=ADMIN_TOKEN)
            self.assertEqual(status, 200)
            self.assertEqual([t["id"] for t in list_default["tasks"]], [])
            status, list_b = app.dispatch_api("GET", "/api/tasks", token=TEAM_B_TOKEN)
            self.assertEqual(status, 200)
            self.assertEqual([t["id"] for t in list_b["tasks"]], [task_id])
        finally:
            app.close()

    # --------------------------------------------------------------------- TUI
    def test_tui_dashboard_chat_tasks_workflow_triggers_reload(self):
        config_path = write_hub_config(
            self.root / "tui.json",
            self.workspace,
            deployment={"host": "127.0.0.1", "auth": {"enabled": True, "tokens": [
                {"token": "env:PASAGENT_TEST_ADMIN_TOKEN", "role": "admin"}
            ]}},
            triggers=[{
                "id": "event_t",
                "type": "event",
                "enabled": True,
                "event": "build.done",
                "action": {"prompt": "TUI事件 {{event}} {{payload}}"},
            }],
        )
        tui = HubTUI(config_path, color=False)
        try:
            tui.runtime.client = FakeTextClient()
            dashboard = tui.render_dashboard()
            self.assertIn("pasAgent Hub TUI", dashboard)
            self.assertIn("工作区", dashboard)
            self.assertIn("连接器", dashboard)
            self.assertIn("工具数", dashboard)

            self.assertIn("chat", tui.handle_command("help"))
            chat_out = tui.handle_command("chat @researcher TUI你好")
            self.assertIn("完成", chat_out)
            self.assertIn("TUI你好", chat_out)
            self.assertIsNotNone(tui.last_task_id)

            submit_out = tui.handle_command("submit @researcher 后台TUI任务")
            self.assertIn("任务已提交", submit_out)
            bg_id = tui.last_task_id
            finished = tui.runtime.orchestrator.wait_task(bg_id, timeout=5)
            self.assertEqual(finished["status"], "succeeded")
            detail = tui.handle_command(f"task {bg_id}")
            self.assertIn(bg_id, detail)
            self.assertIn("原始结果", detail)

            tasks_out = tui.handle_command("tasks")
            self.assertIn("任务列表", tasks_out)
            self.assertIn(bg_id, tasks_out)
            filtered = tui.handle_command("tasks succeeded")
            self.assertIn(bg_id, filtered)
            self.assertEqual(tui.handle_command("tasks running").count(bg_id), 0)

            workflows_out = tui.handle_command("workflows")
            self.assertIn("echo", workflows_out)
            wf_out = tui.handle_command("workflow echo TUI工作流输入")
            self.assertIn("完成", wf_out)
            self.assertIn("TUI工作流输入", wf_out)
            self.assertIn("错误", tui.handle_command("workflow nope input"))

            triggers_out = tui.handle_command("triggers")
            self.assertIn("event_t", triggers_out)
            event_out = tui.handle_command('event build.done {"n": 1}')
            self.assertIn("succeeded", event_out)
            self.assertIn("没有命中的触发器", tui.handle_command("event unknown.event"))
            self.assertIn("错误", tui.handle_command("event build.done {bad"))

            checkpoints_out = tui.handle_command("checkpoints")
            self.assertIn("检查点", checkpoints_out)
            reload_out = tui.handle_command("reload")
            self.assertIn("已重载", reload_out)
            self.assertIn("未知命令", tui.handle_command("frobnicate"))
            self.assertIn("错误", tui.handle_command("task"))
            self.assertEqual(tui.handle_command("quit"), "__QUIT__")
            self.assertEqual(tui.handle_command(""), "")

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = tui_main(["--config", str(config_path), "--command", "dashboard", "--no-color"])
            self.assertEqual(code, 0)
            self.assertIn("pasAgent Hub TUI", out.getvalue())

            # CLI TUI main in-process for --command uses a fresh runtime; dashboard needs no model.
        finally:
            tui.close()

        bad_config = self.root / "broken.json"
        bad_config.write_text("{broken", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(tui_main(["--config", str(bad_config), "--once"]), 2)
            self.assertEqual(server_main(["--config", str(bad_config), "--check"]), 2)


if __name__ == "__main__":
    unittest.main()