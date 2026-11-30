---
name: claude-orchestrator
description: Delegate repository implementation from Gemini in Antigravity to Claude Code via Claude Castor, then independently review the result. Use for scoped features, fixes, refactors, and test work.
---

# Claude Orchestrator

Gemini owns requirements, design, dispatch, and independent acceptance. Claude Code implements the agreed scope and reports what changed. Use Claude Code in trusted workspaces because Castor starts it with permission prompts bypassed.

## Prepare and dispatch

1. Read the relevant code and establish the requested outcome, constraints, and acceptance criteria. Resolve product decisions before dispatch.
2. Write a self-contained Markdown spec with the goal, current behavior, expected behavior, relevant paths and interfaces, scope limits, and concrete verification commands. Explain any required compatibility and how to report blockers. Assume Claude cannot see this conversation.
3. Choose a model and an effort level that the installed CLI and model support. Start with `sonnet` and `medium` for routine work. Consider `opus` and `high` for cross-cutting design or difficult debugging, and `max` when the chosen model supports it and the task warrants the cost.
4. Call `claude_dispatch` with an absolute `workdir`, the spec or a Markdown file, and the selected model and `reasoning_effort`. Start the Antigravity `toolSummary` with `[<model>·<effort>]`, for example `[sonnet·medium] Add importer validation`. Set `use_worktree: true` for concurrent workers on the same Git repository and identify the intended `base_ref` when it differs from `HEAD`.

## Wait for Antigravity

**Zero polling.** After dispatch or resume, tell the user the worker has started. Yield the turn or do unrelated work until Antigravity delivers the background result. Never call `claude_status` or `claude_monitor` for routine waiting, sleep, or schedule polling timers. Open the monitor or take a one-off snapshot when the user asks.

## Review and close

1. Read the report and review the actual diff in the returned working directory. Check the scope and run acceptance tests independently. Treat any test result that you cannot verify as unverified.
2. If changes are needed, call `claude_resume` with the same `task_id` and concrete review feedback. Include evidence, expected behavior, and commands to recheck. Use the `[<model>·<effort>]` prefix again and yield until wakeup.
3. Report verified results and any remaining issues. Record explicit user evaluation through `claude_feedback` when provided. The PreInvocation hook captures the first reply where the host exposes it.
4. Integrate an accepted worktree using the project's Git workflow. Call `claude_cleanup_worktree` after the changes are integrated or the user has decided to discard them. Ask before using force to discard changes or delete an unmerged branch.
