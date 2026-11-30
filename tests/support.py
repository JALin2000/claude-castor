import itertools
import json
import os
import queue
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "mcp/server.py"
PYTHON = sys.executable
URI = "ui://claude-castor/monitor.html"
TOOLS = {"claude_" + name for name in (
    "dispatch", "resume", "feedback", "status", "cancel", "cleanup_worktree", "monitor",
)}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


class MCPClient:
    def __init__(self, environment, executable=SERVER):
        self.stderr = tempfile.TemporaryFile()
        self.proc = subprocess.Popen([PYTHON, str(executable)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=self.stderr, env=environment, text=True, encoding="utf-8")
        self.output = queue.Queue()
        self.reader = threading.Thread(target=self.read_lines, daemon=True)
        self.reader.start()
        self.ids = itertools.count(1)
        self.responses = {}
        self.notifications = []

    def read_lines(self):
        for line in self.proc.stdout:
            self.output.put(line)
        self.output.put(None)

    def send(self, method, params=None, *, request=True):
        message = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        if request:
            message["id"] = next(self.ids)
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()
        return message.get("id")

    def receive(self, request_id, timeout=10):
        deadline = time.monotonic() + timeout
        while request_id not in self.responses:
            try:
                line = self.output.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                line = None
            if line is None:
                self.stderr.seek(0)
                raise AssertionError(f"No response for {request_id}: {self.stderr.read().decode(errors='replace')}")
            message = json.loads(line)
            if "id" in message:
                self.responses[message["id"]] = message
            else:
                self.notifications.append(message)
        return self.responses.pop(request_id)

    def request(self, method, params=None):
        return self.receive(self.send(method, params))

    def call(self, name, args=None, *, progress=None, wait=True):
        params = {"name": name, "arguments": args or {}}
        if progress is not None:
            params["_meta"] = {"progressToken": progress}
        request_id = self.send("tools/call", params)
        return self.receive(request_id)["result"] if wait else request_id

    def close(self):
        if self.proc.stdin and not self.proc.stdin.closed:
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.reader.join(timeout=2)
        self.proc.stdout.close()
        self.stderr.close()


class IsolatedTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory(prefix="claude-castor-tests-")
        self.addCleanup(root.cleanup)
        self.scratch = Path(root.name).resolve()
        self.home = self.scratch / "home"
        self.home.mkdir()
        self.state = self.scratch / "runtime"
        self.workspace = self.scratch / "workspace"
        self.workspace.mkdir()
        self.trace = self.scratch / "calls.jsonl"
        self.mock = self.scratch / "mock bin" / ("claude.cmd" if os.name == "nt" else "claude")
        self.mock.parent.mkdir()
        fixture = ROOT / "tests/mock_claude.py"
        self.env = {**os.environ, "HOME": str(self.home), "CLAUDE_BIN": str(self.mock),
                    "CLAUDE_CASTOR_STATE_DIR": str(self.state), "MOCK_CLAUDE_TRACE": str(self.trace),
                    "PYTHONIOENCODING": "utf-8",
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_TERMINAL_PROMPT": "0"}
        if os.name == "nt":
            self.mock.write_text('@echo off\n"%MOCK_PYTHON%" "%MOCK_SCRIPT%" %*\n', encoding="ascii")
            self.env.update(USERPROFILE=str(self.home), MOCK_PYTHON=PYTHON, MOCK_SCRIPT=str(fixture))
        else:
            self.mock.write_text(f"#!/bin/sh\nexec {shlex.quote(PYTHON)} {shlex.quote(str(fixture))} \"$@\"\n",
                                 encoding="utf-8")
            self.mock.chmod(0o755)
        for key in ("CLAUDE_CASTOR_MONITOR_HTML", "MOCK_CLAUDE_MODE", "XDG_CONFIG_HOME"):
            self.env.pop(key, None)

    def client(self, mode="normal", **override):
        client = MCPClient({**self.env, "MOCK_CLAUDE_MODE": mode, **override})
        self.addCleanup(client.close)
        return client

    def script(self, name, *args, env=None, input=None, check=True):
        result = subprocess.run([PYTHON, str(ROOT / "scripts" / name), *map(str, args)],
                                env=self.env if env is None else env, cwd=ROOT,
                                input=input, capture_output=True, text=True, encoding="utf-8", timeout=12)
        if check:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def git(self, *args, cwd=None, check=True):
        return subprocess.run(["git", *map(str, args)], env=self.env, cwd=cwd or self.workspace,
                              capture_output=True, text=True, encoding="utf-8", check=check, timeout=10).stdout.strip()

    def dispatch(self, client, task_id="example", spec="# An implementation task", **options):
        args = {"workdir": str(self.workspace), "spec": spec, "task_id": task_id, **options}
        return client.call("claude_dispatch", args)

    def value(self, response):
        self.assertFalse(response["isError"], response)
        return response["structuredContent"]

    def until(self, callback, timeout=6):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = callback()
            if value:
                return value
            time.sleep(0.025)
        self.fail("Timed out waiting for test condition")
