"""Offline fixture for the Claude Code print-mode CLI."""

import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


def emit(event):
    print(json.dumps(event, ensure_ascii=False), flush=True)


REPORT = {
    "status": "completed", "summary": "Mock implementation completed.",
    "files_changed": ["example.txt"], "commands_run": ["python3 -m unittest"],
    "tests_summary": "Passed", "open_issues": [],
}

if sys.argv[1:] == ["--version"]:
    print("2.1.0 (mock Claude Code)")
    raise SystemExit

args = sys.argv[1:]
mode = os.environ.get("MOCK_CLAUDE_MODE", "normal")
# The first event deliberately exceeds a pipe buffer before reading stdin.
if mode == "normal":
    emit({"type": "unrecognized", "large": "x" * 120_000})
raw = sys.stdin.buffer.read()
session = args[args.index("--resume") + 1] if "--resume" in args else "session-123"
trace = Path(os.environ["MOCK_CLAUDE_TRACE"])
with trace.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps({"argv": args, "cwd": str(Path.cwd()), "size": len(raw),
                             "sha256": hashlib.sha256(raw).hexdigest(),
                             "preview": raw[:60].decode("utf-8", "replace")}) + "\n")

print("mock non-JSON stdout", flush=True)
print('{"type":"assistant","bad":NaN}', flush=True)
print("mock stderr diagnostic", file=sys.stderr, flush=True)
system = {"type": "system", "subtype": "init", "session_id": session}
if mode in ("normal", "worktree", "wait") and "--resume" not in args:
    system.update(model="claude-system", effort="medium")
emit(system)
if mode == "early-failure":
    print("Claude could not authenticate (fixture)", file=sys.stderr)
    raise SystemExit(4)

usage = {"input_tokens": 10, "cache_read_input_tokens": 20,
         "cache_creation_input_tokens": 3, "output_tokens": 4}
assistant = {"id": "message-1", "usage": usage, "content": [
    {"type": "tool_use", "name": "Bash", "input": {"command": "python3 -m unittest"}},
    {"type": "tool_use", "name": "Read", "input": {"file_path": "example.txt"}},
    {"type": "text", "text": "Preparing the edit."},
]}
if mode not in ("fallback", "plain", "settings", "early-failure") and "--resume" not in args:
    assistant.update(model="claude-actual", effortLevel="high")
emit({"type": "assistant", "session_id": session, "message": assistant})
emit({"type": "user", "message": {"content": [
    {"type": "tool_result", "tool_use_id": "tool-1", "content": "All checks passed."},
]}})
if mode == "normal":
    emit({"type": "assistant", "parent_tool_use_id": "tool-agent", "session_id": "subagent-session",
          "message": {"model": "claude-subagent", "effortLevel": "low",
                      "content": [{"type": "text", "text": "Subagent finished."}]}})
if mode == "wait":
    heartbeat = str(trace.with_name("child-heartbeat"))
    ready = str(trace.with_name("child-ready"))
    program = (
        "import pathlib, signal, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "pathlib.Path(sys.argv[2]).write_text('ready')\n"
        "while True:\n"
        "    pathlib.Path(sys.argv[1]).write_text(str(time.monotonic()))\n"
        "    time.sleep(.05)\n"
    )
    subprocess.Popen([sys.executable, "-c", program, heartbeat, ready])
    while True:
        time.sleep(0.1)
if mode == "worktree":
    Path("example.txt").write_text("mock worktree edit\n")
if mode == "fallback":
    # Claude can serialize separate assistant content blocks with the same message ID.
    emit({"type": "assistant", "message": {"id": "message-1", "usage": {"output_tokens": 9}}})
    emit({"type": "assistant", "message": {
        "id": "message-2", "usage": {"input_tokens": 1, "output_tokens": 2},
    }})
result = {"type": "result", "subtype": "success", "is_error": False, "session_id": session,
          "result": "Finished", "duration_ms": 1234, "num_turns": 2, "total_cost_usd": 0.042}
if mode == "fallback":
    result.update(result="Report follows\n```json\n" + json.dumps(REPORT) + "\n```",
                  modelUsage={"claude-model-usage": {"outputTokens": 11}})
elif mode == "plain":
    result["result"] = json.dumps(REPORT)
elif mode == "invalid-report":
    result.update(result="No changed files.", structured_output={**REPORT, "files_changed": "not an array"})
elif mode in ("plain-failure", "result-error"):
    result["result"] = "Task could not complete"
    if mode == "result-error":
        result.update(is_error=True, subtype="error_during_execution")
else:
    result.update(structured_output=REPORT, usage={**usage, "output_tokens": 8})
emit(result)
raise SystemExit(5 if mode == "plain-failure" else 0)
