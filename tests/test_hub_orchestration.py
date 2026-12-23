# -*- coding: utf-8 -*-
import contextlib
import io
import json
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from agent_tools import ToolRegistry, ToolSpec  # noqa: E402
from hub_config import HubConfig, HubConfigError  # noqa: E402
from hub_orchestrator import (  # noqa: E402
    OrchestrationError,
    Orchestrator,
    WorkflowError,
    validate_workflow,
)
from hub_policy import PermissionPolicy  # noqa: E402
from hub_runtime import HubRuntime  # noqa: E402
from hub_triggers import TriggerError, TriggerManager, validate_triggers  # noqa: E402
from pasagent_hub import main as hub_main  # noqa: E402


class FakeAgent:
    def __init__(self, name, env):
        self.name = name
        self.env = env

    def close(self):
        self.env["closed"] = self.env.get("closed", 0) + 1

    def run_turn(self, prompt, cancel_event=None):
        self.env.setdefault("agent_calls", []).append({"agent": self.name, "prompt": prompt})
        if self.env.get("block") and "BLOCK" in prompt:
            if cancel_event is not None:
                cancel_event.wait(timeout=5)
            return {
                "ok": False,
                "answer": "",
                "error": "任务已取消" if cancel_event is not None and cancel_event.is_set() else "blocked",
                "steps": 1,
                "tool_calls": [],
            }
        if prompt.startswith("FAIL_ONCE"):
            with self.env["lock"]:
                counts = self.env.setdefault("always_fail_counts", {})
                counts[prompt] = counts.get(prompt, 0) + 1
                if counts[prompt] == 1:
                    return {
                        "ok": False,
                        "answer": "",
                        "error": "first attempt failed",
                        "steps": 1,
                        "tool_calls": [],
                    }
        if prompt.startswith("PAR") and self.env.get("barrier") is not None:
            try:
                self.env["barrier"].wait(timeout=2)
            except threading.BrokenBarrierError:
                return {
                    "ok": False,
                    "answer": "",
                    "error": "parallel barrier broken",
                    "steps": 1,
                    "tool_calls": [],
                }
        time.sleep(0.01)
        return {
            "ok": True,
            "answer": f"{self.name}|{prompt}",
            "error": "",
            "steps": 1,
            "tool_calls": [],
        }


def make_factory(env):
    def factory(name):
        return FakeAgent(name, env)
    return factory


class OrchestrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp.name)
        self.registry = ToolRegistry()
        self.registry.register(ToolSpec(
            name="echo_tool",
            description="echo",
            parameters={"type": "object", "properties": {"text": {"type": "string"}}},
            handler=lambda args: {"ok": True, "echo": args.get("text", "")},
            source="test",
            risk="read",
        ))
        self.env = {"lock": threading.Lock()}

    def tearDown(self):
        self.tmp.cleanup()

    def make_orchestrator(self, **kwargs):
        defaults = dict(
            agent_factory=make_factory(self.env),
            tool_registry=self.registry,
            subagents={
                "researcher": {
                    "description": "test researcher",
                    "profile": "general",
                    "tools": ["echo_tool"],
                }
            },
            workflows={},
            max_parallel_tasks=4,
            max_parallel_nodes=2,
        )
        defaults.update(kwargs)
        return Orchestrator(self.workspace, **defaults)

    def test_task_persistence_wait_and_audit(self):
        orch = self.make_orchestrator()
        task = orch.submit_agent("hello", "请处理这段文本", agent="researcher", wait=True)
        self.assertEqual(task["status"], "succeeded")
        self.assertEqual(task["attempts"], 1)
        self.assertIn("researcher|请处理这段文本", task["result"]["answer"])
        self.assertEqual(orch.get_task(task["id"])["status"], "succeeded")
        listed = orch.list_tasks(limit=10)
        self.assertEqual(listed[0]["id"], task["id"])
        self.assertEqual(listed[0]["result"]["ok"], True)
        self.assertTrue((self.workspace / ".pasagent" / "tasks" / f"{task['id']}.json").exists())
        audit_lines = (self.workspace / ".pasagent" / "orchestration.jsonl").read_text(
            encoding="utf-8"
        ).splitlines()
        events = [json.loads(line)["event"] for line in audit_lines]
        self.assertIn("task_created", events)
        self.assertIn("task_started", events)
        self.assertIn("task_finished", events)
        self.assertGreaterEqual(self.env.get("closed", 0), 1)
        with self.assertRaises(OrchestrationError):
            orch.submit_agent("bad", "hello", agent="missing")
        with self.assertRaises(OrchestrationError):
            orch.submit_agent("empty", "   ")

    def test_background_cancel_and_resume_agent_task(self):
        self.env["block"] = True
        orch = self.make_orchestrator()
        task = orch.submit_agent("blocked", "BLOCK now", wait=False)
        deadline = time.time() + 3
        while time.time() < deadline:
            current = orch.get_task(task["id"])
            if current["status"] == "running":
                break
            time.sleep(0.02)
        cancel_result = orch.cancel_task(task["id"])
        self.assertTrue(cancel_result["ok"])
        finished = orch.wait_task(task["id"], timeout=5)
        self.assertEqual(finished["status"], "cancelled")
        self.assertTrue(finished["cancel_requested"])
        second_cancel = orch.cancel_task(task["id"])
        self.assertFalse(second_cancel["ok"])
        self.assertTrue(second_cancel["already_finished"])

        # Failed agent task resumes as a new attempt.
        self.env["block"] = False
        failing = orch.submit_agent("fail_once", "FAIL_ONCE prompt", wait=True)
        self.assertEqual(failing["status"], "failed")
        resumed = orch.resume_task(failing["id"], wait=True)
        self.assertEqual(resumed["status"], "succeeded")
        self.assertEqual(resumed["attempts"], 2)
        self.assertTrue(resumed["result"]["ok"])
        with self.assertRaises(OrchestrationError):
            orch.resume_task(failing["id"], wait=True)

    def test_workflow_parallel_dag_templates_and_tool_node(self):
        barrier = threading.Barrier(2)
        self.env["barrier"] = barrier
        workflows = {
            "dag": {
                "nodes": [
                    {"id": "a", "type": "agent", "prompt": "PAR-A {{input}}"},
                    {"id": "b", "type": "agent", "agent": "researcher", "prompt": "PAR-B {{input}}"},
                    {"id": "c", "type": "agent", "depends_on": ["a", "b"],
                     "prompt": "合并 {{nodes.a.answer}} || {{nodes.b.answer}}"},
                    {"id": "d", "type": "tool", "tool": "echo_tool", "depends_on": ["c"],
                     "arguments": {"text": "{{nodes.c.answer}}"}},
                ],
                "output": "RESULT:{{nodes.d.result.echo}}",
            }
        }
        orch = self.make_orchestrator(workflows=workflows)
        started = time.time()
        task = orch.run_workflow("dag", "主题X", wait=True)
        elapsed = time.time() - started
        self.assertEqual(task["status"], "succeeded", task.get("error"))
        self.assertLess(elapsed, 1.8)
        self.assertIn("RESULT:default|合并", task["result"]["answer"])
        self.assertIn("researcher|PAR-B 主题X", task["result"]["answer"])
        nodes = task["metadata"]["nodes"]
        for node_id in ("a", "b", "c", "d"):
            self.assertEqual(nodes[node_id]["status"], "succeeded")
        self.assertEqual(nodes["d"]["result"]["echo"], nodes["c"]["answer"])

    def test_workflow_failure_and_resume_skips_succeeded_nodes(self):
        workflows = {
            "retry": {
                "nodes": [
                    {"id": "first", "type": "agent", "prompt": "STEP-ONE {{input}}"},
                    {"id": "second", "type": "agent", "depends_on": ["first"],
                     "prompt": "FAIL_ONCE {{nodes.first.answer}}"},
                    {"id": "third", "type": "agent", "depends_on": ["second"],
                     "prompt": "STEP-THREE {{nodes.second.answer}}"},
                ],
                "output": "{{nodes.third.answer}}",
            }
        }
        orch = self.make_orchestrator(workflows=workflows)
        failed = orch.run_workflow("retry", "X", wait=True)
        self.assertEqual(failed["status"], "failed")
        self.assertIn("second", failed["error"])
        self.assertEqual(failed["metadata"]["nodes"]["first"]["status"], "succeeded")
        self.assertEqual(failed["metadata"]["nodes"]["second"]["status"], "failed")
        self.assertNotIn("third", failed["metadata"]["nodes"])
        first_calls_before = sum(
            1 for call in self.env["agent_calls"] if call["prompt"] == "STEP-ONE X"
        )
        resumed = orch.resume_task(failed["id"], wait=True)
        self.assertEqual(resumed["status"], "succeeded", resumed.get("error"))
        self.assertEqual(resumed["attempts"], 2)
        self.assertIn("STEP-THREE", resumed["result"]["answer"])
        first_calls_after = sum(
            1 for call in self.env["agent_calls"] if call["prompt"] == "STEP-ONE X"
        )
        self.assertEqual(first_calls_after, first_calls_before)
        self.assertEqual(
            sum(1 for call in self.env["agent_calls"] if call["prompt"].startswith("FAIL_ONCE")),
            2,
        )

    def test_workflow_cancel_and_resume(self):
        workflows = {
            "cancelme": {
                "nodes": [
                    {"id": "blocker", "type": "agent", "prompt": "BLOCK-WORKFLOW"},
                    {"id": "after", "type": "agent", "depends_on": ["blocker"],
                     "prompt": "AFTER {{nodes.blocker.answer}}"},
                ],
            }
        }
        self.env["block"] = True
        orch = self.make_orchestrator(workflows=workflows)
        task = orch.run_workflow("cancelme", wait=False)
        deadline = time.time() + 3
        while time.time() < deadline:
            if orch.get_task(task["id"])["status"] == "running":
                if self.env.get("agent_calls"):
                    break
            time.sleep(0.02)
        orch.cancel_task(task["id"])
        cancelled = orch.wait_task(task["id"], timeout=5)
        self.assertEqual(cancelled["status"], "cancelled")
        self.env["block"] = False
        resumed = orch.resume_task(task["id"], wait=True)
        self.assertEqual(resumed["status"], "succeeded", resumed.get("error"))
        self.assertIn("AFTER default|BLOCK-WORKFLOW", resumed["result"]["answer"])

    def test_workflow_validation_and_config_errors(self):
        with self.assertRaises(WorkflowError):
            validate_workflow("cycle", {
                "nodes": [
                    {"id": "a", "depends_on": ["b"], "prompt": "x"},
                    {"id": "b", "depends_on": ["a"], "prompt": "y"},
                ]
            })
        with self.assertRaises(WorkflowError):
            validate_workflow("missing_dep", {
                "nodes": [{"id": "a", "depends_on": ["nope"], "prompt": "x"}]
            })
        with self.assertRaises(WorkflowError):
            validate_workflow("dup", {
                "nodes": [{"id": "a", "prompt": "x"}, {"id": "a", "prompt": "y"}]
            })
        with self.assertRaises(WorkflowError):
            validate_workflow("bad_tool", {"nodes": [{"id": "a", "type": "tool"}]})

        base_config = {
            "version": 1,
            "workspace": str(self.workspace),
            "agent": {"provider": "local", "model": ""},
        }
        bad_workflow = dict(base_config)
        bad_workflow["orchestration"] = {
            "workflows": {"bad": {"nodes": [{"id": "a", "prompt": "x", "depends_on": ["a"]}]}}
        }
        with self.assertRaises(HubConfigError):
            HubConfig(bad_workflow, path=self.workspace / "hub.json")
        bad_trigger = dict(base_config)
        bad_trigger["orchestration"] = {
            "triggers": [{
                "id": "t1", "type": "interval", "enabled": True,
                "every_seconds": 0, "action": {"prompt": "x"},
            }]
        }
        with self.assertRaises(HubConfigError):
            HubConfig(bad_trigger, path=self.workspace / "hub.json")
        bad_ref = dict(base_config)
        bad_ref["orchestration"] = {
            "triggers": [{
                "id": "t1", "type": "event", "enabled": True, "event": "x",
                "action": {"workflow": "unknown"},
            }]
        }
        with self.assertRaises(HubConfigError):
            HubConfig(bad_ref, path=self.workspace / "hub.json")

    def test_triggers_interval_once_event_and_persistence(self):
        orch = self.make_orchestrator()
        state_file = self.workspace / ".pasagent" / "triggers.json"
        triggers = [
            {
                "id": "interval1", "type": "interval", "enabled": True,
                "every_seconds": 60, "action": {"prompt": "interval {{now}}"},
            },
            {
                "id": "disabled1", "type": "interval", "enabled": False,
                "every_seconds": 1, "action": {"prompt": "should not run"},
            },
            {
                "id": "once1", "type": "once", "enabled": True,
                "run_at": "2026-01-01T00:00:00Z",
                "action": {"prompt": "once {{trigger_id}}"},
            },
            {
                "id": "event1", "type": "event", "enabled": True,
                "event": "build.done",
                "action": {"prompt": "event {{event}} payload={{payload}}"},
            },
        ]
        manager = TriggerManager(orch, triggers, state_file)
        now = datetime(2026, 1, 2, 0, 0, 0, tzinfo=timezone.utc)
        results = manager.run_due(now=now, wait=True)
        self.assertEqual(len(results), 2)
        self.assertTrue(all(item["status"] == "succeeded" for item in results))
        answers = sorted(item["result"]["answer"] for item in results)
        self.assertTrue(any("interval " in answer for answer in answers))
        self.assertTrue(any("once once1" in answer for answer in answers))

        again = manager.run_due(now=now, wait=True)
        self.assertEqual(again, [])
        later = manager.run_due(now=now + timedelta(seconds=61), wait=True)
        self.assertEqual(len(later), 1)
        self.assertEqual(later[0]["status"], "succeeded")

        event_results = manager.emit_event("build.done", {"n": 1}, wait=True)
        self.assertEqual(len(event_results), 1)
        self.assertEqual(event_results[0]["status"], "succeeded")
        self.assertIn("event build.done", event_results[0]["result"]["answer"])
        self.assertIn('"n": 1', event_results[0]["result"]["answer"])
        self.assertEqual(manager.emit_event("other.event", wait=True), [])

        listed = {item["id"]: item for item in manager.list_triggers()}
        self.assertEqual(listed["interval1"]["state"]["run_count"], 2)
        self.assertEqual(listed["once1"]["state"]["run_count"], 1)
        self.assertEqual(listed["event1"]["state"]["run_count"], 1)
        saved = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["interval1"]["run_count"], 2)
        reloaded = TriggerManager(orch, triggers, state_file)
        self.assertEqual(
            {item["id"]: item["state"].get("run_count") for item in reloaded.list_triggers() if item["state"]},
            {"interval1": 2, "once1": 1, "event1": 1},
        )
        with self.assertRaises(TriggerError):
            validate_triggers([
                {"id": "x", "type": "interval", "every_seconds": 1, "action": {"prompt": "a"}},
                {"id": "x", "type": "event", "event": "e", "action": {"prompt": "b"}},
            ])
        with self.assertRaises(TriggerError):
            TriggerManager(orch, [{
                "id": "bad", "type": "event", "event": "e",
                "action": {"workflow": "nope"},
            }], state_file)

    def test_orchestration_tools_and_policy_gate(self):
        orch = self.make_orchestrator(workflows={
            "wf": {"nodes": [{"id": "a", "prompt": "TOOL {{input}}"}]}
        })
        orch.register_tools(self.registry)
        names = self.registry.names()
        for expected in (
            "spawn_subagent", "run_workflow", "list_orchestration_tasks",
            "get_orchestration_task", "cancel_orchestration_task",
            "resume_orchestration_task", "list_subagents", "list_workflows",
        ):
            self.assertIn(expected, names)
        listed = self.registry.call("list_workflows", {})
        self.assertIn("wf", listed)
        self.assertEqual(self.registry.call("list_subagents", {})["researcher"]["description"], "test researcher")

        deny_policy = PermissionPolicy(
            "standard",
            workspace=self.workspace,
            audit_file=self.workspace / "audit.jsonl",
            approval_callback=None,
        )
        blocked = self.registry.call(
            "spawn_subagent", {"prompt": "hello", "wait": True}, policy=deny_policy
        )
        self.assertFalse(blocked["ok"])
        self.assertIn("permission_action", blocked)

        allow_policy = PermissionPolicy(
            "standard",
            workspace=self.workspace,
            audit_file=self.workspace / "audit.jsonl",
            approval_callback=lambda tool, risk, args: True,
        )
        allowed = self.registry.call(
            "spawn_subagent", {"prompt": "hello", "wait": True}, policy=allow_policy
        )
        self.assertEqual(allowed["status"], "succeeded")
        workflow_result = self.registry.call(
            "run_workflow", {"workflow": "wf", "input": "Q", "wait": True}, policy=allow_policy
        )
        self.assertEqual(workflow_result["status"], "succeeded")
        self.assertIn("TOOL Q", workflow_result["result"]["answer"])

    def test_trigger_scheduler_start_stop(self):
        orch = self.make_orchestrator()
        triggers = [{
            "id": "sched", "type": "interval", "enabled": True,
            "every_seconds": 3600, "action": {"prompt": "scheduled run"},
        }]
        manager = TriggerManager(
            orch, triggers, self.workspace / ".pasagent" / "sched_triggers.json",
            poll_interval=0.05,
        )
        self.assertTrue(manager.start_scheduler(interval=0.05))
        deadline = time.time() + 3
        fired = False
        while time.time() < deadline:
            tasks = orch.list_tasks(limit=10)
            if any(task.get("status") == "succeeded" for task in tasks):
                fired = True
                break
            time.sleep(0.05)
        manager.stop_scheduler()
        self.assertTrue(fired)

    def test_hub_runtime_and_cli_orchestration_integration(self):
        class TextClient:
            def stream_chat(self, model, messages, **kwargs):
                yield {"type": "content", "text": "ok from fake model"}

        config_data = {
            "version": 1,
            "workspace": str(self.workspace),
            "agent": {"provider": "local", "model": "fake", "max_steps": 5},
            "orchestration": {
                "enabled": True,
                "max_parallel_tasks": 2,
                "max_parallel_nodes": 2,
                "subagents": {
                    "reader": {
                        "description": "只读读取子智能体",
                        "max_steps": 3,
                        "parallel_tool_calls": True,
                        "tools": ["read_text_file"],
                    }
                },
                "workflows": {
                    "echo": {
                        "description": "单节点集成工作流",
                        "nodes": [
                            {"id": "answer", "type": "agent", "agent": "reader",
                             "prompt": "回答：{{input}}"}
                        ],
                        "output": "{{nodes.answer.answer}}",
                    }
                },
                "triggers": [],
            },
            "sources": {"builtin": {"enabled": True}, "mcp_servers": []},
        }
        config_path = self.workspace / "hub.json"
        config_path.write_text(json.dumps(config_data, ensure_ascii=False), encoding="utf-8")
        config = HubConfig.load(config_path)
        runtime = HubRuntime(config, client=TextClient())
        try:
            self.assertIsNotNone(runtime.orchestrator)
            self.assertIn("spawn_subagent", runtime.registry.names())
            self.assertIn("emit_hub_event", runtime.registry.names())
            child = runtime.build_child_agent("reader")
            self.assertEqual(child.config.max_steps, 3)
            self.assertTrue(child.config.parallel_tool_calls)
            self.assertEqual(set(child.registry.names()), {"read_text_file"})
            health = runtime.health()
            self.assertTrue(health["orchestration"]["enabled"])
            self.assertIn("echo", health["orchestration"]["workflows"])
            task = runtime.orchestrator.run_workflow("echo", "你好", wait=True)
            self.assertEqual(task["status"], "succeeded", task.get("error"))
            self.assertEqual(task["result"]["answer"], "ok from fake model")
        finally:
            runtime.close()

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = hub_main(["--config", str(config_path), "--workflows"])
        self.assertEqual(code, 0)
        self.assertIn("echo", out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = hub_main(["--config", str(config_path), "--list-tasks"])
        self.assertEqual(code, 0)
        self.assertIn(task["id"], out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = hub_main(["--config", str(config_path), "--manifest"])
        self.assertEqual(code, 0)
        manifest = json.loads(out.getvalue())
        self.assertEqual(manifest["orchestration"]["workflows"], ["echo"])
        self.assertEqual(manifest["orchestration"]["subagents"], ["reader"])


if __name__ == "__main__":
    unittest.main()