[English](README.md) · **简体中文**

# Claude Castor

Claude Castor 让 **Antigravity 中的 Gemini** 负责架构设计和审查，由本地 **Claude Code CLI** 执行实现任务。项目包含异步 MCP stdio 服务、编排技能、实时监控和遥测工具，仅使用 Python 标准库。

**项目致谢：** 本项目受 [JAY201368/codex-castor](https://github.com/JAY201368/codex-castor) 启发，沿用其架构与后台委派流程，并针对 Claude Code 会话与 `stream-json` 事件做了适配。

## 快速开始

Claude Castor 支持 **macOS、Linux 和原生 Windows**。WSL2 也可按 Linux 步骤安装。请准备 **Python 3.9+**、**Git**、已登录且为近期版本的 **Claude Code CLI**（`claude`）以及 **Antigravity**。

### macOS 和 Linux

```sh
git clone https://github.com/JALin2000/claude-castor.git && cd claude-castor && ./scripts/install.sh
```

重新加载 Antigravity，再从仓库目录运行检查。

```sh
python3 scripts/doctor.py
```

### Windows（PowerShell）

```powershell
git clone https://github.com/JALin2000/claude-castor.git; cd claude-castor; .\scripts\install.ps1
```

也可在仓库目录直接运行 `python scripts/install.py`。重新加载 Antigravity 后，运行 `python scripts/doctor.py` 检查安装。如果 Windows 上的 Python 命令是 `python`，下文示例中的 `python3` 也可替换为 `python`。

让 Gemini 使用 `claude-orchestrator` 技能委派一项范围明确的实现工作。Claude 返回结果时，Antigravity 会唤醒 Gemini。通过工具或 Antigravity 应用面板打开 **Claude Monitor** 即可查看会话进度。参阅 [Antigravity MCP 文档](https://antigravity.google/docs/mcp/)和 [Claude Code CLI 参考](https://code.claude.com/docs/en/cli-reference)。

### 安装选项

| 选项 | 用途 |
| --- | --- |
| `--symlink` | 将安装文件链接到仓库，便于开发。Windows 需要创建符号链接的权限，例如启用开发人员模式。 |
| `--gemini-dir PATH` | 指定 Gemini 根目录。运行 Doctor 时也需传入同一选项。本地工具可用 `--state-dir PATH/claude-castor`。 |
| `--python PATH`、`--claude-bin PATH` | 指定集成使用的可执行文件。 |
| `--skip-gemini-md` | 跳过全局协作说明。 |
| `--dry-run` | 预览改动。 |
| `--install-statusline` | 在 Antigravity CLI 自带状态栏下方显示 Claude 状态。 |
| `--force-statusline` | 安装时替换现有自定义状态栏。若卸载时该设置仍属于 Claude Castor，则恢复原值。 |
| `--uninstall` | 移除集成并保留任务历史。 |
| `--uninstall --purge-state` | 同时删除所选 Gemini 根目录下的状态。清除前请先清理托管工作树；单独指定的外部状态目录会保留。 |

安装器合并 Gemini 根目录下的 `config/mcp_config.json`、`config/hooks.json` 和 `GEMINI.md`。修改 JSON 配置时会创建 `.claude-castor.bak` 备份。运行文件安装到 `config/claude-castor/`，技能安装到 `config/skills/claude-orchestrator/SKILL.md`。手动配置时，可根据 [MCP 配置示例](config/mcp_config.example.json)替换路径并合并服务条目，再加载[全局协作说明](config/GEMINI.md)和[编排技能](skills/claude-orchestrator/SKILL.md)。

### 与 Codex Castor 共存和切换

Claude Castor 与 Codex Castor 可以同时运行。两套集成分别使用各自的 MCP 服务名、工具名、钩子键、全局说明标记、安装目录和状态目录。使用对应的编排技能或 MCP 工具来选择 worker。可选的 Antigravity CLI 状态栏只有一个自定义命令槽位。

若只想启用一个 worker，可在 Antigravity 的 **… → MCP Servers** 中停用另一个服务。某些客户端的入口是 **Settings → Installed MCP Servers**。如果也想移除 Claude Castor 的全局说明和钩子，可在其仓库中运行以下命令，然后重新加载 Antigravity。

```sh
python3 scripts/install.py --uninstall
```

该命令保留 Claude 的任务历史和 Codex Castor 的集成。若要移除 Codex Castor，请在它自己的仓库中执行相应的卸载命令。参阅 [Antigravity MCP 设置](https://antigravity.google/docs/mcp/)。

## MCP 工具

七个工具均启用 `eager: true`。后台模式由 Antigravity 读取 MCP 配置后应用。

| 工具 | 后台模式 | 参数与用途 |
| --- | --- | --- |
| `claude_dispatch` | `always` | 绝对路径 `workdir`，以及 `spec` 或 `spec_file`。可选 `task_id`、`title`、`model`、`reasoning_effort`（别名 `effort`）、`use_worktree`、`base_ref`（默认 `HEAD`）和 `extra_writable_dirs`。 |
| `claude_resume` | `always` | 指定 `task_id`，或同时指定 `session_id` 和绝对路径 `workdir`。提供 `feedback` 或 `feedback_file`，可选 `model` 和 `reasoning_effort`（别名 `effort`）。 |
| `claude_feedback` | `off` | 指定 `task_id`，按需提供 `rating`（1–5 分）、`verdict`（`accepted`、`rework`、`partial`、`rejected`、`abandoned`）、`tags`、`notes` 或 `user_first_prompt`。用 `round` 为指定轮次记录首条回复。 |
| `claude_status` | `off` | 用 `task_id` 查看单个会话，或用 `limit` 限制列表长度（默认 20）。 |
| `claude_cancel` | `off` | 按 `task_id` 取消任务。macOS 和 Linux 向进程组发送 `SIGTERM`，等待宽限期后用 `SIGKILL` 终止残留进程。Windows 使用 `taskkill /T /F` 请求终止进程树。 |
| `claude_cleanup_worktree` | `off` | 按 `task_id` 移除托管工作树。可选 `delete_branch` 和 `force`，默认均为 false。强制清理可丢弃改动及删除未合并分支。 |
| `claude_monitor` | `off` | 打开 MCP App 或返回快照。可选 `limit`（默认 20）、`task_id` 和 `include_detail`。 |

## 协作流程

1. Gemini 编写自包含的任务说明，写明范围、相关文件、要求和验收命令。调用工具时为 Antigravity 的 `toolSummary` 加上 `[<model>·<effort>]` 前缀，例如 `[sonnet·medium] 实现导入校验`。
2. 派发任务。同一 Git 仓库有多个并行 worker 时，每个任务应使用自己的托管工作树。Git 会从指定基准创建 `claude/<task_id>` 分支和独立检出目录。
3. **等待后台唤醒。** Gemini 结束当前轮次或处理独立工作，避免主动轮询和设置定时器。监控应用和终端面板可独立刷新。
4. Gemini 查看实际差异，在返回的工作目录里独立运行验收。若需返工，针对审查发现的问题恢复原会话并等待下一次返回。
5. 记录评价并集成验收通过的改动，在集成完成或明确决定丢弃后清理工作树。

MCP 服务在 worker 运行期间继续读取 JSON-RPC 请求。任务说明与返工反馈通过 UTF-8 stdin 交给 Claude。运行时事件提供会话、活动、用量和有效配置。各字段依次取运行时事件、显式工具参数、上一轮、项目的 `.claude/settings.local.json` 或 `.claude/settings.json`，最后是用户的 `~/.claude/settings.json`。只有显式传入的模型和推理强度会作为参数交给 CLI。支持的强度取决于模型。参阅 [Claude Code 设置文档](https://code.claude.com/docs/en/settings)。

每次交接包含[六字段报告](mcp/report.schema.json)、Git 状态及差异统计、单轮和累计指标以及产物路径。服务优先读取结构化输出，其次解析最终文本里的普通或代码块 JSON，最后用返回文本或 stderr 生成报告。若要接收实时事件，可传入 MCP `_meta.progressToken`，或把 MCP 日志级别设为 `info` 或 `debug`。

## 监控与遥测

- **Claude Monitor** 位于 `ui://claude-castor/monitor.html`，提供最近会话、各轮详情、活动、提示词、报告、内嵌反馈和取消操作。分析按模型和推理强度分组。运行时每秒刷新，空闲时每八秒刷新。
- **终端面板** 使用 `python3 scripts/watch.py`。用 `python3 scripts/watch.py --follow [TASK_ID]` 跟踪某个任务的事件。快照模式支持 `--once` 和 `--json`。
- **PreInvocation 钩子** 在 Antigravity 提供所需记录时捕获 Claude 轮次后的第一条用户回复，并在后台唤醒时显示轮次指标。可选的 CLI 状态栏在空闲时保持静默。参阅 [Antigravity 钩子](https://antigravity.google/docs/hooks/)和 [CLI 状态栏](https://antigravity.google/docs/cli/statusline/)。

```sh
python3 scripts/analytics.py summary --model sonnet --effort medium --json
python3 scripts/analytics.py backfill
python3 scripts/analytics.py feedback TASK_ID --rating 5 --verdict accepted
python3 scripts/analytics.py export --md ./evaluation.md --csv ./evaluation.csv
```

所有分析子命令都接受 `--state-dir`。回填从任务产物重建记录并保留反馈。分析统计已结束的会话，排除状态为失败的任务。输入 token 对应 Claude 的未缓存输入字段，缓存输入由缓存读取和缓存创建相加得出，总计包含未缓存输入、缓存输入和输出。CLI 返回费用时按美元记录。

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

| 环境变量 | 用途 |
| --- | --- |
| `CLAUDE_BIN` | 指定 Claude CLI 可执行文件或 Windows 上的 `.cmd` / `.bat` 启动脚本。自动查找优先检查 `PATH`。macOS 和 Linux 还会检查 `/opt/homebrew/bin`、`/usr/local/bin`、`~/.local/bin` 和 `~/.npm-global/bin`。Windows 还会检查 `%USERPROFILE%\.local\bin`、`%APPDATA%\npm`、`%LOCALAPPDATA%\Programs\claude` 和 `%LOCALAPPDATA%\AnthropicClaude`。 |
| `CLAUDE_CASTOR_STATE_DIR` | 覆盖服务及本地工具使用的状态根目录。 |
| `CLAUDE_CASTOR_MONITOR_HTML` | 覆盖 MCP App 的 HTML 资源文件。 |

## 权限与本地数据

服务使用 `--dangerously-skip-permissions` 启动 Claude Code。请仅对可信提示词和仓库启用该集成，并确保 worker 可使用当前账户的文件和凭据权限。Git 工作树提供独立的检出目录以便审查，Claude 仍以当前账户权限运行。任务提示词、原始事件和捕获的用户回复会以明文保存在本地。请妥善保管这些产物和分析导出。

## 开发与测试

```sh
python3 -m unittest discover -s tests -v
python3 scripts/doctor.py --repo-only
```

测试使用离线模拟 Claude CLI、临时 Git 仓库、状态目录和 Gemini 配置。Doctor 的仓库模式会检查项目文件，并使用临时状态进行真实的 stdio 握手。未安装 Claude CLI 时，该模式会显示警告。

[MIT 许可证](LICENSE)
