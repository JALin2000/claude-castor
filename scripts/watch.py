#!/usr/bin/env python3
"""Show a terminal dashboard or follow raw Claude activity for one task."""

import argparse
import json
import sys
import time
from pathlib import Path

from statusline import describe, load_tasks, safe_text
import telemetry
from claude_stream import activities, decode_event
from platform_support import utf8_stdio


def dashboard(tasks):
    active = sum(task.get("status") in telemetry.LIVE for task in tasks)
    lines = [f"Claude Castor · {active} active · {len(tasks)} total", ""]
    for task in tasks:
        status = safe_text(task.get("status") or "unknown")
        lines.append(f"{status:>11}  {describe(task)}")
    if not tasks:
        lines.append("No Claude sessions yet.")
    return "\n".join(lines)


def follow(args):
    chosen = None
    offsets = {}
    while True:
        tasks = load_tasks(args.state_dir)
        if chosen is None:
            if args.follow == "":
                task = next((task for task in tasks if task.get("status") in telemetry.LIVE), tasks[0] if tasks else None)
            else:
                task = next((task for task in tasks if task.get("task_id") == args.follow), None)
            if task is None:
                raise ValueError("No task to follow" if not args.follow else f"Task not found: {args.follow}")
            chosen = task["task_id"]
            print(f"Claude Castor · {safe_text(chosen)}", flush=True)
        else:
            task = next((task for task in tasks if task.get("task_id") == chosen), None)
            if task is None:
                raise ValueError(f"Task was removed: {chosen}")
        for number in range(1, task["round"] + 1):
            path = args.state_dir / "tasks" / chosen / f"events-r{number}.jsonl"
            try:
                with path.open("rb") as stream:
                    stream.seek(offsets.get(number, 0))
                    for line in stream:
                        if not line.endswith(b"\n") and task.get("status") in telemetry.LIVE:
                            break
                        offsets[number] = stream.tell()
                        for kind, title, body in activities(decode_event(line)):
                            text = f"r{number} · {safe_text(title)}"
                            if body:
                                text += " · " + safe_text(body)
                            print(text, flush=True)
            except FileNotFoundError:
                continue
        if task.get("status") not in telemetry.LIVE:
            usage = task.get("total_usage") or {}
            cost = task.get("total_cost_usd")
            tokens = usage.get("total_tokens")
            metrics = [f"{tokens:,} tokens"] if type(tokens) is int else []
            if type(cost) in (int, float):
                metrics.append(f"${cost:.4f}")
            print(" · ".join([safe_text(task.get("status")), *metrics]), flush=True)
            return
        time.sleep(args.interval)


def main():
    utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=telemetry.default_state_root())
    parser.add_argument("--follow", nargs="?", const="", metavar="TASK_ID")
    parser.add_argument("--once", action="store_true", help="Print one dashboard snapshot")
    parser.add_argument("--json", action="store_true", help="Print one snapshot as JSON")
    parser.add_argument("--interval", type=float, default=1.0)
    args = parser.parse_args()
    if not 0 < args.interval <= 60:
        parser.error("--interval must be positive and at most 60 seconds")
    if args.follow is not None and (args.once or args.json):
        parser.error("--follow cannot be combined with --once or --json")
    args.state_dir = args.state_dir.expanduser()
    try:
        if args.follow is not None:
            follow(args)
        elif args.json:
            print(json.dumps({"tasks": load_tasks(args.state_dir)}, indent=2))
        elif args.once or not sys.stdout.isatty():
            print(dashboard(load_tasks(args.state_dir)))
        else:
            while True:
                print("\033[2J\033[H" + dashboard(load_tasks(args.state_dir)), flush=True)
                time.sleep(args.interval)
    except KeyboardInterrupt:
        return
    except (ValueError, OSError) as exc:
        parser.exit(1, f"watch: {exc}\n")


if __name__ == "__main__":
    main()
