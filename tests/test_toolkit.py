import base64
import csv
import json
import os
from pathlib import Path

from support import IsolatedTest, PYTHON, ROOT, TOOLS, read_json


class InstallationTests(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.gemini = self.home / "alternate Gemini"
        self.config = self.gemini / "config"
        self.config.mkdir(parents=True)
        self.mcp = self.config / "mcp_config.json"
        self.hooks = self.config / "hooks.json"
        self.rules = self.gemini / "GEMINI.md"
        self.install = self.config / "claude-castor"
        self.status_settings = self.gemini / "antigravity-cli/settings.json"
        self.install_env = self.env.copy()
        self.install_env.pop("CLAUDE_CASTOR_STATE_DIR")

    def installer(self, *args, check=True):
        return self.script("install.py", "--gemini-dir", self.gemini, *args, check=check, env=self.install_env)

    def test_install_idempotent_and_coexistence_then_uninstall(self):
        original_mcp = {"mcpServers": {"codex-castor": {"command": "codex-python"}, "another": {}}, "custom": 1}
        original_hooks = {"codex-castor": {"PreInvocation": [{"type": "command", "command": "codex-hook"}]},
                          "another": {"Stop": []}}
        original_rules = "# User preferences\n\n<!-- codex-castor:start -->\nCodex workflow\n<!-- codex-castor:end -->\n"
        self.mcp.write_text(json.dumps(original_mcp))
        self.hooks.write_text(json.dumps(original_hooks))
        self.rules.write_text(original_rules)
        legacy = self.config / "codex-castor"
        legacy.mkdir()
        (legacy / "server.py").write_text("Codex fixture")
        self.installer("--python", PYTHON, "--claude-bin", self.mock)
        server = read_json(self.mcp)["mcpServers"]["claude-castor"]
        self.assertEqual(server["command"], PYTHON)
        self.assertEqual(server["args"], [str(self.install / "server.py")])
        self.assertEqual(server["env"]["CLAUDE_BIN"], str(self.mock))
        self.assertEqual(server["env"]["CLAUDE_CASTOR_STATE_DIR"], str(self.gemini / "claude-castor"))
        self.assertEqual(server["timeoutSeconds"], -1)
        self.assertEqual(set(server["tools"]), TOOLS)
        for name, options in server["tools"].items():
            self.assertEqual(options, {"eager": True,
                "background": "always" if name in ("claude_dispatch", "claude_resume") else "off"})
        self.assertEqual(read_json(self.mcp)["mcpServers"]["codex-castor"], original_mcp["mcpServers"]["codex-castor"])
        self.assertEqual(read_json(self.hooks)["codex-castor"], original_hooks["codex-castor"])
        self.assertIn("PreInvocation", read_json(self.hooks)["claude-castor"])
        self.assertIn("<!-- claude-castor:start -->", self.rules.read_text())
        self.assertIn("<!-- claude-castor:end -->", self.rules.read_text())
        self.assertEqual((self.config / "mcp_config.json.claude-castor.bak").read_text(), json.dumps(original_mcp))
        for relative in ["server.py", "telemetry.py", "claude_stream.py", "platform_support.py", "monitor.html",
                         "report.schema.json", "analytics.py", "hook.py"]:
            self.assertTrue((self.install / relative).is_file())
        skill = self.config / "skills/claude-orchestrator/SKILL.md"
        self.assertTrue(skill.is_file())
        snapshot = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in
                    (self.mcp, self.hooks, self.rules, self.install / "server.py", skill)}
        self.installer("--python", PYTHON, "--claude-bin", self.mock)
        self.assertEqual(snapshot, {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in snapshot})

        doctor = self.script("doctor.py", "--gemini-dir", self.gemini, "--json", env=self.install_env)
        checks = {entry["name"]: entry["status"] for entry in json.loads(doctor.stdout)["checks"]}
        for name in ("python_version", "claude_cli", "mcp_config", "hooks_config", "mcp_stdio_handshake"):
            self.assertEqual(checks[name], "PASS", checks)
        example = read_json(ROOT / "config/mcp_config.example.json")["mcpServers"]["claude-castor"]
        self.assertEqual(example["tools"], server["tools"])

        state = self.gemini / "claude-castor"
        state.mkdir()
        (state / "keep.txt").write_text("history")
        self.installer("--uninstall")
        self.assertEqual(read_json(self.mcp), original_mcp)
        self.assertEqual(read_json(self.hooks), original_hooks)
        self.assertEqual(self.rules.read_text(), original_rules)
        self.assertEqual((legacy / "server.py").read_text(), "Codex fixture")
        self.assertTrue((state / "keep.txt").is_file())
        self.assertFalse(self.install.exists())
        self.assertFalse(skill.exists())
        self.installer("--uninstall", "--purge-state")
        self.assertFalse(state.exists())

    def test_empty_config_dry_run_symlink_and_skip_rules(self):
        self.mcp.touch()
        self.hooks.touch()
        self.rules.write_text("leave me")
        self.installer("--dry-run", "--symlink", "--skip-gemini-md")
        self.assertEqual(self.mcp.read_bytes(), b"")
        self.assertEqual(self.hooks.read_bytes(), b"")
        self.assertFalse(self.install.exists())
        linked = self.installer("--symlink", "--skip-gemini-md", check=os.name != "nt")
        if linked.returncode:
            self.assertIn("Windows denied symlink creation", linked.stderr)
            self.installer("--skip-gemini-md")
        else:
            self.assertEqual((self.install / "server.py").resolve(), ROOT / "mcp/server.py")
            self.assertTrue((self.install / "server.py").is_symlink())
        self.assertEqual(set(read_json(self.mcp)["mcpServers"]), {"claude-castor"})
        self.assertEqual(set(read_json(self.hooks)), {"claude-castor"})
        self.assertEqual(self.rules.read_text(), "leave me")
        self.script("doctor.py", "--gemini-dir", self.gemini, "--json", env=self.install_env)
        self.installer("--uninstall", "--skip-gemini-md")
        self.assertTrue((ROOT / "mcp/server.py").is_file())
        self.assertEqual(self.rules.read_text(), "leave me")

    def test_statusline_force_and_restore(self):
        self.status_settings.parent.mkdir()
        previous = {"statusLine": {"type": "command", "command": "/opt/mine/display", "padding": 2}, "theme": "dark"}
        self.status_settings.write_text(json.dumps(previous))
        rejected = self.installer("--install-statusline", check=False)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertFalse(self.install.exists())
        self.installer("--install-statusline", "--force-statusline")
        statusline = read_json(self.status_settings)["statusLine"]
        self.assertTrue(statusline["stack_with_default"])
        self.assertIn("statusline.py", self.configured_script(statusline["command"]))
        doctor = self.script("doctor.py", "--gemini-dir", self.gemini, "--json", env=self.install_env)
        checks = {entry["name"]: entry["status"] for entry in json.loads(doctor.stdout)["checks"]}
        self.assertEqual(checks["cli_statusline"], "PASS")
        self.installer("--install-statusline")
        self.installer("--uninstall")
        self.assertEqual(read_json(self.status_settings), previous)

    def test_malformed_config_is_rejected_before_writing(self):
        self.hooks.write_text("[]")
        result = self.installer(check=False)
        self.assertIn("must contain a JSON object", result.stderr)
        self.assertFalse(self.install.exists())
        self.assertFalse(self.mcp.exists())

    def test_reinstall_keeps_disabled_server_and_custom_environment(self):
        original = {"mcpServers": {"claude-castor": {
            "disabled": True, "env": {"CLAUDE_CASTOR_MONITOR_HTML": "/custom/view.html",
                                      "CLAUDE_CASTOR_STATE_DIR": str(self.state)},
        }}}
        self.mcp.write_text(json.dumps(original))
        self.installer()
        entry = read_json(self.mcp)["mcpServers"]["claude-castor"]
        self.assertTrue(entry["disabled"])
        self.assertEqual(entry["env"]["CLAUDE_CASTOR_MONITOR_HTML"], "/custom/view.html")
        self.assertEqual(entry["env"]["CLAUDE_CASTOR_STATE_DIR"], str(self.state))
        command = read_json(self.hooks)["claude-castor"]["PreInvocation"][0]["command"]
        expected_state = str(self.state).replace("'", "''") if os.name == "nt" else str(self.state)
        self.assertIn(expected_state, self.configured_script(command))

    def configured_script(self, command):
        if os.name == "nt":
            return base64.b64decode(command.split()[-1]).decode("utf-16-le")
        return command

    def test_doctor_repo_only_works_with_mock(self):
        result = json.loads(self.script("doctor.py", "--repo-only", "--json").stdout)
        self.assertTrue(result["ok"])
        checks = {entry["name"]: entry["status"] for entry in result["checks"]}
        self.assertEqual(checks["claude_cli"], "PASS")
        self.assertEqual(checks["mcp_stdio_handshake"], "PASS")
        self.assertFalse((self.home / ".gemini").exists())
        self.assertFalse(self.state.exists())


