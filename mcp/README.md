# job-agent MCP

Local stdio server backed by the owned SQLite, collection, scoring, delivery and monitor services. `engine.backend` defaults to `own` and accepts only `own`.

From the repository root:

```bash
uv sync --project mcp --frozen
export JOB_AGENT_HOME="$(mktemp -d)"
uv run --project mcp --frozen job-agent init
uv run --project mcp --frozen job-agent doctor
```

Start here: [English quickstart](../docs/en/quickstart.md) · [中文上手](../docs/quickstart.md).
Configuration and tools: [reference](../docs/en/usage.md).
Browser-free examples: [offline usage](../docs/en/offline.md).

MCP exposes saved-job search and JD extraction, profile/briefing, experience and company files, application events/funnels, local resume text extraction, scoring, delivery, monitor control and notification testing. Every tool uses the audited dispatcher; private data stays under `$JOB_AGENT_HOME` (default `~/.job-agent`). Job IDs are string representations of owned SQLite row IDs.

Preview creates a private immutable batch. Show its complete platforms, actions, companies, jobs, greetings and attachment settings, then wait for explicit user confirmation before `send_greetings`. A token alone is never consent. Tokens persist across MCP restarts, expire within 30 minutes and are consumed once before starting the worker. Changed configuration or jobs require another preview. Real delivery also requires `engine.dry_run=false`, `engine.live_send_enabled=true`, enabled platforms and their preflight checks. Uncertain outcomes never retry automatically.

The engine owns rate limits, cooldowns, platform pauses and receipts. Background task state and stop markers live under `$JOB_AGENT_HOME/own-tasks/`. Stop applies to the current workflow; it does not stop unrelated collection or monitoring. Browser access uses the running Ego Lite with dedicated named spaces; shutdown retains the anchor and Agent ownership.

`preview_scoring` estimates paid requests locally. `start_scoring(confirm=true)` requires explicit authorization, then starts the configured provider worker. `scoring_runs` reads persisted results. Credentials use vault/env references; key values do not belong in YAML. Requests run serially without automatic retries. Native scores do not overwrite historic imported scores.

`job-agent monitor` reads the original platform conversations after separate authorization. `job-agent watch [--once] [--source replies]` only notifies from saved SQLite replies; it does not visit platform pages. Notifications default to disabled. Enabled Telegram channels receive deduplicated reply notifications and daily delivery summaries under the existing switches. Transport success followed by a crash before saving the receipt can still duplicate a notification.

Existing `kind=legacy_*` records, imported score metadata and source history remain in the owned store and keep participating in statistics. This change adds no database migration. Store-level historic funnels and service-level combined funnels retain their separate meanings.

Tests bootstrap a temporary `JOB_AGENT_HOME` when unset or pointing at production. Run a single module from `mcp/` with `python -m unittest tests.test_integration_service`; the installed MCP SDK owns the `mcp` package name. Test processes refuse production paths even if a test changes the environment later.

私有 Telegram 指令通过现有息壤 Hermes 网关接入。CLI `job-agent command status|today|pause|resume|only_reply [--json]` 与 MCP `command(action)` 共用数据库运行模式，不接收 Telegram updates，不清除平台风控暂停。详见 [指令与集成契约](../docs/job-commands.md)。

## Core installation and version identity / 核心安装与版本身份

The core contains CLI, stdio MCP, SQLite services and runtime resources. It does
not contain the Git deployer, launchd templates or a background-service installer.
Installing it starts no background service. macOS background deployment requires
the full repository and the separate reviewed deployment procedure.
核心包只提供 CLI/MCP；后台部署需要完整 Git 仓库和单独的部署流程。

Choose one reproducible installation:

```sh
# Locked source workspace: checkout a reviewed full commit (or existing release tag).
git clone https://github.com/bmdy6/job-agent-mcp.git
cd job-agent-mcp
git checkout --detach <full-reviewed-commit-or-existing-tag>
uv sync --project mcp --frozen
uv run --project mcp --frozen job-agent --version
uv run --project mcp --frozen job-agent-mcp

# Core directly from a fixed Git commit; uv tool keeps it separate from the workspace.
uv tool install 'git+https://github.com/bmdy6/job-agent-mcp.git@<full-reviewed-commit>#subdirectory=mcp'
job-agent --version
job-agent-mcp

# Or build and install a versioned wheel from that reviewed checkout.
uv build --project mcp --out-dir dist
uv tool install ./dist/job_agent_mcp-0.2.0-py3-none-any.whl
job-agent --version
job-agent-mcp
```

Replace angle-bracket values before running. A tag must already exist and resolve
to the reviewed commit; this change creates no tags and uploads nothing to PyPI.
Keep the wheel hash (`shasum -a 256 dist/*.whl`) with the reviewed commit.
Do not install mutable `main` as a fixed release. `uv sync --frozen` uses the
workspace's `uv.lock`; wheel and Git tool installs resolve the dependency ranges
in package metadata, without consuming that workspace lock. Pin dependencies in
a managed environment when identical dependency versions are required.
源码使用锁文件；wheel/工具安装按包依赖范围解析，不承诺与源码环境依赖完全相同。

Register the absolute path of `job-agent-mcp` (from `command -v job-agent-mcp`)
in the chosen MCP client, with a private absolute `JOB_AGENT_HOME`. It works from
outside the checkout. `python -m job_agent.server` and legacy `mcp/server.py`
registrations remain supported in their existing environments. Installation does
not initialize user data or grant collection, paid scoring or sending permission.

`job-agent --version` reports product version, `sdk`, `source`, `dirty` and `pid`.
MCP initialize reports the same product version in `serverInfo.version` and the
runtime banner in instructions, without adding tools or changing their schemas.
`source` is a verified checkout SHA or installer-recorded Git commit; a plain
wheel/sdist without Git provenance reports `unknown`. `dirty=unknown` means the
installed artifact's working-tree state cannot be verified. These fields never
include local paths, remote URLs or credentials. A dirty checkout is not an
immutable build; record its patch separately. The product version is not a Git SHA.
无 Git 信息时显示 unknown，不根据当前目录或 main 猜测源码身份。

After an upgrade, fully stop/disconnect the old MCP server and reconnect using
the same absolute executable and data directory. Compare CLI output and the new
initialize response: product/source should match the intended build and the PID
must identify the newly started process. An already connected server retains its
old identity until restarted, even if files on disk have changed. For rollback,
reinstall the saved wheel or previous reviewed commit and reconnect again; this
core packaging change performs no schema migration or production deployment.
升级后必须重连；CLI 是新进程，不能据此认定旧 MCP 进程已经更新。

## Release evidence (2026-12-01)

This date records a source/offline evidence review, not a new live-site test.
BOSS receipts establish communication; Zhilian/51job application, message and
attachment receipts remain separate. Liepin/Maimai delivery is blocked; Nowcoder
delivery is experimental and held in live batches. Site/account behavior can drift.
See the [platform evidence](https://github.com/bmdy6/job-agent-mcp/blob/main/docs/platforms/first-use.md).
[Contributing](https://github.com/bmdy6/job-agent-mcp/blob/main/CONTRIBUTING.md),
[security](https://github.com/bmdy6/job-agent-mcp/blob/main/SECURITY.md) and
[release/upgrade procedure](https://github.com/bmdy6/job-agent-mcp/blob/main/docs/releasing.md).
