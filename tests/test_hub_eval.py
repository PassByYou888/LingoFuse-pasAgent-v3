# -*- coding: utf-8 -*-
"""Phase 6 tests: trace replay, metrics, benchmarks, gates, compat matrix."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from hub_config import HubConfig, HubConfigError  # noqa: E402
from hub_eval import (  # noqa: E402
    EvalError,
    build_compat_matrix,
    build_metrics,
    compare_baseline,
    estimate_cost,
    evaluate_gate,
    normalize_usage,
    read_trace,
    replay_task,
    run_benchmark,
)  # noqa: E402
from hub_runtime import HubRuntime  # noqa: E402
from hub_server import HubServerApp  # noqa: E402
from hub_tui import HubTUI  # noqa: E402
from pasagent_hub import main as hub_main  # noqa: E402


class FakeUsageClient:
    """Deterministic chat client that emits content plus token usage."""

    def __init__(self, prompt_tokens=100, completion_tokens=50):
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.calls = 0

    def stream_chat(self, model, messages, **kwargs):
        self.calls += 1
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
        if "FAIL" in text:
            raise RuntimeError("simulated model failure")
        yield {"type": "content", "text": f"fake:{text}"}
        yield {
            "type": "usage",
            "usage": {
                "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens,
                "total_tokens": self.prompt_tokens + self.completion_tokens,
            },
        }


def write_eval_config(
    path,
    workspace,
    *,
    evaluation=None,
    workflows=None,
):
    data = {
        "version": 1,
        "workspace": str(workspace),
        "agent": {
            "provider": "local",
            "model": "fake-model",
            "max_steps": 5,
        },
        "security": {
            "allow_outside_workspace": False,
            "checkpoints": {"enabled": False},
        },
        "orchestration": {
            "enabled": True,
            "tasks_dir": ".pasagent/tasks",
            "audit_file": ".pasagent/orchestration.jsonl",
            "trigger_state_file": ".pasagent/triggers.json",
            "workflows": workflows or {
                "echo": {
                    "description": "测试用两步工作流",
                    "nodes": [
                        {
                            "id": "first",
                            "type": "agent",
                            "prompt": "A {{input}}",
                        },
                        {
                            "id": "second",
                            "type": "agent",
                            "depends_on": ["first"],
                            "prompt": "B {{nodes.first.answer}}",
                        },
                    ],
                    "output": "{{nodes.second.answer}}",
                }
            },
            "triggers": [],
        },
        "evaluation": evaluation or {
            "enabled": True,
            "trace_file": ".pasagent/traces.jsonl",
            "report_dir": ".pasagent/reports",
            "benchmark_file": "benchmarks/smoke.json",
            "pricing": {
                "default": {
                    "prompt_per_1k": 0.001,
                    "completion_per_1k": 0.002,
                }
            },
            "gate": {
                "min_success_rate": 1.0,
                "max_failures": 0,
                "max_avg_duration_ms": 60000,
                "max_cost_usd": 1.0,
                "no_regressions": True,
            },
        },
        "sources": {
            "builtin": {"enabled": True},
            "lingofuse": {"enabled": False},
            "mcp_servers": [],
        },
    }
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


class Phase6EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir(parents=True, exist_ok=True)
        (self.workspace / "sample.txt").write_text("hello\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def _runtime(self, client=None):
        config_path = write_eval_config(self.root / "hub.json", self.workspace)
        config = HubConfig.load(config_path)
        runtime = HubRuntime(config, client=client or FakeUsageClient())
        self.addCleanup(runtime.close)
        return config_path, config, runtime

    # --------------------------------------------------------------- config
    def test_evaluation_config_validation_and_manifest(self):
        config_path = write_eval_config(self.root / "hub.json", self.workspace)
        config = HubConfig.load(config_path)
        self.assertTrue(config.evaluation_enabled)
        self.assertEqual(config.evaluation_pricing["default"]["prompt_per_1k"], 0.001)
        self.assertEqual(config.evaluation_gate["max_failures"], 0)
        manifest = config.manifest()
        self.assertEqual(manifest["hub_version"], "0.10.0")
        self.assertIn("evaluation", manifest)
        self.assertEqual(manifest["evaluation"]["trace_file"], str(config.evaluation_trace_file))
        self.assertIn("gate", manifest["evaluation"])
        check = config.check()
        self.assertTrue(check["ok"])
        self.assertTrue(check["evaluation_enabled"])
        self.assertEqual(check["benchmark_file"], str(config.evaluation_benchmark_file))

        bad_gate = self.root / "bad_gate.json"
        write_eval_config(
            bad_gate,
            self.workspace,
            evaluation={"gate": {"min_success_rate": 1.5}},
        )
        with self.assertRaises(HubConfigError):
            HubConfig.load(bad_gate)

        bad_price = self.root / "bad_price.json"
        write_eval_config(
            bad_price,
            self.workspace,
            evaluation={"pricing": {"default": {"prompt_per_1k": "not-a-number"}}},
        )
        with self.assertRaises(HubConfigError):
            HubConfig.load(bad_price)

        with self.assertRaises(HubConfigError):
            HubConfig.load(write_eval_config(
                self.root / "bad_eval.json",
                self.workspace,
                evaluation={"pricing": {"default": 3}},
            ))

    # ---------------------------------------------------- usage, trace, replay
    def test_agent_usage_trace_and_replay(self):
        config_path, config, runtime = self._runtime()
        task = runtime.orchestrator.submit_agent(
            name="usage-agent",
            prompt="hello usage",
            wait=True,
        )
        self.assertEqual(task["status"], "succeeded")
        result = task["result"]
        self.assertEqual(result["answer"], "fake:hello usage")
        self.assertEqual(result["usage"], {
            "prompt_tokens": 100,
            "completion_tokens": 50,
            "total_tokens": 150,
        })
        self.assertEqual(result["model"], "fake-model")
        self.assertEqual(result["provider"], "local")

        trace = read_trace(config, task["id"])
        self.assertGreaterEqual(len(trace), 3)
        self.assertTrue(all(item["task_id"] == task["id"] for item in trace))
        self.assertTrue(any(item["event"] == "task_finished" for item in trace))
        self.assertTrue((self.workspace / ".pasagent" / "traces.jsonl").exists())

        replay = replay_task(runtime, task["id"])
        self.assertTrue(replay["ok"])
        self.assertEqual(replay["integrity"]["issues"], [])
        self.assertEqual(replay["status"], "succeeded")
        self.assertEqual(replay["summary"]["usage"]["total_tokens"], 150)
        self.assertAlmostEqual(replay["summary"]["cost_usd"], 0.0002, places=6)
        names = [item["name"] for item in replay["timeline"]]
        self.assertIn("task_created", names)
        self.assertIn("task_finished", names)

        with self.assertRaises(EvalError):
            replay_task(runtime, "task_missing")

    def test_workflow_usage_aggregation_and_replay(self):
        _config_path, _config, runtime = self._runtime()
        task = runtime.orchestrator.run_workflow("echo", "world", wait=True)
        self.assertEqual(task["status"], "succeeded")
        result = task["result"]
        self.assertEqual(result["answer"], "fake:B fake:A world")
        self.assertEqual(result["usage"], {
            "prompt_tokens": 200,
            "completion_tokens": 100,
            "total_tokens": 300,
        })
        self.assertTrue(result["model_breakdown"])
        breakdown = next(iter(result["model_breakdown"].values()))
        self.assertEqual(breakdown["agent_calls"], 2)
        self.assertEqual(breakdown["usage"]["total_tokens"], 300)

        replay = replay_task(runtime, task["id"])
        self.assertTrue(replay["ok"])
        self.assertEqual(len(replay["spans"]), 2)
        self.assertEqual(replay["summary"]["usage"]["total_tokens"], 300)
        self.assertAlmostEqual(replay["summary"]["cost_usd"], 0.0004, places=6)

    def test_metrics_report_success_failure_tokens_and_cost(self):
        _config_path, _config, runtime = self._runtime()
        ok_task = runtime.orchestrator.submit_agent(name="ok", prompt="good", wait=True)
        fail_task = runtime.orchestrator.submit_agent(name="bad", prompt="FAIL now", wait=True)
        workflow_task = runtime.orchestrator.run_workflow("echo", "metrics", wait=True)
        self.assertEqual(ok_task["status"], "succeeded")
        self.assertEqual(fail_task["status"], "failed")
        self.assertEqual(workflow_task["status"], "succeeded")

        report = build_metrics(runtime)
        summary = report["summary"]
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["succeeded"], 2)
        self.assertEqual(summary["failed"], 1)
        self.assertAlmostEqual(summary["success_rate"], 2 / 3, places=5)
        self.assertEqual(summary["usage"]["total_tokens"], 450)
        self.assertEqual(summary["usage"]["prompt_tokens"], 300)
        self.assertEqual(summary["usage"]["completion_tokens"], 150)
        self.assertAlmostEqual(summary["cost_usd"], 0.0006, places=6)
        self.assertGreaterEqual(summary["avg_duration_ms"], 0.0)
        self.assertGreaterEqual(summary["p95_duration_ms"], 0.0)
        self.assertIn("avg_duration_ms", summary)
        self.assertIn("p95_duration_ms", summary)

        self.assertEqual(report["by_kind"]["agent"]["total"], 2)
        self.assertEqual(report["by_kind"]["agent"]["failed"], 1)
        self.assertEqual(report["by_kind"]["workflow"]["succeeded"], 1)
        self.assertEqual(report["by_agent"]["default"]["total"], 2)
        self.assertEqual(report["by_workflow"]["echo"]["total"], 1)
        self.assertEqual(report["recent_failures"][0]["id"], fail_task["id"])
        self.assertTrue(any(key.endswith("fake-model") for key in report["by_model"]))
        self.assertEqual(report["trace_enabled"], True)

    # ------------------------------------------------ benchmarks and gates
    def test_benchmark_assertions_regression_and_gate(self):
        _config_path, _config, runtime = self._runtime()
        suite_path = self.root / "suite.json"
        suite = {
            "schema_version": 1,
            "name": "unit_suite",
            "cases": [
                {
                    "id": "agent_case",
                    "kind": "agent",
                    "prompt": "hello benchmark",
                    "expect": {
                        "status": "succeeded",
                        "contains": ["hello benchmark"],
                        "max_steps": 3,
                        "max_duration_ms": 60000,
                    },
                },
                {
                    "id": "workflow_case",
                    "kind": "workflow",
                    "workflow": "echo",
                    "input": "bench-input",
                    "expect": {
                        "status": "succeeded",
                        "contains": ["bench-input", "fake:B"],
                    },
                },
                {
                    "id": "tool_case",
                    "kind": "tool",
                    "tool": "calculate",
                    "arguments": {"expression": "2+3"},
                    "expect": {
                        "contains": ["\"result\": 5"],
                        "max_duration_ms": 10000,
                    },
                },
            ],
        }
        suite_path.write_text(json.dumps(suite, ensure_ascii=False, indent=2), encoding="utf-8")
        report = run_benchmark(runtime, suite_path, write_report=False)
        self.assertEqual(report["summary"]["total"], 3)
        self.assertEqual(report["summary"]["passed"], 3)
        self.assertEqual(report["summary"]["failed"], 0)
        self.assertEqual(report["summary"]["usage"]["total_tokens"], 450)
        self.assertAlmostEqual(report["summary"]["cost_usd"], 0.0006, places=6)
        self.assertTrue(report["gate"]["ok"])
        case_ids = [item["id"] for item in report["cases"]]
        self.assertEqual(case_ids, ["agent_case", "workflow_case", "tool_case"])
        self.assertTrue(all(item["status"] == "passed" for item in report["cases"]))

        failing_suite = self.root / "failing_suite.json"
        failing_suite.write_text(json.dumps({
            "name": "failing_suite",
            "cases": [{
                "id": "wrong_answer",
                "kind": "tool",
                "tool": "calculate",
                "arguments": {"expression": "2+3"},
                "expect": {"contains": ["MUST_NOT_APPEAR"]},
            }],
        }), encoding="utf-8")
        failed_report = run_benchmark(runtime, failing_suite, write_report=False)
        self.assertEqual(failed_report["summary"]["failed"], 1)
        self.assertFalse(failed_report["gate"]["ok"])
        self.assertEqual(
            failed_report["cases"][0]["failed_assertions"],
            ["contains"],
        )
        self.assertTrue(failed_report["gate"]["reasons"])

        # Regression comparison and no_regressions gate.
        baseline = {
            "suite": "unit_suite",
            "cases": [
                {"id": "agent_case", "status": "passed"},
                {"id": "wrong_answer", "status": "passed"},
            ],
        }
        comparison = compare_baseline(failed_report, baseline)
        self.assertEqual(len(comparison["regressions"]), 2)
        self.assertIn("agent_case: removed", comparison["regressions"])
        self.assertIn("wrong_answer: passed -> failed", comparison["regressions"])
        gate = evaluate_gate(failed_report, {"min_success_rate": 0.0, "max_failures": 5}, baseline=baseline)
        self.assertFalse(gate["ok"])
        self.assertTrue(any(check["name"] == "no_regressions" and not check["ok"] for check in gate["checks"]))

        # Baseline file integration: output report then use it as baseline.
        first_out = self.root / "first_report.json"
        first = run_benchmark(runtime, suite_path, output_path=first_out)
        self.assertTrue(Path(first["report_path"]).exists())
        verified = run_benchmark(runtime, suite_path, baseline_path=first_out, write_report=False)
        self.assertTrue(verified["gate"]["ok"])
        self.assertTrue(verified["gate"]["baseline_comparison"]["available"])
        self.assertEqual(verified["gate"]["baseline_comparison"]["regressions"], [])

    def test_cli_benchmark_exit_codes_and_report_output(self):
        config_path = write_eval_config(self.root / "hub.json", self.workspace)
        good_suite = self.root / "good_suite.json"
        good_suite.write_text(json.dumps({
            "name": "good",
            "cases": [{
                "id": "calc",
                "kind": "tool",
                "tool": "calculate",
                "arguments": {"expression": "2+3"},
                "expect": {"contains": ["\"result\": 5"]},
            }],
        }), encoding="utf-8")
        bad_suite = self.root / "bad_suite.json"
        bad_suite.write_text(json.dumps({
            "name": "bad",
            "cases": [{
                "id": "calc_bad",
                "kind": "tool",
                "tool": "calculate",
                "arguments": {"expression": "2+3"},
                "expect": {"contains": ["NOPE"]},
            }],
        }), encoding="utf-8")
        out = self.root / "cli_report.json"
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = hub_main([
                "--config", str(config_path),
                "--benchmark", str(good_suite),
                "--benchmark-output", str(out),
            ])
        self.assertEqual(code, 0)
        self.assertTrue(out.exists())
        payload = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(payload["suite"], "good")
        self.assertTrue(payload["gate"]["ok"])

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = hub_main([
                "--config", str(config_path),
                "--benchmark", str(bad_suite),
            ])
        self.assertEqual(code, 1)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = hub_main([
                "--config", str(config_path),
                "--benchmark", str(bad_suite),
                "--no-gate",
            ])
        self.assertEqual(code, 0)

    # ------------------------------------------------------- compat matrix
    def test_compat_matrix_manifest_health_and_degraded(self):
        _config_path, _config, runtime = self._runtime()
        matrix = build_compat_matrix(runtime)
        self.assertTrue(matrix["ok"])
        self.assertEqual(matrix["status"], "ready")
        ids = [row["id"] for row in matrix["connectors"]]
        self.assertIn("builtin", ids)
        builtin = next(row for row in matrix["connectors"] if row["id"] == "builtin")
        self.assertEqual(builtin["status"], "up")
        self.assertTrue(builtin["healthy"])
        self.assertGreaterEqual(builtin["tool_count"], 1)
        self.assertEqual(builtin["contracts"]["tool_contract"], "ToolSpec")
        self.assertTrue(matrix["feature_support"]["tool_registration"])
        self.assertEqual(matrix["summary"]["degraded"], 0)

        original_health = runtime.health
        runtime.health = lambda: {
            "connectors": [{
                "id": "builtin",
                "kind": "builtin",
                "language": "python",
                "enabled": True,
                "status": "down",
                "ok": False,
                "registered": [],
                "error": "simulated outage",
            }],
        }
        try:
            degraded = build_compat_matrix(runtime)
        finally:
            runtime.health = original_health
        self.assertFalse(degraded["ok"])
        self.assertEqual(degraded["status"], "degraded")
        self.assertEqual(degraded["summary"]["degraded"], 1)
        self.assertIn("builtin", degraded["summary"]["degraded_ids"])

    # --------------------------------------------- HTTP API and TUI surfaces
    def test_http_api_and_tui_evaluation_surfaces(self):
        config_path = write_eval_config(self.root / "hub.json", self.workspace)
        app = HubServerApp(config_path, no_auth=True, host="127.0.0.1", port=19200)
        self.addCleanup(app.close)
        runtime = app.runtimes["default"]
        runtime.client = FakeUsageClient()
        status, payload = app.dispatch_api(
            "POST", "/api/chat", {"message": "api hello", "wait": True}, token=""
        )
        self.assertEqual(status, 200)
        task_id = payload["task_id"]

        status, metrics = app.dispatch_api("GET", "/api/metrics", token="")
        self.assertEqual(status, 200)
        self.assertEqual(metrics["summary"]["total"], 1)
        self.assertEqual(metrics["summary"]["usage"]["total_tokens"], 150)

        status, compat = app.dispatch_api("GET", "/api/compat-matrix", token="")
        self.assertEqual(status, 200)
        self.assertEqual(compat["status"], "ready")

        status, replay = app.dispatch_api("GET", f"/api/tasks/{task_id}/replay", token="")
        self.assertEqual(status, 200)
        self.assertTrue(replay["ok"])
        self.assertEqual(replay["task_id"], task_id)

        status, trace = app.dispatch_api("GET", f"/api/traces/{task_id}", token="")
        self.assertEqual(status, 200)
        self.assertTrue(trace["ok"])
        self.assertGreaterEqual(trace["count"], 3)

        status, missing = app.dispatch_api("GET", "/api/tasks/task_missing/replay", token="")
        self.assertEqual(status, 404)
        self.assertFalse(missing["ok"])

        tui = HubTUI(config_path, color=False)
        self.addCleanup(tui.close)
        tui.runtime.client = FakeUsageClient()
        chat_output = tui.handle_command("chat tui hello")
        self.assertIn("完成", chat_output)
        tui_task_id = tui.last_task_id
        metrics_text = tui.handle_command("metrics")
        self.assertIn("指标总览", metrics_text)
        compat_text = tui.handle_command("compat")
        self.assertIn("连接器兼容矩阵", compat_text)
        replay_text = tui.handle_command(f"replay {tui_task_id}")
        self.assertIn("轨迹回放一致", replay_text)
        trace_text = tui.handle_command(f"trace {tui_task_id}")
        self.assertIn("trace_id", trace_text)
        error_text = tui.handle_command("replay task_missing")
        self.assertIn("错误", error_text)

    def test_replay_detects_status_inconsistency(self):
        _config_path, _config, runtime = self._runtime()
        task = runtime.orchestrator.submit_agent(name="tamper", prompt="ok", wait=True)
        runtime.orchestrator.store.update(task["id"], status="failed")
        replay = replay_task(runtime, task["id"])
        self.assertFalse(replay["ok"])
        self.assertTrue(replay["integrity"]["issues"])
        self.assertTrue(any("不一致" in issue for issue in replay["integrity"]["issues"]))

    def test_cli_metrics_trace_replay_compat_and_default_benchmark(self):
        config_path, _config, runtime = self._runtime()
        task = runtime.orchestrator.submit_agent(name="cli-eval", prompt="hello cli", wait=True)
        task_id = task["id"]
        bench_dir = self.workspace / "benchmarks"
        bench_dir.mkdir(parents=True, exist_ok=True)
        (bench_dir / "smoke.json").write_text(json.dumps({
            "name": "default_smoke",
            "cases": [{
                "id": "calc",
                "kind": "tool",
                "tool": "calculate",
                "arguments": {"expression": "2+3"},
                "expect": {"contains": ["\"result\": 5"]},
            }],
        }), encoding="utf-8")

        def run_cli(*extra):
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = hub_main(["--config", str(config_path), *extra])
            return code, buffer.getvalue()

        code, output = run_cli("--metrics")
        self.assertEqual(code, 0)
        metrics = json.loads(output)
        self.assertEqual(metrics["summary"]["total"], 1)
        self.assertEqual(metrics["summary"]["usage"]["total_tokens"], 150)

        code, output = run_cli("--compat-matrix")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["status"], "ready")

        code, output = run_cli("--trace-task", task_id)
        self.assertEqual(code, 0)
        trace_payload = json.loads(output)
        self.assertTrue(trace_payload["ok"])
        self.assertGreaterEqual(trace_payload["count"], 3)

        code, output = run_cli("--replay-task", task_id)
        self.assertEqual(code, 0)
        replay_payload = json.loads(output)
        self.assertTrue(replay_payload["ok"])
        self.assertEqual(replay_payload["task_id"], task_id)

        code, output = run_cli("--benchmark")
        self.assertEqual(code, 0)
        bench_payload = json.loads(output)
        self.assertEqual(bench_payload["suite"], "default_smoke")
        self.assertTrue(bench_payload["gate"]["ok"])

        code, output = run_cli("--replay-task", "task_missing")
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(output)["ok"])

    # ------------------------------------------------------- pure helpers
    def test_usage_and_cost_helpers(self):
        self.assertEqual(
            normalize_usage({"input_tokens": 10, "output_tokens": 5}),
            {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        )
        self.assertEqual(normalize_usage(None), {})
        pricing = {
            "default": {"prompt_per_1k": 0.001, "completion_per_1k": 0.002},
            "local/model": {"prompt_per_1k": 0.01, "completion_per_1k": 0.02},
        }
        usage = {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500}
        self.assertAlmostEqual(estimate_cost(usage, "local", "model", pricing), 0.02, places=6)
        self.assertAlmostEqual(estimate_cost(usage, "other", "unknown", pricing), 0.002, places=6)
        self.assertEqual(estimate_cost(usage, "local", "model", {}), 0.0)


if __name__ == "__main__":
    unittest.main()