#!/usr/bin/env python3
"""Run Claude Castor over newline-delimited MCP stdio."""

import datetime as dt
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from contextlib import ExitStack, contextmanager
from pathlib import Path

import telemetry
from claude_stream import (
    ClaudeStream, activities, compact, decode_event, finite_amount, nonempty_string, reject_constant,
)
from platform_support import WINDOWS, claude_search_path, executable_path, is_windows_reserved, spawn_command, utf8_stdio
from telemetry import LIVE, round_is_live

SERVER_NAME = "claude-castor"
SERVER_VERSION = "1.0.0"
BASE_DIR = Path(__file__).resolve().parent
SCHEMA_PATH = BASE_DIR / "report.schema.json"
REPORT_SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
MONITOR_URI = "ui://claude-castor/monitor.html"
MONITOR_MIME = "text/html;profile=mcp-app"
APP_EXTENSION = "io.modelcontextprotocol/ui"
PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
STATE_ROOT = telemetry.default_state_root()
TASKS_ROOT = STATE_ROOT / "tasks"
WORKTREES_ROOT = STATE_ROOT / "worktrees"

MODEL_FIELDS = ("model", "reasoning_effort")
LOG_LEVELS = ("debug", "info", "notice", "warning", "error", "critical", "alert", "emergency")
log_level = None
stdout_lock = threading.Lock()
requests_lock = threading.Lock()
requests = {}
stopping = threading.Event()


def send(payload):
    data = json.dumps({"jsonrpc": "2.0", **payload}, ensure_ascii=True, allow_nan=False)
    with stdout_lock:
        try:
            sys.stdout.write(data + "\n")
            sys.stdout.flush()
        except BrokenPipeError:
            stopping.set()


def rpc_error(request_id, code, message):
    send({"id": request_id, "error": {"code": code, "message": message}})


def respond(request_id, result):
    send({"id": request_id, "result": result})


def note(message):
    print(f"{SERVER_NAME}: {message}", file=sys.stderr)


def claude_environment():
    env = os.environ.copy()
    env["PATH"] = claude_search_path(env)
    return env


def claude_binary(env):
    configured = env.get("CLAUDE_BIN") or "claude"
    path = executable_path(configured, search=env["PATH"])
    if not path:
        raise ValueError(f"Claude Code executable {configured!r} not found. Set CLAUDE_BIN or add claude to PATH.")
    return path


def task_identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", value):
        raise ValueError("task_id must have 1–96 letters, digits, dots, underscores or hyphens and start with a letter or digit")
    if ".." in value or value.endswith((".", ".lock")):
        raise ValueError("task_id must be usable in a Git branch name")
    if WINDOWS and is_windows_reserved(value):
        raise ValueError("task_id must be usable as a Windows directory name")
    return value


def task_directory(value):
    return TASKS_ROOT / task_identifier(value)


@contextmanager
def round_lease(task_dir, *, create=False):
    """Hold the task lease from setup through telemetry commit or worktree cleanup."""
    if create:
        task_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with ExitStack() as stack:
        try:
            stack.enter_context(telemetry.file_lock(task_dir / ".round.lock", blocking=False))
        except FileNotFoundError as exc:
            raise ValueError(f"Task not found: {task_dir.name}") from exc
        except BlockingIOError as exc:
            raise ValueError(f"Task {task_dir.name!r} is busy") from exc
        yield


def cancellation_lock(task_dir):
    return telemetry.file_lock(task_dir / ".cancel.lock")


def git(args, cwd, *, required=False, timeout=20):
    try:
        result = subprocess.run(["git", *args], cwd=cwd, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=timeout)
        if result.returncode == 0:
            return result.stdout.rstrip()
        error = result.stderr.strip() or result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        error = str(exc)
    if required:
        raise ValueError(f"git {args[0]} failed: {compact(error, 1200)}")
    return None


def git_root(workdir):
    root = git(["rev-parse", "--show-toplevel"], workdir)
    return Path(root).resolve() if root else None


def managed_worktree(workdir, repo, task_id, base_ref):
    if repo is None:
        raise ValueError("use_worktree requires a Git repository")
    commit = git(["rev-parse", "--verify", "--end-of-options", base_ref + "^{commit}"], repo, required=True)
    path = WORKTREES_ROOT / task_id
    branch = "claude/" + task_id
    relative = workdir.relative_to(repo)
    if relative.parts and git(["cat-file", "-t", f"{commit}:{relative.as_posix()}"], repo) != "tree":
        raise ValueError(f"The requested subdirectory {relative} must exist at {base_ref} to use a worktree")
    WORKTREES_ROOT.mkdir(parents=True, exist_ok=True)
    git(["worktree", "add", "-b", branch, str(path), commit], repo, required=True, timeout=45)
    return (path / relative, {"enabled": True, "repo_root": str(repo), "path": str(path),
                               "branch": branch, "base_ref": base_ref, "base_commit": commit})


