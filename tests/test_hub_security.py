#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 3 security and reliability tests for the pasAgent hub."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from hub_checkpoint import CheckpointError, CheckpointStore  # noqa: E402
from hub_config import HubConfig, HubConfigError
from hub_execution import build_isolated_env
from hub_policy import PermissionPolicy
from hub_runtime import HubRuntime
from hub_secrets import SecretError, SecretResolver
from agent_tools import ToolRegistry, ToolSpec, register_builtin_tools
import pasagent_hub


def _spec(name, risk="read", requires_approval=False):
    return ToolSpec(
        name=name,
        description=name,
        parameters={"type": "object", "properties": {}},
        handler=lambda args: {"ok": True},
        risk=risk,
        requires_approval=requires_approval,
    )


class HubSecurityTests(unittest.TestCase):
    def test_outside_write_default_deny_and_second_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            outside_dir = root / "outside"
            workspace.mkdir()
            outside_dir.mkdir()
            outside_file = outside_dir / "note.txt"
            arguments = {"path": str(outside_file), "content": "hello"}

            default_policy = PermissionPolicy("standard", workspace=workspace)
            denied = default_policy.authorize_tool(
                _spec("write_text_file", "write"), arguments
            )
            self.assertFalse(denied.allowed)
            self.assertIn("工作区外写入默认拒绝", denied.reason)

            enabled_policy = PermissionPolicy(
                "standard", workspace=workspace, allow_outside_workspace=True
            )
            no_callback = enabled_policy.authorize_tool(
                _spec("write_text_file", "write"), arguments
            )
            self.assertFalse(no_callback.allowed)
            self.assertIn("二次确认", no_callback.reason)

            calls = []

            def deny_callback(tool, risk, args):
                calls.append((tool, risk, args.get("path")))
                return False

            rejected = PermissionPolicy(
                "standard",
                workspace=workspace,
                allow_outside_workspace=True,
                approval_callback=deny_callback,
            ).authorize_tool(_spec("write_text_file", "write"), arguments)
            self.assertFalse(rejected.allowed)
            self.assertEqual(calls, [("write_text_file", "write", str(outside_file))])

            approved = PermissionPolicy(
                "standard",
                workspace=workspace,
                allow_outside_workspace=True,
                approval_callback=lambda tool, risk, args: True,
            ).authorize_tool(_spec("write_text_file", "write"), arguments)
            self.assertTrue(approved.allowed)
            self.assertIn("二次确认", approved.reason)

    def test_outside_write_handler_requires_policy_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            workspace.mkdir()
            outside_file = root / "outside.txt"

            denied_config = HubConfig({
                "version": 1,
                "workspace": str(workspace),
                "sources": {"builtin": {"enabled": True, "allow_write": True}},
            }, path=root / "pasagent.hub.json")
            denied_runtime = HubRuntime(
                denied_config,
                approval_callback=lambda tool, risk, args: True,
            )
            try:
                denied_result = denied_runtime.registry.call(
                    "write_text_file",
                    {"path": str(outside_file), "content": "blocked"},
                    policy=denied_runtime.policy,
                )
                self.assertFalse(denied_result["ok"])
                self.assertFalse(outside_file.exists())
            finally:
                denied_runtime.close()

            allowed_config = HubConfig({
                "version": 1,
                "workspace": str(workspace),
                "sources": {"builtin": {"enabled": True, "allow_write": True}},
                "security": {"allow_outside_workspace": True},
            }, path=root / "pasagent.hub.json")
            allowed_runtime = HubRuntime(
                allowed_config,
                approval_callback=lambda tool, risk, args: True,
            )
            try:
                result = allowed_runtime.registry.call(
                    "write_text_file",
                    {"path": str(outside_file), "content": "allowed"},
                    policy=allowed_runtime.policy,
                )
                self.assertTrue(result["ok"])
                self.assertEqual(outside_file.read_text(encoding="utf-8"), "allowed")
                self.assertTrue(result.get("checkpoint_id"))
                rollback = allowed_runtime.checkpoints.rollback(result["checkpoint_id"])
                self.assertTrue(rollback["removed_created"])
                self.assertFalse(outside_file.exists())
            finally:
                allowed_runtime.close()

    def test_command_allowlist_and_shell_metachar_guard(self):
        policy = PermissionPolicy(
            "standard",
            command_mode="allowlist",
            command_allowlist=["echo"],
            approval_callback=lambda tool, risk, args: True,
        )
        spec = _spec("run_command", "execute", requires_approval=True)
        allowed = policy.authorize_tool(spec, {"command": "echo hello"})
        self.assertTrue(allowed.allowed)
        self.assertEqual(policy.describe()["command_mode"], "allowlist")

        not_listed = policy.authorize_tool(spec, {"command": "python -c 1"})
        self.assertFalse(not_listed.allowed)
        self.assertIn("不在白名单", not_listed.reason)

        chained = policy.authorize_tool(spec, {"command": "echo hi && echo bye"})
        self.assertFalse(chained.allowed)
        self.assertIn("元字符", chained.reason)

        redirected = policy.authorize_tool(spec, {"command": "echo hi > out.txt"})
        self.assertFalse(redirected.allowed)
        self.assertIn("元字符", redirected.reason)

        empty = PermissionPolicy("trusted", command_mode="allowlist", command_allowlist=[])
        blocked = empty.authorize_tool(spec, {"command": "echo hello"})
        self.assertFalse(blocked.allowed)
        self.assertIn("白名单为空", blocked.reason)

        dangerous = PermissionPolicy(
            "trusted", command_mode="allowlist", command_allowlist=["rm", "remove-item"]
        )
        blocked_danger = dangerous.authorize_tool(spec, {"command": "rm -rf /tmp/x"})
        self.assertFalse(blocked_danger.allowed)
        self.assertIn("高危", blocked_danger.reason)

    def test_fine_grained_approval_rules(self):
        rules = [
            {"tool": "read_text_file", "path_glob": "*.env", "action": "deny"},
            {"tool": "write_text_file", "path_prefix": "docs/", "action": "deny"},
            {"tool": "run_python", "action": "allow"},
            {"tool": "run_command", "command_glob": "git push*", "action": "ask"},
        ]

        def callback(tool, risk, args):
            return args.get("command") == "git push origin main"

        policy = PermissionPolicy("trusted", approval_rules=rules, approval_callback=callback)
        secret_read = policy.authorize_tool(
            _spec("read_text_file", "read"), {"path": ".env"}
        )
        self.assertFalse(secret_read.allowed)
        self.assertIn("细粒度审批规则", secret_read.reason)
        docs_write = policy.authorize_tool(
            _spec("write_text_file", "write"), {"path": "docs/spec.md", "content": "x"}
        )
        self.assertFalse(docs_write.allowed)
        python_run = policy.authorize_tool(
            _spec("run_python", "execute", requires_approval=True),
            {"code": "print(1)"},
        )
        self.assertTrue(python_run.allowed)
        push_ok = policy.authorize_tool(
            _spec("run_command", "execute", requires_approval=True),
            {"command": "git push origin main"},
        )
        self.assertTrue(push_ok.allowed)
        push_denied = policy.authorize_tool(
            _spec("run_command", "execute", requires_approval=True),
            {"command": "git push upstream dev"},
        )
        self.assertFalse(push_denied.allowed)

        standard_no_callback = PermissionPolicy(
            "standard",
            approval_rules=[{"tool": "run_python", "action": "allow"}],
        )
        self.assertTrue(standard_no_callback.authorize_tool(
            _spec("run_python", "execute", requires_approval=True),
            {"code": "print(1)"},
        ).allowed)

        with self.assertRaises(ValueError):
            PermissionPolicy("standard", approval_rules=[{"tool": "x", "action": "maybe"}])

    def test_secret_references_and_manifest_redaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            workspace.mkdir()
            secret_file = root / "token.txt"
            secret_file.write_text("\nsk-file-secret\n", encoding="utf-8")
            env_secret = "sk-env-secret-123"
            resolver = SecretResolver(
                base_dir=root,
                environ={"PASAGENT_TEST_KEY": env_secret},
            )
            self.assertEqual(resolver.resolve("env:PASAGENT_TEST_KEY"), env_secret)
            self.assertEqual(resolver.resolve(f"file:{secret_file}"), "sk-file-secret")
            self.assertEqual(resolver.describe("env:PASAGENT_TEST_KEY"), "env:PASAGENT_TEST_KEY")
            self.assertEqual(resolver.describe("plain-secret"), "<inline>")
            with self.assertRaises(SecretError):
                resolver.resolve("env:PASAGENT_MISSING_KEY")
            with self.assertRaises(SecretError):
                resolver.resolve(f"file:{root / 'missing.txt'}")

            config = HubConfig({
                "version": 1,
                "workspace": str(workspace),
                "agent": {
                    "provider": "deepseek",
                    "api_key": "env:PASAGENT_TEST_KEY",
                },
                "sources": {"builtin": {"enabled": True}},
                "security": {
                    "secrets": {"allow_env": True, "allow_file": True},
                    "execution": {"env": {"CHILD_VISIBLE": "env:PASAGENT_TEST_KEY"}},
                    "checkpoints": {"enabled": True, "max_entries": 5},
                },
            }, path=root / "pasagent.hub.json")
            manifest = config.manifest(PermissionPolicy("standard", **config.policy_kwargs()))
            manifest_text = json.dumps(manifest, ensure_ascii=False)
            self.assertEqual(manifest["model"]["api_key_ref"], "env:PASAGENT_TEST_KEY")
            self.assertNotIn(env_secret, manifest_text)
            self.assertTrue(manifest["context"]["checkpoints_enabled"])
            self.assertTrue(manifest["context"]["execution_isolation"])

            inline_config = HubConfig({
                "version": 1,
                "workspace": str(workspace),
                "agent": {"api_key": "literal-secret-value"},
            }, path=root / "pasagent.hub.json")
            inline_manifest = inline_config.manifest()
            self.assertEqual(inline_manifest["model"]["api_key_ref"], "<inline>")
            self.assertNotIn("literal-secret-value", json.dumps(inline_manifest))

            with mock.patch.dict(os.environ, {"PASAGENT_TEST_KEY": env_secret}, clear=False):
                runtime = HubRuntime(config)
                try:
                    agent = runtime.build_agent()
                    self.assertEqual(agent.config.api_key, env_secret)
                    resolved = runtime._resolve_server_secrets({
                        "id": "demo",
                        "headers": {"Authorization": "env:PASAGENT_TEST_KEY"},
                        "env": {"API_TOKEN": "env:PASAGENT_TEST_KEY"},
                    })
                    self.assertEqual(resolved["headers"]["Authorization"], env_secret)
                    self.assertEqual(resolved["env"]["API_TOKEN"], env_secret)
                finally:
                    runtime.close()

    def test_checkpoint_store_and_registry_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            workspace.mkdir()
            store = CheckpointStore(
                workspace / ".pasagent" / "checkpoints",
                workspace=workspace,
                max_entries=10,
            )
            registry = ToolRegistry(checkpoint_store=store)
            register_builtin_tools(registry, workspace, allow_write=True)
            policy = PermissionPolicy("standard", workspace=workspace)

            created = registry.call(
                "write_text_file",
                {"path": "new.txt", "content": "v1"},
                policy=policy,
            )
            self.assertTrue(created["ok"])
            self.assertTrue((workspace / "new.txt").exists())
            self.assertTrue(created.get("checkpoint_id"))
            rollback_created = store.rollback(created["checkpoint_id"])
            self.assertTrue(rollback_created["removed_created"])
            self.assertFalse((workspace / "new.txt").exists())

            (workspace / "existing.txt").write_text("old", encoding="utf-8")
            updated = registry.call(
                "write_text_file",
                {"path": "existing.txt", "content": "new"},
                policy=policy,
            )
            self.assertTrue(updated["ok"])
            self.assertEqual((workspace / "existing.txt").read_text(encoding="utf-8"), "new")
            rollback_updated = store.rollback(updated["checkpoint_id"])
            self.assertTrue(rollback_updated["restored_existing"])
            self.assertEqual((workspace / "existing.txt").read_text(encoding="utf-8"), "old")

            entries = store.list()
            self.assertGreaterEqual(len(entries), 2)
            self.assertTrue(all(entry.get("id") for entry in entries))
            with self.assertRaises(CheckpointError):
                store.rollback("../escape")

    def test_checkpoint_auto_restores_on_handler_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            store = CheckpointStore(workspace / ".pasagent" / "checkpoints", workspace=workspace)
            registry = ToolRegistry(checkpoint_store=store)
            (workspace / "safe.txt").write_text("safe", encoding="utf-8")

            def broken_writer(args):
                target = workspace / args["path"]
                target.write_text("broken", encoding="utf-8")
                raise RuntimeError("simulated write failure")

            registry.register(ToolSpec(
                name="write_text_file",
                description="test write",
                parameters={"type": "object", "properties": {}},
                handler=broken_writer,
                risk="write",
            ))
            result = registry.call(
                "write_text_file",
                {"path": "safe.txt", "content": "broken"},
                policy=PermissionPolicy("standard", workspace=workspace),
            )
            self.assertFalse(result["ok"])
            self.assertTrue(result.get("checkpoint_id"))
            self.assertEqual((workspace / "safe.txt").read_text(encoding="utf-8"), "safe")
            meta = store.get(result["checkpoint_id"])
            self.assertEqual(meta["status"], "rolled_back")

    def test_isolated_execution_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            base_env = {
                "PATH": os.environ.get("PATH", ""),
                "HOME": os.environ.get("HOME", ""),
                "USERPROFILE": os.environ.get("USERPROFILE", ""),
                "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
                "SUPER_SECRET_TOKEN": "must-not-leak",
            }
            child_env = build_isolated_env(
                extra={"PASAGENT_VISIBLE": "yes"},
                base_env=base_env,
            )
            self.assertEqual(child_env.get("PASAGENT_VISIBLE"), "yes")
            self.assertNotIn("SUPER_SECRET_TOKEN", child_env)

            registry = ToolRegistry()
            register_builtin_tools(
                registry,
                workspace,
                allow_python=True,
                allow_shell=True,
                isolated_execution=True,
                execution_env=child_env,
            )
            py_result = registry.call("run_python", {
                "code": (
                    "import os;"
                    "print(os.environ.get('PASAGENT_VISIBLE',''));"
                    "print(os.environ.get('SUPER_SECRET_TOKEN',''))"
                )
            })
            self.assertTrue(py_result["ok"])
            lines = py_result["stdout"].splitlines()
            self.assertEqual(lines[0], "yes")
            self.assertEqual(lines[1] if len(lines) > 1 else "", "")

            cmd_result = registry.call(
                "run_command",
                {"command": f'"{sys.executable}" -c "print(123)"'},
            )
            self.assertTrue(cmd_result["ok"], cmd_result)
            self.assertIn("123", cmd_result["stdout"])

            chained = registry.call(
                "run_command",
                {"command": "echo hi && echo bye"},
            )
            self.assertFalse(chained["ok"])
            self.assertIn("元字符", chained["error"])

    def test_config_security_validation_manifest_and_cli_checkpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            workspace.mkdir()
            with self.assertRaises(HubConfigError):
                HubConfig({
                    "version": 1,
                    "workspace": str(workspace),
                    "security": {"command_mode": "unknown"},
                }, path=root / "bad.json")
            with self.assertRaises(HubConfigError):
                HubConfig({
                    "version": 1,
                    "workspace": str(workspace),
                    "security": {"approval_rules": [{"tool": "x", "action": "maybe"}]},
                }, path=root / "bad.json")

            config_path = root / "pasagent.hub.json"
            config_data = {
                "version": 1,
                "workspace": "workspace",
                "agent": {"permission_mode": "standard"},
                "sources": {
                    "builtin": {
                        "enabled": True,
                        "allow_write": True,
                        "allow_python": False,
                        "allow_shell": False,
                    }
                },
                "security": {
                    "command_mode": "allowlist",
                    "command_allowlist": ["echo"],
                    "allow_outside_workspace": False,
                    "approval_rules": [
                        {"tool": "write_text_file", "path_prefix": "docs/", "action": "allow"}
                    ],
                    "execution": {"isolation": True},
                    "checkpoints": {"enabled": True, "max_entries": 5},
                },
            }
            config_path.write_text(json.dumps(config_data, ensure_ascii=False), encoding="utf-8")
            config = HubConfig.load(config_path)
            report = config.check()
            self.assertTrue(report["ok"])
            runtime = HubRuntime(config)
            try:
                manifest = runtime.manifest()
                permission = manifest["permission"]
                self.assertEqual(permission["command_mode"], "allowlist")
                self.assertEqual(permission["command_allowlist"], ["echo"])
                self.assertTrue(permission["approval_rules"])
                health = runtime.health()
                self.assertEqual(health["security"]["command_mode"], "allowlist")
                self.assertTrue(health["checkpoints"]["enabled"])

                written = runtime.registry.call(
                    "write_text_file",
                    {"path": "cli.txt", "content": "checkpoint me"},
                    policy=runtime.policy,
                )
                self.assertTrue(written["ok"])
                checkpoint_id = written["checkpoint_id"]
            finally:
                runtime.close()

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = pasagent_hub.main(["--config", str(config_path), "--checkpoints"])
            self.assertEqual(code, 0)
            listed = json.loads(out.getvalue())
            self.assertEqual(listed["count"], 1)
            self.assertEqual(listed["checkpoints"][0]["id"], checkpoint_id)

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = pasagent_hub.main([
                    "--config", str(config_path), "--rollback", checkpoint_id
                ])
            self.assertEqual(code, 0)
            rolled = json.loads(out.getvalue())
            self.assertTrue(rolled["ok"])
            self.assertFalse((workspace / "cli.txt").exists())


if __name__ == "__main__":
    unittest.main()