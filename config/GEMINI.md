# Gemini and Claude Code collaboration

Use the `claude-orchestrator` skill when delegating implementation to Claude Code through `claude-castor`. Gemini owns architecture and requirements, writes the specification, and independently checks the diff and tests. Claude Code implements the specification in the selected local workspace.

- Start with `claude_dispatch`. Use `claude_resume` with the same task ID when review identifies rework. Prefix the Antigravity `toolSummary` with `[<model>·<effort>]`.
- Yield the turn or work on a separate task until Antigravity delivers the background result. Never poll status or the monitor, sleep, or start a timer to check for completion.
- Use a managed worktree per worker when concurrent tasks share a Git repository. Clean it up after integrating the work or deciding to discard it.
- Open `claude_monitor` or call `claude_status` on request. Use `claude_feedback` to record evaluation and `claude_cancel` to stop a running task when needed.