def git_summary(workdir, base_commit):
    if not git_root(workdir):
        return {"is_git_repo": False}
    stat = git(["diff", "--stat", base_commit or "HEAD", "--"], workdir)
    if stat is None and not base_commit:
        stat = git(["diff", "--stat", "--cached", "--"], workdir)
    return {
        "is_git_repo": True,
        "branch": git(["rev-parse", "--abbrev-ref", "HEAD"], workdir),
        "head": git(["rev-parse", "--short", "HEAD"], workdir),
        "diff_stat": "\n".join((stat or "").splitlines()[:40])[:4000],
        "status_short": "\n".join((git(["status", "--short"], workdir) or "").splitlines()[:40])[:4000],
    }


def work_directory(value):
    if not isinstance(value, str) or not Path(value).expanduser().is_absolute():
        raise ValueError("workdir must be an absolute directory path")
    workdir = Path(value).expanduser().resolve()
    if not workdir.is_dir():
        raise ValueError(f"Working directory does not exist: {workdir}")
    return workdir


def prompt_bytes(args, field):
    source = args.get(field + "_file")
    text = Path(source).expanduser().read_bytes() if source else (args.get(field) or "").encode("utf-8")
    if not text.decode("utf-8").strip():
        raise ValueError(f"Provide a non-empty {field} or {field}_file")
    return text


def setting_defaults(workdir, requested_workdir):
    roots = dict.fromkeys((git_root(workdir) or workdir, git_root(requested_workdir) or requested_workdir))
    paths = [root / ".claude" / name for name in ("settings.local.json", "settings.json") for root in roots]
    paths.append(Path.home() / ".claude" / "settings.json")
    defaults = {}
    for path in paths:
        try:
            settings = telemetry.read_meta(path) or {}
        except OSError:
            continue
        values = {"model": nonempty_string(settings.get("model")),
                  "reasoning_effort": nonempty_string(settings.get("effortLevel"))
                  or nonempty_string(settings.get("reasoning_effort")) or nonempty_string(settings.get("effort"))}
        for field, value in values.items():
            if value:
                defaults.setdefault(field, (value, "user_settings" if path == paths[-1] else "project_settings"))
    return defaults


def set_model_defaults(meta, args, defaults, previous):
    for field in MODEL_FIELDS:
        configured, source = defaults.get(field, (None, None))
        requested = nonempty_string(args.get(field))
        if field == "reasoning_effort":
            requested = requested or nonempty_string(args.get("effort"))
        prior = previous.get(f"effective_{field}") or previous.get(field)
        if requested:
            effective, source = requested, "request_override"
        elif prior:
            effective, source = prior, "previous_round"
        else:
            effective = configured
        meta.update({field: requested, f"config_{field}": configured, f"effective_{field}": effective,
                     f"{field}_source": source})


def command_for(binary, session_id, meta, extra_dirs):
    command = [binary, "-p"]
    if session_id is not None:
        command += ["--resume", session_id]
    command += ["--output-format", "stream-json", "--verbose", "--dangerously-skip-permissions",
                "--json-schema", json.dumps(REPORT_SCHEMA, separators=(",", ":"))]
    for field, option in (("model", "--model"), ("reasoning_effort", "--effort")):
        if meta[field]:
            command += [option, meta[field]]
    for path in extra_dirs:
        command += ["--add-dir", str(Path(path).expanduser().resolve())]
    return command


def valid_report(value):
    if not isinstance(value, dict) or set(value) != set(REPORT_SCHEMA["required"]):
        return False
    for field, schema in REPORT_SCHEMA["properties"].items():
        item = value[field]
        if "enum" in schema and item not in schema["enum"]:
            return False
        if schema["type"] == "string" and not isinstance(item, str):
            return False
        if schema["type"] == "array" and (
            not isinstance(item, list) or any(not isinstance(entry, str) for entry in item)
        ):
            return False
    return True


def make_report(result, status, stderr):
    structured = result.get("structured_output")
    if valid_report(structured):
        return structured
    text = result.get("result")
    if isinstance(text, str):
        candidates = [text, *re.findall(r"```(?:json)?\s*(.*?)```", text, re.S | re.I)]
        for candidate in candidates:
            try:
                parsed = json.loads(candidate, parse_constant=reject_constant)
            except ValueError:
                continue
            if valid_report(parsed):
                return parsed
    summary = compact(text or result.get("errors") or stderr, 1600) or {
        "completed": "Claude Code finished without a structured report.",
        "cancelled": "Claude Code was cancelled.",
        "failed": "Claude Code failed without a structured report.",
    }[status]
    return {"status": "completed" if status == "completed" else "failed", "summary": summary,
            "files_changed": [], "commands_run": [], "tests_summary": "not run", "open_issues": []}


def tail_text(path, limit=4000):
    try:
        with path.open("rb") as stream:
            stream.seek(max(0, stream.seek(0, os.SEEK_END) - limit))
            return stream.read().decode("utf-8", "replace").strip()
    except FileNotFoundError:
        return ""


