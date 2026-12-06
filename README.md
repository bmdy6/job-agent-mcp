# job-agent

Anti-ban, low-maintenance local job-search MCP for macOS + Ego Lite — deterministic collection & human-paced delivery, fail-closed receipts, and 6-platform Telegram reply radar.

[简体中文](README.zh-CN.md) · [Quickstart](docs/en/quickstart.md) · [86-line Config](config.example.yaml) · [Agent reference](docs/en/usage.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/readme/dashboard-dark.png">
  <img src="docs/readme/dashboard-light.png" alt="Redacted offline HTML dashboard rendered by job-agent dashboard --redact using synthetic data" width="840">
</picture>

Offline redacted dashboard rendered by `job-agent dashboard --redact` from synthetic demo data; no live applications or model calls. [Source and reproduction](docs/images/SOURCES.md).

## Quick start

Opinionated for **macOS + [Ego Lite](https://lite.ego.app/) + Codex / Claude Code**. Requires Python 3.10+, Git and uv. These commands run local setup and diagnostics only—no background services, no live site access.

```sh
# 1. Install
git clone https://github.com/bmdy6/job-agent-mcp.git
cd job-agent-mcp
uv sync --project mcp --frozen

# 2. Initialize an isolated data home and inspect capabilities
export JOB_AGENT_HOME="$(mktemp -d)"
uv run --project mcp --frozen job-agent init
uv run --project mcp --frozen job-agent doctor --pretty

# 3. Check daily status (add --json for scripts)
uv run --project mcp --frozen job-agent status
```

Register one generated entry from `$JOB_AGENT_HOME/mcp-clients.json` with Codex or Claude Code, install and sign in on [Ego Lite](https://lite.ego.app/), and run the same workflow; see [Quickstart](docs/en/quickstart.md). Keep private paths and configs out of Git.

Try the offline demo: `uv run --project mcp --frozen python examples/offline-demo.py`.
These commands use synthetic data. They do not start a browser, call a paid API, or send notifications.

## Why anti-ban & low-maintenance by design

- **Zero-LLM deterministic collection & delivery.** Job scraping, rule filtering, human-paced delivery and receipt verification run in deterministic Python—never letting an LLM blindly click live pages. Model APIs are optional and used only for JD scoring or reply drafts.
- **Per-platform pacing, fail-closed receipts & in-batch circuit breakers.** Randomized reading dwells, intervals and rest windows (with dedicated conservative pacing for 51job); uncertain receipts stay `unverified` and are never auto-resent; consecutive delivery failures trip a per-platform circuit breaker without blocking other platforms.
- **Low-maintenance unattended operation.** Three-layer configuration builds static city codes into defaults so [config.example.yaml](config.example.yaml) stays 86 lines; supports `weekend_daily_limit: 0` (collect-only weekends), 30-minute `login_paused` auto-recovery probes during allowed hours, and burst-merged Telegram reply cards with intent badges and JD context.

**Safety boundaries:** sends require owner confirmation of the displayed batch; logins, captchas and risk-control challenges are always handed back to the owner.

## Platform capabilities

| Platform | Collect | Apply | Reply Monitor | Status |
| --- | --- | --- | --- | --- |
| BOSS (`boss`) | Yes | Communication receipt | Yes | verified |
| Zhilian (`zhilian`) | Yes | Application; message/attachment tracked separately | Yes | verified |
| 51job (`51job`) | Yes | Application + specified attachment; no greeting | Yes | verified |
| Nowcoder (`nowcoder`) | Yes | Default online resume; formal receipt, no greeting | Yes | verified |
| Liepin (`liepin`) | Yes | Blocked: formal resume flow unverified | Yes | blocked |

> Status is delivery maturity, not platform endorsement. Maimai (`maimai`) supports experimental public directory collection and **opt-in read-only Web Chat reply monitoring** (off by default; delivery remains App-only).

## Architecture at a glance

```mermaid
flowchart LR
    A[Codex / Claude Code] --> B[Local MCP service]
    B --> C[SQLite job pool & receipts]
    B --> D[Batch preview + owner confirmation]
    D --> E[Deterministic Python worker + paced Ego Lite]
    E --> F[Fail-closed original-site receipt check]
    F --> C
    C --> G[Telegram intent cards / Redacted dashboard]
```

The Agent handles decisions and reviews; deterministic Python workers execute collection, delivery and monitoring; Ego Lite performs browser actions. See [Architecture](docs/en/architecture.md) and [中文架构说明](docs/architecture.md).

Export a public redacted snapshot with `job-agent dashboard --redact --out demo.html` to hide companies, job titles, messages and links (default exports remain private).

## References

| Need | Start here |
| --- | --- |
| First install, Ego Lite & MCP registration | [Quickstart](docs/en/quickstart.md), [minimal starter](examples/mac-starter.yaml) |
| Slim config, tool reference & skills | [86-line config example](config.example.yaml), [Tool reference](docs/en/usage.md), [direct registration](docs/en/usage.md#register-with-codex--claude-code), [skills](skills/README.md) |
| Architecture, state & receipt contracts | [Architecture](docs/en/architecture.md), [中文架构](docs/architecture.md), [diagram](docs/images/architecture.zh-CN.svg) |
| Daily runs, monitoring & CLI commands | [Daily behavior](docs/en/daily.md), [monitoring](docs/en/monitor.md), [commands](docs/job-commands.md) |
| Versioned deploy, rollback & privacy recovery | [Deployment](docs/en/deploy.md), [settings](docs/en/settings.md), [Privacy & three-ledger recovery](docs/privacy.md) |

## FAQ and boundaries

**Why macOS + Ego Lite only?** This project optimizes for anti-ban reliability and low maintenance on one verified stack rather than chasing broad compatibility layers. Live browser flows and `launchd` schedules require macOS + Ego Lite. Linux is CI-verified for local MCP queries, scoring and the [offline demo](docs/en/offline.md); native Windows is unsupported (POSIX locks required).

**Does collection or delivery consume LLM tokens?** No. Core collection, rule filtering, paced delivery, receipt checks and rule-based reply classification run with zero LLM calls. Model APIs are optional and only invoked for JD scoring or suggested reply drafts.

**Must `doctor` be entirely green?** No. `job-agent doctor --pretty` checks local config and database first and reports per-capability readiness; live platform session checks require explicit opt-in probing.

**What notification channels are built in?** Built-in Telegram (intent badges, salary/weekend extraction, burst merge) and webhooks (including WeCom). Personal WeChat requires an external gateway.

## Contributing & Security

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md). Run tests against isolated data ([test guide](docs/en/usage.md#tests)) and never commit resumes, secrets, private chats or databases.

## License

Licensed under the [MIT License](LICENSE).
