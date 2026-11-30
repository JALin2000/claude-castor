**English** · [简体中文](README.zh-CN.md)

# Claude Castor

Claude Castor connects **Gemini in Antigravity** as architect and reviewer with **Claude Code CLI** as a local implementation worker. It includes an asynchronous MCP stdio server, orchestration skill, live monitor, and telemetry tools. The project uses only the Python standard library.

**Credit:** Inspired by and adapted from [JAY201368/codex-castor](https://github.com/JAY201368/codex-castor). Claude Castor carries over its architecture and background delegation workflow and uses Claude Code sessions and `stream-json` events.

## Quickstart

Claude Castor supports **macOS, Linux, and native Windows**. WSL2 also works with the Linux instructions. You need **Python 3.9+**, **Git**, a current and logged-in **Claude Code CLI** (`claude`), and **Antigravity**.

### macOS and Linux

```sh
git clone https://github.com/JALin2000/claude-castor.git && cd claude-castor && ./scripts/install.sh
```

Reload Antigravity, then verify the installation from the checkout.

```sh
python3 scripts/doctor.py
```

### Windows (PowerShell)

```powershell
git clone https://github.com/JALin2000/claude-castor.git; cd claude-castor; .\scripts\install.ps1
```

You can also run `python scripts/install.py` directly from the checkout. Reload Antigravity, then run `python scripts/doctor.py`. Use `python` in place of `python3` in the examples below if that is how Python is installed on Windows.

Ask Gemini to use the `claude-orchestrator` skill for a scoped implementation task. Antigravity wakes Gemini when Claude returns the result. Open **Claude Monitor** from the tool or in Antigravity’s app panel to follow the session. For platform setup and Claude flags, see [Antigravity MCP](https://antigravity.google/docs/mcp/) and the [Claude Code CLI reference](https://code.claude.com/docs/en/cli-reference).

### Installer options

| Flag | Effect |
| --- | --- |
| `--symlink` | Link installed artifacts to the checkout for development. Windows requires permission to create symlinks, for example through Developer Mode. |
| `--gemini-dir PATH` | Use an alternative Gemini root. Pass the same flag to Doctor. Local toolkit commands can use `--state-dir PATH/claude-castor`. |
| `--python PATH`, `--claude-bin PATH` | Select the executables used by the integration. |
| `--skip-gemini-md` | Skip changes to global instructions. |
| `--dry-run` | Preview changes. |
| `--install-statusline` | Install an optional Claude status line below the built-in CLI status bar. |
| `--force-statusline` | Replace an already configured custom status line when installing this option. Uninstall restores the saved setting if Claude Castor still owns it. |
| `--uninstall` | Remove the integration and keep task history. |
| `--uninstall --purge-state` | Also remove the state directory under the selected Gemini root. Clean up managed worktrees before purging. A separately configured external state directory is preserved. |

The installer merges `config/mcp_config.json`, `config/hooks.json`, and `GEMINI.md` under the Gemini root. It uses `.claude-castor.bak` copies for changed JSON settings and places the runtime files under `config/claude-castor/` and the skill at `config/skills/claude-orchestrator/SKILL.md`. For manual MCP setup, start with [`config/mcp_config.example.json`](config/mcp_config.example.json), substitute your paths, then merge the server entry. Use [the global protocol](config/GEMINI.md) and [the skill](skills/claude-orchestrator/SKILL.md) for orchestration.

### Coexistence and switching

Claude Castor and Codex Castor can run side by side. Each has its own MCP server, tool names, hook key, global instruction markers, install directory, and runtime state. Choose a worker through its orchestration skill or MCP tools. The optional Antigravity CLI status line has one custom command slot.

To enable only one worker, open Antigravity’s **… → MCP Servers** menu (or **Settings → Installed MCP Servers**, depending on the surface) and disable the other server. To remove Claude Castor’s instructions and hook as well, run this from its checkout and reload Antigravity.

```sh
python3 scripts/install.py --uninstall
```

This preserves Claude task history and the Codex Castor integration. Use the equivalent command from the Codex Castor checkout to remove that integration. [Antigravity MCP settings](https://antigravity.google/docs/mcp/)

## MCP tools

All seven tools are eager. Antigravity applies the background settings in the MCP config.

| Tool | Background | Arguments and use |
| --- | --- | --- |
| `claude_dispatch` | `always` | Absolute `workdir` and `spec` or `spec_file`. Optional `task_id`, `title`, `model`, `reasoning_effort` (alias `effort`), `use_worktree`, `base_ref` (defaults to `HEAD`), and `extra_writable_dirs`. |
| `claude_resume` | `always` | `task_id` or `session_id` plus its absolute `workdir`, and `feedback` or `feedback_file`. Optional `model` and `reasoning_effort` (alias `effort`). |
| `claude_feedback` | `off` | `task_id` and any of `rating` (1–5), `verdict` (`accepted`, `rework`, `partial`, `rejected`, `abandoned`), `tags`, `notes`, and `user_first_prompt`. Use `round` to target a first reply to a specific round. |
| `claude_status` | `off` | Optional `task_id` for one session or `limit` for a list (default 20). |
| `claude_cancel` | `off` | `task_id`. On macOS and Linux, sends `SIGTERM` to the process group and escalates to `SIGKILL` after a grace period. On Windows, requests process-tree termination with `taskkill /T /F`. |
| `claude_cleanup_worktree` | `off` | `task_id`, optional `delete_branch` and `force` (both default to false). Force can discard local changes and delete an unmerged branch. |
| `claude_monitor` | `off` | Open the MCP App or read a snapshot. Optional `limit` (default 20), `task_id`, and `include_detail` for the selected session. |

## Collaboration workflow

1. Gemini writes a self-contained spec with scope, relevant paths, requirements, and verification commands. Prefix the dispatch `toolSummary` with `[<model>·<effort>]`, such as `[sonnet·medium] Implement import validation`.
2. Dispatch the spec. Use a managed worktree for each concurrent worker on the same repository. Git creates branches named `claude/<task_id>` from the selected base, so changes for different workers start in separate checkouts.
3. **Yield for the background result.** Gemini avoids polling and timers. The monitor and terminal dashboard can refresh without model calls.
4. Gemini reviews the actual diff and runs its own acceptance checks in the returned working directory. If the work needs revisions, resume the same session with targeted feedback and wait for its next result.
5. Record evaluation and integrate verified changes. Clean up the worktree after integration or an explicit decision to discard it.

The MCP server keeps reading JSON-RPC while each worker runs. Prompts and feedback are sent to Claude over UTF-8 stdin. Runtime events update the session, activity, usage and effective settings. Each effective field resolves from the runtime stream, explicit tool arguments, the previous round, project `.claude/settings.local.json` or `.claude/settings.json`, then user `~/.claude/settings.json`. Only explicit model and effort arguments are forwarded as flags. Available effort levels depend on the model. [Claude Code settings](https://code.claude.com/docs/en/settings)

The handoff includes a [six-field report](mcp/report.schema.json), Git status and diff statistics, round and cumulative metrics, and artifact paths. The server checks structured output first, then plain or fenced JSON in the final text, then builds a report from the available result or stderr. For real-time notifications, pass `_meta.progressToken` on the MCP call or set MCP logging to `info` or `debug`.

## Monitoring and telemetry

- **Claude Monitor** at `ui://claude-castor/monitor.html` shows recent sessions, round details, activity, prompts and reports, inline feedback, and cancellation. Analytics groups results by model and effort. The app refreshes once per second while active and every eight seconds when idle.
- **Terminal** uses `python3 scripts/watch.py` for the dashboard and `python3 scripts/watch.py --follow [TASK_ID]` to stream events until a task settles. Use `--once` or `--json` for snapshots.
- **Hook** captures the first user reply after a Claude round when available in the Antigravity transcript and displays round metrics on background wakeup. Optional CLI status output stays silent when idle. [Antigravity hooks](https://antigravity.google/docs/hooks/) · [CLI status line](https://antigravity.google/docs/cli/statusline/)

```sh
python3 scripts/analytics.py summary --model sonnet --effort medium --json
python3 scripts/analytics.py backfill
python3 scripts/analytics.py feedback TASK_ID --rating 5 --verdict accepted
python3 scripts/analytics.py export --md ./evaluation.md --csv ./evaluation.csv
```

All analytics subcommands accept `--state-dir`. Backfill reconstructs records from task artifacts and preserves recorded feedback. Analytics aggregates settled sessions and excludes failed tasks. Input tokens reflect Claude’s uncached input field. Cached input is cache reads plus cache creation. Total tokens add uncached input, cached input, and output. Cost is reported in USD when the CLI supplies it.

```text
~/.gemini/claude-castor/
├── tasks/<task_id>/
│   ├── meta.json
│   ├── spec.md / feedback-r<N>.md
│   ├── events-r<N>.jsonl / stderr-r<N>.log
│   └── report-r<N>.json
├── worktrees/<task_id>/
├── hook_state/
└── telemetry.jsonl / telemetry.csv / report.md
```

| Environment variable | Use |
| --- | --- |
| `CLAUDE_BIN` | Select the Claude CLI executable or Windows `.cmd` / `.bat` launcher. Discovery checks `PATH` first. macOS and Linux also check `/opt/homebrew/bin`, `/usr/local/bin`, `~/.local/bin`, and `~/.npm-global/bin`. Windows also checks `%USERPROFILE%\.local\bin`, `%APPDATA%\npm`, `%LOCALAPPDATA%\Programs\claude`, and `%LOCALAPPDATA%\AnthropicClaude`. |
| `CLAUDE_CASTOR_STATE_DIR` | Override the runtime state root for the server and local tools. |
| `CLAUDE_CASTOR_MONITOR_HTML` | Override the MCP App’s HTML resource. |

## Permissions and local data

The server invokes Claude Code with `--dangerously-skip-permissions`. Use it with trusted prompts and repositories and run it under an account whose file and credential access you intend to expose to the worker. A Git worktree isolates a checkout for review. Claude still runs with your account’s permissions. Prompts, raw worker events, and captured user replies are stored locally in plaintext. Treat those artifacts and analytics exports as sensitive.

## Development

```sh
python3 -m unittest discover -s tests -v
python3 scripts/doctor.py --repo-only
```

Tests launch an offline mock Claude executable and use temporary Git repositories, state directories, and Gemini configuration. Repo-only Doctor checks the repository and performs a live stdio handshake with temporary state. An absent Claude CLI is reported as a warning in this mode.

[MIT License](LICENSE)