def kill_group(process):
    if WINDOWS:
        system_root = os.environ.get("SystemRoot")
        taskkill = str(Path(system_root, "System32", "taskkill.exe")) if system_root else "taskkill"
        try:
            subprocess.run([taskkill, "/PID", str(process.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass
        if process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
            except ProcessLookupError:
                pass
        return

    def group_signal(signum):
        try:
            os.killpg(process.pid, signum)
        except ProcessLookupError:
            return False
        return True

    if group_signal(signal.SIGTERM):
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            process.poll()
            if not group_signal(0):
                return
            time.sleep(0.05)
        group_signal(signal.SIGKILL)


def feed_stdin(process, prompt, problems):
    try:
        with process.stdin as stream:
            stream.write(prompt)
    except BrokenPipeError:
        pass  # An early CLI error may close stdin before the entire prompt is sent.
    except OSError as exc:
        problems.append(str(exc))


def supervise(process, finished, cancel, marker):
    while not finished.wait(0.10):
        if cancel.is_set() or stopping.is_set() or marker.exists():
            cancel.set()
            kill_group(process)
            return


def notify_activity(meta, progress_token, sequence):
    text = meta["current_activity"]
    if progress_token is not None:
        send({"method": "notifications/progress", "params": {
            "progressToken": progress_token, "progress": sequence, "message": text,
        }})
    if log_level in ("debug", "info"):
        send({"method": "notifications/message", "params": {
            "level": "info", "logger": SERVER_NAME,
            "data": {"task_id": meta["task_id"], "round": meta["round"], "activity": text},
        }})


def update_stream_meta(meta, observed):
    if observed.session_id:
        meta["session_id"] = observed.session_id
    for field, value in zip(MODEL_FIELDS, (observed.model, observed.effort)):
        if value:
            meta.update({f"effective_{field}": value, f"{field}_source": "runtime_event"})
    meta["usage"] = observed.usage


def run_worker(command, env, workdir, prompt, task_dir, meta, observed, progress_token, cancel, marker, artifacts):
    problems = []
    path = artifacts["events"]
    with path.open("wb") as events, artifacts["stderr"].open("wb") as stderr:
        if cancel.is_set() or stopping.is_set() or marker.exists():
            return None, problems
        try:
            command, env = spawn_command(command, env)
            if WINDOWS:
                flags = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                options = {"creationflags": flags}
            else:
                options = {"start_new_session": True}
            process = subprocess.Popen(command, cwd=workdir, env=env, stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=stderr, **options)
        except (OSError, ValueError) as exc:
            stderr.write((str(exc) + "\n").encode("utf-8", "replace"))
            return None, [str(exc)]

        finished = threading.Event()
        threads = [
            threading.Thread(target=feed_stdin, args=(process, prompt, problems)),
            threading.Thread(target=supervise, args=(process, finished, cancel, marker)),
        ]
        for thread in threads:
            thread.start()
        try:
            meta.update(status="running", pid=process.pid, updated_at=telemetry.utc_now())
            telemetry.save_round_meta(STATE_ROOT, task_dir, meta)
            sequence = 0
            with process.stdout:
                for line in process.stdout:
                    events.write(line)
                    events.flush()
                    event = decode_event(line)
                    if not isinstance(event.get("type"), str):
                        continue
                    observed.observe(event)
                    update_stream_meta(meta, observed)
                    meta["event_count"] += 1
                    meta["last_event"] = event.get("type")
                    entries = list(activities(event))
                    for kind, title, body in entries:
                        sequence += 1
                        text = compact(f"{title}: {body}" if body else title)
                        meta["current_activity"] = text
                        meta["recent_activities"].append({"kind": kind, "text": text, "at": telemetry.utc_now()})
                        meta["recent_activities"] = meta["recent_activities"][-12:]
                        notify_activity(meta, progress_token, sequence)
                    if entries or event.get("type") in ("system", "assistant", "result"):
                        meta["updated_at"] = telemetry.utc_now()
                        telemetry.save_round_meta(STATE_ROOT, task_dir, meta)
            code = process.wait()
        except BaseException:
            kill_group(process)
            process.wait()
            raise
        finally:
            finished.set()
            for thread in threads:
                thread.join()
            process.stdout.close()
    return code, problems


def execute_round(binary, env, args, task_dir, meta, workdir, prompt, cancel, progress_token, *, resume):
    number = meta["round"]
    prompt_path = task_dir / (f"feedback-r{number}.md" if resume else "spec.md")
    artifacts = {"prompt": prompt_path, "events": task_dir / f"events-r{number}.jsonl",
                 "stderr": task_dir / f"stderr-r{number}.log", "report": task_dir / f"report-r{number}.json",
                 "meta": task_dir / "meta.json"}
    marker = task_dir / f".cancel-r{number}"
    marker.unlink(missing_ok=True)
    with prompt_path.open("wb") as handle:
        handle.write(prompt)
    command = command_for(binary, meta["session_id"] if resume else None, meta,
                          args.get("extra_writable_dirs", []) if not resume else [])
    started = time.monotonic()
    meta.update(round_started_at=telemetry.utc_now(), updated_at=telemetry.utc_now(), status="starting",
                finished_at=None, pid=None, exit_code=None, duration_seconds=None, duration_ms=None,
                num_turns=None, cost_usd=None, usage=None, is_error=None, subtype=None, model_usage=None, result=None,
                error_summary=None, event_count=0, last_event=None, recent_activities=[],
                current_activity="Starting Claude Code", artifacts={key: str(path) for key, path in artifacts.items()})
    telemetry.save_round_meta(STATE_ROOT, task_dir, meta)

    observed = ClaudeStream()
    code, problems = run_worker(command, env, workdir, prompt, task_dir, meta, observed,
                                progress_token, cancel, marker, artifacts)
    wall_duration = time.monotonic() - started
    stderr = tail_text(artifacts["stderr"])
    result = observed.result
    duration_ms = finite_amount(result.get("duration_ms"))
    summary = git_summary(workdir, meta.get("base_commit"))
    with cancellation_lock(task_dir):
        cancelled = cancel.is_set() or stopping.is_set() or marker.exists()
        if cancelled:
            status = "cancelled"
        elif code != 0 or observed.failed or problems:
            status = "failed"
        else:
            status = "completed"

        report = make_report(result, status, stderr or " ".join(problems))
        telemetry.write_meta(artifacts["report"], report)
        now = telemetry.utc_now()
        update_stream_meta(meta, observed)
        meta.update(status=status, exit_code=code, pid=None, finished_at=now, updated_at=now, git=summary,
                    duration_ms=duration_ms, num_turns=finite_amount(result.get("num_turns")),
                    duration_seconds=round(wall_duration if duration_ms is None else duration_ms / 1000, 3),
                    cost_usd=observed.cost_usd,
                    is_error=result["is_error"] if type(result.get("is_error")) is bool else None,
                    subtype=nonempty_string(result.get("subtype")), model_usage=result.get("modelUsage"),
                    result=result["result"][:4000] if isinstance(result.get("result"), str) else None,
                    error_summary=report["summary"] if status == "failed" else None)
        meta["rounds"].append(telemetry.round_record(number, "resume" if resume else "dispatch", prompt_path, meta))
        telemetry.update_totals(meta, task_dir)
        telemetry.save_round_meta(STATE_ROOT, task_dir, meta)
        marker.unlink(missing_ok=True)

    record = telemetry.upsert_task_record(STATE_ROOT, task_dir, meta)
    fields = ("task_id", "round", "status", "effective_model", "effective_reasoning_effort",
              "model_source", "reasoning_effort_source", "session_id", "duration_seconds", "duration_ms",
              "usage", "cost_usd", "num_turns", "exit_code", "subtype", "is_error", "error_summary",
              "artifacts", "worktree", "git", *telemetry.TOTAL_FIELDS)
    return {"server": SERVER_NAME, **{key: meta.get(key) for key in fields}, "workdir": str(workdir),
            "report": report, "telemetry": record}, status == "failed"


def run_round(args, cancel, progress_token, *, resume=False):
    env = claude_environment()
    binary = claude_binary(env)
    prompt = prompt_bytes(args, "feedback" if resume else "spec")
    session_id = nonempty_string(args.get("session_id")) if resume else None
    supplied_id = args.get("task_id")
    explicit_session = resume and supplied_id is None
    if explicit_session:
        if not session_id or not args.get("workdir"):
            raise ValueError("Provide task_id or both session_id and workdir")
        # Resolve a previously tracked session before creating a task for an external session.
        for path in TASKS_ROOT.glob("*/meta.json"):
            if (telemetry.read_meta(path) or {}).get("session_id") == session_id:
                supplied_id = path.parent.name
                break
        if supplied_id is None:
            key = uuid.uuid5(uuid.NAMESPACE_URL, SERVER_NAME + ":" + session_id)
            supplied_id = "resume-" + key.hex[:16]
    if supplied_id is None:
        supplied_id = "task-" + uuid.uuid4().hex[:12]
    task_dir = task_directory(supplied_id)

    with round_lease(task_dir, create=not resume or explicit_session):
        previous = telemetry.read_meta(task_dir / "meta.json") or {}
        if not resume and previous:
            raise ValueError(f"Task {supplied_id!r} already exists. Use claude_resume or choose a new task_id.")
        if resume and not explicit_session and not previous:
            raise ValueError(f"Task not found: {supplied_id}")
        if resume and previous:
            prior_session = previous.get("session_id")
            if session_id and session_id != prior_session:
                raise ValueError("session_id does not match the recorded task session")
            session_id = prior_session
            if not session_id:
                raise ValueError("The task has no recorded Claude Code session")
            workdir = work_directory(previous["effective_workdir"])
            if "workdir" in args and work_directory(args["workdir"]) != workdir:
                raise ValueError("workdir does not match the session's recorded working directory")
            requested = Path(previous["requested_workdir"])
            meta = {**previous, "round": previous["round"] + 1, "rounds": list(previous.get("rounds") or [])}
            if len(meta["rounds"]) < previous["round"]:
                restored = telemetry.reconstruct_task_record(task_dir, previous)["rounds"]
                if previous["status"] in LIVE:
                    restored[-1]["status"] = "interrupted"
                meta["rounds"] = restored
        else:
            requested = work_directory(args.get("workdir"))
            repo = git_root(requested)
            workdir, worktree = requested, {"enabled": False}
            base_commit = git(["rev-parse", "--verify", "HEAD"], repo) if repo else None
            if args.get("use_worktree") and not resume:
                workdir, worktree = managed_worktree(requested, repo, supplied_id, args.get("base_ref") or "HEAD")
                base_commit = worktree["base_commit"]
            meta = {"task_id": supplied_id, "created_at": telemetry.utc_now(), "round": 1,
                    "title": nonempty_string(args.get("title")), "requested_workdir": str(requested),
                    "effective_workdir": str(workdir), "session_id": session_id, "rounds": [],
                    "worktree": worktree, "base_commit": base_commit}
        set_model_defaults(meta, args, setting_defaults(workdir, requested), previous)
        return execute_round(binary, env, args, task_dir, meta, workdir, prompt, cancel, progress_token, resume=resume)


def read_task(task_dir):
    meta = telemetry.read_meta(task_dir / "meta.json")
    if meta is None:
        raise ValueError(f"Task not found: {task_dir.name}")
    return meta


def cancel_task(args):
    task_dir = task_directory(args["task_id"])
    read_task(task_dir)
    with cancellation_lock(task_dir):
        meta = read_task(task_dir)
        if not round_is_live(task_dir, meta):
            return {"task_id": task_dir.name, "cancelled": False, "status": meta["status"]}, False
        (task_dir / f".cancel-r{meta['round']}").touch()
    return {"task_id": task_dir.name, "cancelled": True, "status": "cancelling"}, False


def cleanup_worktree(args):
    task_dir = task_directory(args["task_id"])
    with round_lease(task_dir):
        meta = read_task(task_dir)
        worktree = meta.get("worktree") or {}
        if not worktree.get("enabled"):
            return {"task_id": task_dir.name, "cleaned": False, "message": "No managed worktree"}, False
        repo = Path(worktree["repo_root"])
        path = worktree["path"]
        branch = worktree["branch"]
        force = args.get("force", False)
        listing = git(["worktree", "list", "--porcelain", "-z"], repo, required=True)
        registered = [Path(item[len("worktree "):]) for item in listing.split("\0") if item.startswith("worktree ")]
        if Path(path) in registered:
            flags = ["--force"] if force else []
            git(["worktree", "remove", *flags, path], repo, required=True, timeout=45)
        elif Path(path).exists():
            raise ValueError(f"Worktree path exists but is no longer registered with Git: {path}")
        worktree["cleaned_at"] = telemetry.utc_now()
        meta.update(worktree=worktree, updated_at=telemetry.utc_now())
        telemetry.save_round_meta(STATE_ROOT, task_dir, meta)

        deleted = False
        if args.get("delete_branch") and git(["show-ref", "--verify", "refs/heads/" + branch], repo) is not None:
            flag = "-D" if force else "-d"
            try:
                git(["branch", flag, "--", branch], repo, required=True)
            except ValueError as exc:
                return {"task_id": task_dir.name, "cleaned": True, "branch_deleted": False, "error": str(exc)}, True
            deleted = True
        return {"task_id": task_dir.name, "cleaned": True, "branch_deleted": deleted}, False


def task_summary(task_dir, meta):
    alive = round_is_live(task_dir, meta)
    status = meta.get("status", "unknown")
    if not alive and status in LIVE:
        status = "interrupted"
    elapsed = meta.get("duration_seconds")
    if alive and meta.get("round_started_at"):
        started = dt.datetime.fromisoformat(meta["round_started_at"].replace("Z", "+00:00"))
        elapsed = max(0, round((dt.datetime.now(dt.timezone.utc) - started).total_seconds()))
    request = task_dir / "spec.md"
    if not request.is_file():
        request = task_dir / "feedback-r1.md"
    fields = (
        "task_id", "session_id", "round", "created_at", "updated_at", "finished_at", "round_started_at",
        "requested_workdir", "worktree", "effective_model", "effective_reasoning_effort",
        "model_source", "reasoning_effort_source", "current_activity", "recent_activities",
        "usage", "cost_usd", "num_turns", "event_count", "last_event", "exit_code",
        "duration_seconds", "error_summary", "feedback", *telemetry.TOTAL_FIELDS,
    )
    return {
        **{key: meta.get(key) for key in fields}, "status": status, "alive": alive,
        "workdir": meta.get("effective_workdir"), "elapsed_seconds": elapsed,
        "project": Path(meta["requested_workdir"]).name if meta.get("requested_workdir") else None,
        "task_title": meta.get("title") or telemetry.prompt_title(request, task_id=task_dir.name) or task_dir.name,
        "prompt_preview": telemetry.prompt_preview(request),
        "worktree_branch": (meta.get("worktree") or {}).get("branch"),
    }


def recent_round_activity(path, number):
    items = deque(maxlen=60)
    clipped = False
    count = 0
    try:
        with path.open("rb") as stream:
            start = max(0, stream.seek(0, os.SEEK_END) - 512 * 1024)
            clipped = start > 0
            if clipped:
                stream.seek(start - 1)
                if stream.read(1) != b"\n":
                    stream.readline()
            else:
                stream.seek(0)
            for line in stream:
                for kind, title, body in activities(decode_event(line)):
                    count += 1
                    items.append({"round": number, "kind": kind, "title": title, "body": body[:700]})
    except FileNotFoundError:
        pass
    return items, clipped or count > len(items)


def task_detail(task_dir, meta, summary):
    prompts, messages = deque(maxlen=8), deque(maxlen=60)
    number = summary["round"]
    truncated = number > 4
    for index in range(max(1, number - prompts.maxlen + 1), number + 1):
        prompt = task_dir / ("spec.md" if index == 1 and (task_dir / "spec.md").is_file()
                             else f"feedback-r{index}.md")
        if prompt.is_file():
            with prompt.open(encoding="utf-8", errors="replace") as stream:
                text = stream.read(6001)
            prompts.append({"round": index, "filename": prompt.name, "text": text[:6000],
                            "truncated": len(text) > 6000})
    # Show recent rounds first and bound how far back each request reads.
    for index in range(number, max(0, number - 4), -1):
        round_items, clipped = recent_round_activity(task_dir / f"events-r{index}.jsonl", index)
        room = messages.maxlen - len(messages)
        truncated = truncated or clipped or len(round_items) > room
        messages.extendleft(reversed(list(round_items)[-room:]))
        if len(messages) == messages.maxlen:
            truncated = truncated or index > 1
            break
    rounds = list(meta.get("rounds") or [])
    if len(rounds) < number:
        kind = "dispatch" if number == 1 and (task_dir / "spec.md").is_file() else "resume"
        prompt = task_dir / ("spec.md" if kind == "dispatch" else f"feedback-r{number}.md")
        rounds.append(telemetry.round_record(number, kind, prompt, meta,
                                             status=summary["status"], duration_seconds=summary["elapsed_seconds"]))
    return {
        "task_id": task_dir.name, "task_title": summary["task_title"],
        "config": {**{key: summary[key] for key in (
            "task_id", "session_id", "project", "requested_workdir", "effective_model",
            "effective_reasoning_effort", "model_source", "reasoning_effort_source", "worktree_branch")},
                   "effective_workdir": summary["workdir"]},
        "prompts": list(prompts), "messages": list(messages),
        "messages_truncated": truncated,
        "runtime": {**{key: summary[key] for key in (
            "status", "alive", "elapsed_seconds", "total_duration_seconds", "total_cost_usd", "event_count")},
                    "usage": summary["total_usage"] if not summary["alive"] else summary["usage"],
                    "rounds": rounds[-30:]},
        "stderr_tail": tail_text(task_dir / f"stderr-r{number}.log"),
        "report": telemetry.read_meta(task_dir / f"report-r{number}.json"),
    }


def list_metadata():
    tasks = []
    for path in TASKS_ROOT.glob("*/meta.json"):
        meta = telemetry.read_meta(path)
        if meta:
            tasks.append((path.parent, meta, round_is_live(path.parent, meta)))
    tasks.sort(key=lambda item: (item[2], item[1].get("updated_at") or "", item[0].name), reverse=True)
    return tasks


def status_task(args):
    if "task_id" in args:
        task_dir = task_directory(args["task_id"])
        meta = read_task(task_dir)
        summary = task_summary(task_dir, meta)
        return {**summary, "recent_events": [item["text"] for item in summary["recent_activities"] or []],
                "stderr_tail": tail_text(task_dir / f"stderr-r{meta['round']}.log")}, False
    tasks = list_metadata()
    return {"tasks": [task_summary(path, meta) for path, meta, _ in tasks[:args.get("limit", 20)]],
            "total": len(tasks)}, False


def monitor_task(args):
    tasks = list_metadata()
    active = sum(live for _, _, live in tasks)
    data = {
        "server_time": telemetry.utc_now(), "telemetry_dir": str(STATE_ROOT),
        "active_count": active, "total": len(tasks),
        "tasks": [task_summary(path, meta) for path, meta, _ in tasks[:args.get("limit", 20)]],
        "selected_task": None,
        "analytics": telemetry.compute_analytics(telemetry.load_or_build_records(STATE_ROOT)),
    }
    if "task_id" in args:
        task_dir = task_directory(args["task_id"])
        meta = read_task(task_dir)
        selected = data["selected_task"] = task_summary(task_dir, meta)
        if args.get("include_detail"):
            data["task_detail"] = task_detail(task_dir, meta, selected)
    return data, False


def feedback_task(args):
    return telemetry.record_feedback(STATE_ROOT, task_identifier(args["task_id"]), args), False


def properties(strings=(), **others):
    return {**{name: {"type": "string"} for name in strings}, **others}


def schema(fields, required=(), alternatives=()):
    value = {"type": "object", "properties": fields}
    if required:
        value["required"] = list(required)
    if alternatives:
        value["allOf"] = [{"anyOf": [{"required": list(choice)} for choice in group]} for group in alternatives]
    return value


STRING_ARRAY = {"type": "array", "items": {"type": "string"}}
BOOLEAN = {"type": "boolean", "default": False}
LIMIT = {"type": "integer", "minimum": 0, "default": 20}
OVERRIDES = ("model", "reasoning_effort", "effort")
APP_VISIBLE = {"ui": {"visibility": ["model", "app"]}}
SCHEMAS = {
    "claude_dispatch": schema(properties(
        ("workdir", "task_id", "title", "spec", "spec_file", "base_ref", *OVERRIDES),
        use_worktree=BOOLEAN, extra_writable_dirs=STRING_ARRAY), ("workdir",), ((("spec",), ("spec_file",)),)),
    "claude_resume": schema(properties(("task_id", "session_id", "workdir", "feedback", "feedback_file", *OVERRIDES)),
                            alternatives=((("task_id",), ("session_id", "workdir")), (("feedback",), ("feedback_file",)))),
    "claude_feedback": schema(properties(
        ("task_id", "notes", "user_first_prompt"), rating={"type": "integer", "minimum": 1, "maximum": 5},
        verdict={"type": "string", "enum": list(telemetry.VERDICTS)}, tags=STRING_ARRAY,
        round={"type": "integer", "minimum": 1}), ("task_id",)),
    "claude_status": schema(properties(("task_id",), limit=LIMIT)),
    "claude_cancel": schema(properties(("task_id",)), ("task_id",)),
    "claude_cleanup_worktree": schema(properties(("task_id",), delete_branch=BOOLEAN, force=BOOLEAN), ("task_id",)),
    "claude_monitor": schema(properties(("task_id",), limit=LIMIT, include_detail=BOOLEAN)),
}
DESCRIPTIONS = {
    "claude_dispatch": "Run a self-contained specification in Claude Code. Antigravity wakes you when it finishes.",
    "claude_resume": "Send review feedback to a Claude Code session in its working directory. Wait for reactive wakeup.",
    "claude_feedback": "Save a rating, verdict, tags, notes or the user's first reply for a task round.",
    "claude_status": "Inspect one task or list recent tasks on explicit request.",
    "claude_cancel": "Request termination of a running Claude Code process tree.",
    "claude_cleanup_worktree": "Remove a managed worktree. Optionally delete its branch. Force can discard changes.",
    "claude_monitor": "Open Claude Monitor or return a task, activity and analytics snapshot.",
}
TOOL_DEFINITIONS = [{"name": name, "description": DESCRIPTIONS[name], "inputSchema": definition}
                    for name, definition in SCHEMAS.items()]
for tool in TOOL_DEFINITIONS:
    if tool["name"] in ("claude_feedback", "claude_cancel"):
        tool["_meta"] = APP_VISIBLE
    elif tool["name"] == "claude_monitor":
        tool.update(title="Claude Monitor", _meta={
            "ui": {"resourceUri": MONITOR_URI, "visibility": ["model", "app"]},
            "com.google.antigravity/ui": {"entrypoints": [
                {"type": kind, "title": "Claude Monitor"} for kind in ("aux_pane", "global")
            ]},
        })


def validate_arguments(args, definition):
    types = {"string": str, "array": list, "integer": int, "boolean": bool}
    for name in definition.get("required", []):
        if name not in args:
            raise ValueError(f"{name} is required")
    for alternatives in definition.get("allOf", []):
        choices = [item["required"] for item in alternatives["anyOf"]]
        if not any(all(name in args for name in choice) for choice in choices):
            raise ValueError("Provide " + " or ".join(" and ".join(choice) for choice in choices))
    for name, value in args.items():
        config = definition["properties"].get(name)
        if config is None:
            continue
        kind = config["type"]
        if type(value) is not types[kind]:
            raise ValueError(f"{name} must be a JSON {kind}")
        if kind == "array" and not all(isinstance(item, str) and item.strip() for item in value):
            raise ValueError(f"{name} must contain non-empty strings")
        if "minimum" in config and value < config["minimum"]:
            raise ValueError(f"{name} must be at least {config['minimum']}")


HANDLERS = {"claude_status": status_task, "claude_monitor": monitor_task, "claude_feedback": feedback_task,
            "claude_cancel": cancel_task, "claude_cleanup_worktree": cleanup_worktree}


def call_tool(request_id, name, args, progress_token, cancel):
    try:
        try:
            validate_arguments(args, SCHEMAS[name])
            if name in HANDLERS:
                data, is_error = HANDLERS[name](args)
            else:
                data, is_error = run_round(args, cancel, progress_token, resume=name == "claude_resume")
        except (OSError, ValueError) as exc:
            data, is_error = {"error": str(exc)}, True
        except Exception as exc:
            note(f"{name}: {type(exc).__name__}: {exc}")
            data, is_error = {"error": f"Internal {name} error: {exc}"}, True

        if name == "claude_monitor" and not is_error:
            text = f"Claude Monitor · {data['active_count']} active · {data['total']} total"
        else:
            text = json.dumps(data, ensure_ascii=True)
        respond(request_id, {"content": [{"type": "text", "text": text}],
                             "structuredContent": data, "isError": is_error})
    finally:
        with requests_lock:
            requests.pop(request_id, None)


def resource():
    return {"uri": MONITOR_URI, "name": "claude_castor_monitor", "title": "Claude Monitor", "mimeType": MONITOR_MIME}


def handle_message(message):
    global log_level
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        rpc_error(None, -32600, "Invalid Request")
        return
    method, request_id = message["method"], message.get("id")
    if "id" in message and type(request_id) not in (str, int):
        rpc_error(None, -32600, "Invalid request id")
        return
    params = message.get("params", {})
    if not isinstance(params, dict):
        if request_id is not None:
            rpc_error(request_id, -32602, "params must be an object")
        return
    if request_id is None:
        if method == "notifications/cancelled":
            target = params.get("requestId")
            if type(target) in (str, int):
                with requests_lock:
                    entry = requests.get(target)
                    if entry is not None:
                        entry[1].set()
        return

    if method == "initialize":
        protocol = params.get("protocolVersion")
        respond(request_id, {
            "protocolVersion": protocol if protocol in PROTOCOL_VERSIONS else "2025-11-25",
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "capabilities": {"tools": {}, "resources": {}, "logging": {}, "extensions": {APP_EXTENSION: {}}},
            "instructions": ("Delegate trusted implementation through claude_dispatch or claude_resume. "
                             "Yield for Antigravity's wakeup. Open Claude Monitor on request."),
        })
    elif method == "ping":
        respond(request_id, {})
    elif method == "tools/list":
        respond(request_id, {"tools": TOOL_DEFINITIONS})
    elif method == "resources/list":
        respond(request_id, {"resources": [resource()]})
    elif method == "resources/templates/list":
        respond(request_id, {"resourceTemplates": []})
    elif method == "resources/read":
        if params.get("uri") != MONITOR_URI:
            rpc_error(request_id, -32002, "Resource not found")
            return
        path = Path(os.environ.get("CLAUDE_CASTOR_MONITOR_HTML") or BASE_DIR / "monitor.html").expanduser()
        try:
            html = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            rpc_error(request_id, -32002, f"Could not read Claude Monitor HTML: {exc}")
            return
        respond(request_id, {"contents": [{"uri": MONITOR_URI, "mimeType": MONITOR_MIME,
                                           "text": html, "_meta": {"ui": {"prefersBorder": False}}}]})
    elif method == "logging/setLevel":
        level = params.get("level")
        if level not in LOG_LEVELS:
            rpc_error(request_id, -32602, "Unknown logging level")
        else:
            log_level = level
            respond(request_id, {})
    elif method == "tools/call":
        name, args = params.get("name"), params.get("arguments", {})
        extras = params.get("_meta", {})
        token = extras.get("progressToken") if isinstance(extras, dict) else None
        if not isinstance(name, str) or name not in SCHEMAS or not isinstance(args, dict):
            rpc_error(request_id, -32602, "Expected a known tool name and object arguments")
        elif token is not None and type(token) not in (int, str):
            rpc_error(request_id, -32602, "progressToken must be a string or integer")
        else:
            with requests_lock:
                if request_id in requests:
                    rpc_error(request_id, -32600, "Request id already in use")
                    return
                cancel = threading.Event()
                thread = threading.Thread(target=call_tool, args=(request_id, name, args, token, cancel))
                requests[request_id] = thread, cancel
                thread.start()
    else:
        rpc_error(request_id, -32601, f"Method not found: {method}")


def shutdown(_signal, _frame):
    raise SystemExit(0)


def main():
    utf8_stdio()
    for name in ("SIGTERM", "SIGINT"):
        signum = getattr(signal, name, None)
        if signum is not None:
            signal.signal(signum, shutdown)
    try:
        for line in sys.stdin.buffer:
            if not line.strip():
                continue
            try:
                message = json.loads(line, parse_constant=reject_constant)
            except (ValueError, UnicodeError):
                rpc_error(None, -32700, "Parse error")
                continue
            handle_message(message)
    finally:
        stopping.set()
        with requests_lock:
            pending = list(requests.values())
        for _, cancel in pending:
            cancel.set()
        for thread, _ in pending:
            thread.join()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
