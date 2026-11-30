import hashlib
import json
import os
import time
from pathlib import Path

from support import IsolatedTest, ROOT, TOOLS, URI, read_json


class MCPProtocolTests(IsolatedTest):
    def test_handshake_tools_resources_and_errors(self):
        client = self.client()
        init = client.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})["result"]
        self.assertEqual(init["serverInfo"]["name"], "claude-castor")
        self.assertEqual(init["protocolVersion"], "2025-06-18")
        self.assertIn("logging", init["capabilities"])
        client.send("notifications/initialized", request=False)
        self.assertEqual(client.request("ping")["result"], {})
        tools = client.request("tools/list")["result"]["tools"]
        self.assertEqual({tool["name"] for tool in tools}, TOOLS)
        monitor = next(tool for tool in tools if tool["name"] == "claude_monitor")
        self.assertEqual(monitor["_meta"]["ui"]["resourceUri"], URI)
        self.assertEqual(monitor["_meta"]["ui"]["visibility"], ["model", "app"])
        resources = client.request("resources/list")["result"]["resources"]
        self.assertEqual(resources[0]["uri"], URI)
        self.assertEqual(resources[0]["mimeType"], "text/html;profile=mcp-app")
        page = client.request("resources/read", {"uri": URI})["result"]["contents"][0]
        self.assertEqual(page["text"], (ROOT / "mcp/monitor.html").read_text(encoding="utf-8"))
        self.assertEqual(client.request("resources/read", {"uri": "ui://missing"})["error"]["code"], -32002)
        self.assertEqual(self.value(client.call("claude_status")), {"tasks": [], "total": 0})
        snapshot = self.value(client.call("claude_monitor"))
        self.assertEqual(snapshot["active_count"], 0)
        self.assertEqual(snapshot["analytics"]["overall"]["task_count"], 0)
        self.assertEqual(client.request("unsupported")["error"]["code"], -32601)
        self.assertEqual(client.request("tools/call", {"name": "unknown"})["error"]["code"], -32602)
        client.proc.stdin.write("{broken\n")
        client.proc.stdin.flush()
        self.assertEqual(client.receive(None)["error"]["code"], -32700)

    def test_html_override(self):
        html = self.scratch / "monitor override.html"
        html.write_text("<h1>Overridden</h1>")
        client = self.client(CLAUDE_CASTOR_MONITOR_HTML=str(html))
        self.assertEqual(client.request("resources/read", {"uri": URI})["result"]["contents"][0]["text"],
                         "<h1>Overridden</h1>")

    def test_tool_argument_validation(self):
        client = self.client()
        for name, args in (
            ("claude_dispatch", {"workdir": "relative", "spec": "work"}),
            ("claude_dispatch", {"workdir": str(self.workspace), "spec": "work", "task_id": "../outside"}),
            ("claude_dispatch", {"workdir": str(self.workspace), "spec": "work", "use_worktree": 1}),
            ("claude_resume", {"session_id": "s", "feedback": "work"}),
            ("claude_status", {"limit": -1}),
            ("claude_feedback", {"task_id": "missing", "rating": 6}),
        ):
            with self.subTest(name=name, args=args):
                self.assertTrue(client.call(name, args)["isError"])
        self.assertFalse(self.trace.exists())