class TelemetryToolkitTests(IsolatedTest):
    def test_analytics_exports_backfill_and_watch(self):
        client = self.client("fallback")
        self.value(self.dispatch(client, "analytics"))
        self.value(client.call("claude_resume", {"task_id": "analytics", "feedback": "Review again"}))
        feedback = json.loads(self.script("analytics.py", "feedback", "analytics", "--rating", 4,
                                          "--verdict", "accepted", "--tags", "quick,reviewed",
                                          "--user-prompt", "Thanks!", "--round", 1).stdout)
        self.assertEqual(feedback["feedback"]["tags"], ["quick", "reviewed"])

        def summary():
            return json.loads(self.script("analytics.py", "summary", "--model", "claude-model-usage", "--json").stdout)

        report = summary()
        self.assertEqual(report["overall"]["task_count"], 1)
        self.assertEqual(report["overall"]["avg_rating"], 4)
        self.assertEqual(report["overall"]["total_tokens"], 90)
        self.assertEqual(report["overall"]["total_cost_usd"], 0.084)
        md, csv_path = self.scratch / "evaluation.md", self.scratch / "evaluation.csv"
        self.script("analytics.py", "export", "--md", md, "--csv", csv_path)
        self.assertIn("Thanks!", md.read_text(encoding="utf-8"))
        with csv_path.open(newline="", encoding="utf-8") as stream:
            record = next(csv.DictReader(stream))
        self.assertEqual(record["total_tokens"], "90")
        self.assertEqual(record["total_cost_usd"], "0.084")

        meta_path = self.state / "tasks/analytics/meta.json"
        meta = read_json(meta_path)
        meta["rounds"] = []
        meta_path.write_text(json.dumps(meta))
        (self.state / "telemetry.jsonl").unlink()
        result = json.loads(self.script("analytics.py", "backfill", "--json").stdout)
        self.assertEqual(result["round_count"], 2)
        recovered = summary()["recent_tasks"][0]
        self.assertEqual(recovered["rounds"][0]["usage"]["total_tokens"], 45)
        self.assertEqual(recovered["rounds"][0]["user_first_prompt"], "Thanks!")
        self.assertEqual(recovered["total_cost_usd"], 0.084)
        self.assertIn("analytics", self.script("watch.py", "--once").stdout)
        follow = self.script("watch.py", "--follow", "analytics").stdout
        self.assertIn("python3 -m unittest", follow)
        self.assertIn("90 tokens", follow)

    def test_hook_displays_metrics_and_records_first_reply_verbatim(self):
        client = self.client()
        result = self.value(self.dispatch(client, "hook-case"))
        transcript = self.scratch / "transcript.jsonl"
        prompt = "Please confirm the next step.\n\nPreserve spacing.  "
        wake = [
            {"type": "USER_INPUT", "content": "Implement the request"},
            {"type": "GENERIC", "content": "Tool is running as a background task with task id: bg-one\nTask Description: claude_dispatch"},
            {"type": "SYSTEM_MESSAGE", "content": 'Task id "bg-one" finished with result: ' + json.dumps(result)},
        ]

        def append(steps):
            with transcript.open("a", encoding="utf-8") as stream:
                for item in steps:
                    stream.write(json.dumps(item) + "\n")

        def hook():
            payload = {"hookEventName": "PreInvocation", "transcriptPath": str(transcript), "conversationId": "mock-conversation"}
            return json.loads(self.script("hook.py", input=json.dumps(payload)).stdout)

        append(wake)
        banner = hook()["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"]
        self.assertIn("claude-actual", banner)
        self.assertIn("41 tokens", banner)
        self.assertIn("$0.0420", banner)
        self.assertEqual(hook(), {})
        append([{"type": "USER_INPUT", "content": "<USER_REQUEST>\n" + prompt + "\n</USER_REQUEST>"}])
        self.assertEqual(hook(), {})
        append([{"type": "USER_INPUT", "content": "A later reply"}])
        self.assertEqual(hook(), {})
        meta = read_json(Path(result["artifacts"]["meta"]))
        self.assertEqual(meta["rounds"][0]["user_first_prompt"], prompt)
        self.assertEqual(meta["feedback"]["user_first_prompts"][0]["prompt"], prompt)

    def test_hook_ignores_other_server_result_with_same_task_id(self):
        result = self.value(self.dispatch(self.client(), "shared-id"))
        result.pop("server")
        transcript = self.scratch / "other-transcript.jsonl"
        transcript.write_text(json.dumps({
            "type": "SYSTEM_MESSAGE", "content": 'Task id "other" finished with result: ' + json.dumps(result),
        }) + "\n" + json.dumps({"type": "USER_INPUT", "content": "Other tool follow-up"}) + "\n")
        payload = {"hookEventName": "PreInvocation", "transcriptPath": str(transcript), "conversationId": "coexistence"}
        self.assertEqual(json.loads(self.script("hook.py", input=json.dumps(payload)).stdout), {})
        self.assertFalse(read_json(Path(result["artifacts"]["meta"])).get("feedback"))
