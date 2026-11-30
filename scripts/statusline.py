#!/usr/bin/env python3
"""Show active Claude rounds below the built-in Antigravity CLI status line."""

import argparse
import datetime as dt
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE if (HERE / "telemetry.py").is_file() else HERE.parent / "mcp"))

import telemetry
from platform_support import utf8_stdio


def safe_text(value):
    return " ".join(re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(value or "")).split())


def load_tasks(state_root):
    tasks = []
    for path in (state_root / "tasks").glob("*/meta.json"):
        try:
            meta = telemetry.read_meta(path)
            if meta:
                if meta.get("status") in telemetry.LIVE and not telemetry.round_is_live(path.parent, meta):
                    meta["status"] = "interrupted"
                tasks.append(meta)
        except OSError:
            continue
    return sorted(tasks, key=lambda task: (task.get("round_started_at") or "", task.get("task_id") or ""), reverse=True)


def describe(task):
    tag = "·".join(safe_text(task.get(key) or "unknown") for key in ("effective_model", "effective_reasoning_effort"))
    activity = safe_text(task.get("current_activity"))
    start = task.get("round_started_at")
    duration = ""
    if start and task.get("status") in telemetry.LIVE:
        try:
            timestamp = dt.datetime.fromisoformat(start.replace("Z", "+00:00"))
            seconds = int(max(0, (dt.datetime.now(dt.timezone.utc) - timestamp).total_seconds()))
            duration = f" · {seconds // 60}:{seconds % 60:02d}"
        except (TypeError, ValueError):
            pass
    suffix = " · " + activity if activity else ""
    return f"{safe_text(task.get('task_id'))} r{task.get('round', 1)} · {tag}{duration}{suffix}"


def main():
    utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=telemetry.default_state_root())
    parser.add_argument("--max-lines", type=int, default=3)
    args = parser.parse_args()
    if args.max_lines < 1:
        parser.error("--max-lines must be positive")
    active = [task for task in load_tasks(args.state_dir.expanduser()) if task.get("status") in telemetry.LIVE]
    for task in active[:args.max_lines]:
        line = "Claude · " + describe(task)
        print(line if len(line) <= 160 else line[:159] + "…")
    if len(active) > args.max_lines:
        print(f"+{len(active) - args.max_lines} more Claude sessions")


if __name__ == "__main__":
    main()