class RoundTests(IsolatedTest):
    def calls(self):
        return [json.loads(line) for line in self.trace.read_text().splitlines()]

    def test_dispatch_resume_and_feedback_with_large_utf8_stdin(self):
        client = self.client()
        client.request("logging/setLevel", {"level": "info"})
        spec = ("# 修复 importer\n" + "⚙ very large prompt\n" * 30_000).encode()
        spec_file = self.scratch / "spec 文件.md"
        spec_file.write_bytes(spec)
        shared = self.scratch / "%TEMP% !literal! & (共享)"
        shared.mkdir()
        args = {"task_id": "large-spec", "workdir": str(self.workspace), "spec_file": str(spec_file),
                "title": "Importer", "model": "sonnet", "effort": "medium",
                "extra_writable_dirs": [str(self.scratch), str(shared)]}
        response = self.value(client.call("claude_dispatch", args, progress="build"))
        self.assertEqual(response["session_id"], "session-123")
        self.assertEqual(response["effective_model"], "claude-actual")
        self.assertEqual(response["effective_reasoning_effort"], "high")
        self.assertEqual(response["model_source"], "runtime_event")
        self.assertEqual(response["reasoning_effort_source"], "runtime_event")
        self.assertEqual(response["status"], "completed")
        self.assertEqual(response["duration_ms"], 1234)
        self.assertEqual(response["duration_seconds"], 1.234)
        self.assertEqual(response["num_turns"], 2)
        self.assertEqual(response["cost_usd"], 0.042)
        self.assertEqual(response["usage"], {"input_tokens": 10, "cached_input_tokens": 23,
                                             "output_tokens": 8, "total_tokens": 41})
        first = self.calls()[0]
        self.assertEqual(first["cwd"], str(self.workspace))
        self.assertEqual(first["size"], len(spec))
        self.assertEqual(first["sha256"], hashlib.sha256(spec).hexdigest())
        schema = json.dumps(read_json(ROOT / "mcp/report.schema.json"), separators=(",", ":"))
        self.assertEqual(first["argv"], [
            "-p", "--output-format", "stream-json", "--verbose", "--dangerously-skip-permissions",
            "--json-schema", schema, "--model", "sonnet", "--effort", "medium",
            "--add-dir", str(self.scratch), "--add-dir", str(shared),
        ])
        paths = {key: Path(path) for key, path in response["artifacts"].items()}
        self.assertEqual(paths["prompt"].read_bytes(), spec)
        self.assertIn(b"mock non-JSON stdout", paths["events"].read_bytes().splitlines())
        self.assertIn("mock stderr diagnostic", paths["stderr"].read_text())
        self.assertEqual(read_json(paths["report"]), response["report"])
        self.assertEqual(response["report"]["files_changed"], ["example.txt"])
        self.assertTrue(any(item["method"] == "notifications/message" for item in client.notifications))
        progress = [item["params"] for item in client.notifications if item["method"] == "notifications/progress"]
        self.assertTrue(any("python3 -m unittest" in item["message"] for item in progress))
        self.assertTrue(any("example.txt" in item["message"] for item in progress))
        self.assertTrue(all(item["progressToken"] == "build" for item in progress))
        self.assertEqual([item["progress"] for item in progress], list(range(1, len(progress) + 1)))

        feedback_text = "修复额外的测试。\n"
        feedback_file = self.scratch / "feedback.md"
        feedback_file.write_bytes(feedback_text.encode())
        resume = self.value(client.call("claude_resume", {
            "task_id": "large-spec", "feedback_file": str(feedback_file), "model": "opus",
            "reasoning_effort": "max", "effort": "low",
        }))
        second = self.calls()[1]
        self.assertEqual(second["argv"], [
            "-p", "--resume", "session-123", "--output-format", "stream-json", "--verbose",
            "--dangerously-skip-permissions", "--json-schema", schema, "--model", "opus", "--effort", "max",
        ])
        self.assertEqual(second["sha256"], hashlib.sha256(feedback_text.encode()).hexdigest())
        self.assertEqual(resume["round"], 2)
        self.assertEqual(resume["rework_count"], 1)
        self.assertEqual(resume["effective_model"], "opus")
        self.assertEqual(resume["effective_reasoning_effort"], "max")
        self.assertEqual(resume["reasoning_effort_source"], "request_override")
        self.assertEqual(resume["total_usage"]["total_tokens"], 82)
        self.assertEqual(resume["total_cost_usd"], 0.084)

        feedback = self.value(client.call("claude_feedback", {
            "task_id": "large-spec", "round": 1, "rating": 5, "verdict": "accepted",
            "tags": ["offline"], "notes": "Looks good", "user_first_prompt": feedback_text,
        }))
        self.assertEqual(feedback["feedback"]["rating"], 5)
        self.assertEqual(feedback["feedback"]["user_first_prompts"][0]["prompt"], feedback_text)
        status = self.value(client.call("claude_status", {"task_id": "large-spec"}))
        self.assertEqual(status["round"], 2)
        self.assertEqual(status["feedback"]["notes"], "Looks good")
        self.assertEqual(status["cost_usd"], 0.042)
        snap = self.value(client.call("claude_monitor", {
            "task_id": "large-spec", "include_detail": True, "limit": 0,
        }))
        self.assertEqual(snap["tasks"], [])
        detail = snap["task_detail"]
        self.assertEqual(detail["task_title"], "Importer")
        self.assertEqual(detail["runtime"]["rounds"][0]["cost_usd"], 0.042)
        self.assertEqual(len(detail["prompts"]), 2)
        self.assertTrue(detail["prompts"][0]["truncated"])
        self.assertTrue(any(item["title"] == "Tool finished" for item in detail["messages"]))
        self.assertEqual(snap["analytics"]["overall"]["total_cost_usd"], 0.084)
        record = read_json(self.state / "telemetry.jsonl")
        self.assertEqual(record["total_cost_usd"], 0.084)
        self.assertEqual(record["cost_usd"], 0.042)
        self.assertEqual(record["rounds"][0]["user_first_prompt"], feedback_text)
        self.assertIn("0.084", (self.state / "telemetry.csv").read_text(encoding="utf-8"))
        self.assertIn("Cost (USD)", (self.state / "report.md").read_text(encoding="utf-8"))

    def test_fenced_json_and_assistant_usage_fallback(self):
        result = self.value(self.dispatch(self.client("fallback")))
        self.assertEqual(result["report"]["summary"], "Mock implementation completed.")
        self.assertEqual(result["effective_model"], "claude-model-usage")
        self.assertEqual(result["usage"], {"input_tokens": 11, "cached_input_tokens": 23,
                                           "output_tokens": 11, "total_tokens": 45})
        meta = read_json(Path(result["artifacts"]["meta"]))
        self.assertEqual(meta["model_usage"], {"claude-model-usage": {"outputTokens": 11}})

    def test_plain_json_and_synthesized_reports(self):
        for mode, status, summary, exit_code in (
            ("plain", "completed", "Mock implementation completed.", 0),
            ("settings", "completed", "Mock implementation completed.", 0),
            ("invalid-report", "completed", "No changed files.", 0),
            ("plain-failure", "failed", "Task could not complete", 5),
            ("result-error", "failed", "Task could not complete", 0),
            ("early-failure", "failed", "Claude could not authenticate", 4),
        ):
            with self.subTest(mode=mode):
                response = self.dispatch(self.client(mode), task_id=mode)
                result = response["structuredContent"]
                self.assertEqual(response["isError"], status == "failed")
                self.assertEqual(result["status"], status)
                self.assertEqual(result["exit_code"], exit_code)
                self.assertIn(summary, result["report"]["summary"])
                self.assertEqual(result["report"]["status"], status)
                self.assertEqual(set(result["report"]), set(read_json(ROOT / "mcp/report.schema.json")["required"]))

    def test_effective_settings_priority_and_external_resume(self):
        local = self.workspace / ".claude"
        local.mkdir()
        common = self.home / ".claude"
        common.mkdir()
        (common / "settings.json").write_text('{"model": "user-model", "effortLevel": "high"}')
        (local / "settings.json").write_text('{"model": "project-model", "effortLevel": "low"}')
        (local / "settings.local.json").write_text('{"effortLevel": "medium"}')
        client = self.client("settings")
        initial = self.value(self.dispatch(client, "project-settings"))
        self.assertEqual(initial["effective_model"], "project-model")
        self.assertEqual(initial["effective_reasoning_effort"], "medium")
        self.assertEqual(initial["model_source"], "project_settings")
        for path in local.iterdir():
            path.unlink()
        resume = self.value(client.call("claude_resume", {"task_id": "project-settings", "feedback": "review"}))
        self.assertEqual(resume["effective_model"], "project-model")
        self.assertEqual(resume["reasoning_effort_source"], "previous_round")
        self.assertNotIn("--model", self.calls()[-1]["argv"])
        self.assertNotIn("--effort", self.calls()[-1]["argv"])
        external = self.value(client.call("claude_resume", {
            "session_id": "externally-managed-demo", "workdir": str(self.workspace), "feedback": "review",
        }))
        self.assertEqual(external["round"], 1)
        self.assertEqual(external["session_id"], "externally-managed-demo")
        self.assertEqual(external["effective_model"], "user-model")
        self.assertEqual(external["model_source"], "user_settings")
        replayed = self.value(client.call("claude_resume", {
            "session_id": "externally-managed-demo", "workdir": str(self.workspace), "feedback": "second review",
        }))
        self.assertEqual(replayed["task_id"], external["task_id"])
        self.assertEqual(replayed["round"], 2)

    def test_path_discovery_and_duplicate_id(self):
        client = self.client(CLAUDE_BIN="", PATH=os.pathsep.join((str(self.mock.parent), os.environ.get("PATH", os.defpath))))
        self.value(self.dispatch(client))
        duplicate = self.dispatch(client)
        self.assertTrue(duplicate["isError"])
        self.assertIn("already exists", duplicate["structuredContent"]["error"])

    def test_cancel_process_group_across_mcp_server_instances(self):
        client = self.client("wait")
        request = client.call("claude_dispatch", {
            "task_id": "cancel-me", "workdir": str(self.workspace), "spec": "wait for a signal",
        }, wait=False)
        self.until(self.trace.with_name("child-ready").is_file)
        self.assertEqual(client.request("ping")["result"], {})
        other = self.client()
        busy = other.call("claude_resume", {"task_id": "cancel-me", "feedback": "too soon"})
        self.assertTrue(busy["isError"])
        self.assertIn("busy", busy["structuredContent"]["error"])
        cleanup = other.call("claude_cleanup_worktree", {"task_id": "cancel-me", "force": True})
        self.assertTrue(cleanup["isError"])
        self.assertIn("busy", cleanup["structuredContent"]["error"])
        self.assertTrue(self.value(other.call("claude_status", {"task_id": "cancel-me"}))["alive"])
        statusline = self.script("statusline.py").stdout
        self.assertIn("cancel-me r1", statusline)
        cancelled = self.value(other.call("claude_cancel", {"task_id": "cancel-me"}))
        self.assertTrue(cancelled["cancelled"])
        result = self.value(client.receive(request)["result"])
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["report"]["status"], "failed")
        heartbeat = self.trace.with_name("child-heartbeat")
        timestamp = heartbeat.stat().st_mtime_ns
        time.sleep(0.15)
        self.assertEqual(heartbeat.stat().st_mtime_ns, timestamp, "Worker's child was still running")
        self.assertFalse(self.value(other.call("claude_cancel", {"task_id": "cancel-me"}))["cancelled"])
        self.assertEqual(self.script("statusline.py").stdout, "")

    def test_mcp_cancellation_notification(self):
        client = self.client("wait")
        request_id = client.call("claude_dispatch", {
            "task_id": "rpc-cancel", "workdir": str(self.workspace), "spec": "wait",
        }, wait=False)
        self.until(self.trace.with_name("child-ready").is_file)
        client.send("notifications/cancelled", {"requestId": request_id}, request=False)
        self.assertEqual(self.value(client.receive(request_id)["result"])["status"], "cancelled")

    def test_managed_worktree_isolated_cwd_and_cleanup(self):
        self.git("init", "-b", "main")
        (self.workspace / "example.txt").write_text("from main\n")
        subdir = self.workspace / "module"
        subdir.mkdir()
        (subdir / "example.txt").write_text("nested project\n")
        self.git("add", ".")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "initial")
        base = self.git("rev-parse", "HEAD")
        client = self.client("worktree")
        result = self.value(self.dispatch(client, "worktree-case", workdir=str(subdir), use_worktree=True))
        worktree = Path(result["worktree"]["path"])
        self.assertEqual(result["worktree"]["branch"], "claude/worktree-case")
        self.assertEqual(result["worktree"]["base_commit"], base)
        self.assertEqual(result["git"]["branch"], "claude/worktree-case")
        self.assertIn("example.txt", result["git"]["diff_stat"])
        self.assertEqual(self.calls()[0]["cwd"], str(worktree / "module"))
        self.assertEqual((worktree / "module/example.txt").read_text(), "mock worktree edit\n")
        self.assertEqual((subdir / "example.txt").read_text(), "nested project\n")
        rejected = client.call("claude_cleanup_worktree", {"task_id": "worktree-case", "delete_branch": True})
        self.assertTrue(rejected["isError"])
        cleaned = self.value(client.call("claude_cleanup_worktree", {
            "task_id": "worktree-case", "force": True, "delete_branch": True,
        }))
        self.assertTrue(cleaned["cleaned"])
        self.assertTrue(cleaned["branch_deleted"])
        self.assertFalse(worktree.exists())
        self.assertEqual(self.git("branch", "--list", "claude/worktree-case"), "")
        self.assertTrue(Path(result["artifacts"]["report"]).is_file())
        repeated = self.value(client.call("claude_cleanup_worktree", {
            "task_id": "worktree-case", "delete_branch": True,
        }))
        self.assertTrue(repeated["cleaned"])
        self.assertFalse(repeated["branch_deleted"])
