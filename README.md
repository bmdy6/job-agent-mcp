# job-agent

Anti-ban macOS job-search MCP with zero-LLM deterministic delivery, modular 1-page resume tailoring, redacted dashboard, and 40 tools for Codex and Claude Code.

[简体中文](README.zh-CN.md) · [Quickstart](docs/en/quickstart.md) · [Config example](config.example.yaml) · [Modular resume template](truth-blocks.example.yaml) · [Tool reference](docs/en/usage.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/readme/dashboard-dark.png">
  <img src="docs/readme/dashboard-light.png" alt="Redacted offline HTML dashboard rendered by job-agent dashboard --redact using synthetic data" width="520">
</picture>

Offline redacted dashboard rendered by `job-agent dashboard --redact` from synthetic demo data; no live applications or model calls. [Source and reproduction](docs/images/SOURCES.md).

## Quick start (5 minutes to local ready)

Built for **macOS + [Ego Lite](https://lite.ego.app/) + Codex / Claude Code** with Python 3.10+, Git and uv. These commands run local setup and diagnostics only.

```sh
git clone https://github.com/bmdy6/job-agent-mcp.git
cd job-agent-mcp
uv sync --project mcp --frozen
export JOB_AGENT_HOME="$(mktemp -d)"
uv run --project mcp --frozen job-agent init && uv run --project mcp --frozen job-agent doctor --pretty
```

Try the offline demo: `uv run --project mcp --frozen python examples/offline-demo.py`. These commands use synthetic data. They do not start a browser, call a paid API, or send notifications.

**Turn it into your own daily setup in 4 steps:**
1. **Pick a persistent data folder** (e.g. `export JOB_AGENT_HOME="$HOME/.job-agent"`), run `job-agent init`, and copy starter settings from [examples/mac-starter.yaml](examples/mac-starter.yaml) or [config.example.yaml](config.example.yaml) (never commit `$JOB_AGENT_HOME` to Git).
2. **Add your resume & modular blocks**: save your Markdown resume and optionally copy [truth-blocks.example.yaml](truth-blocks.example.yaml) to `$JOB_AGENT_HOME/truth-blocks.yaml` to build 1-page general/tailored PDFs with `job-agent tailor build --preset general --out-dir "$JOB_AGENT_HOME/out"`.
3. **Register MCP in Codex or Claude Code**: copy one entry from `$JOB_AGENT_HOME/mcp-clients.json` (see [direct registration](docs/en/usage.md#register-with-codex--claude-code) and [Quickstart](docs/en/quickstart.md)).
4. **Enable one platform at a time**: sign in on [Ego Lite](https://lite.ego.app/), run `job-agent doctor --live-probe --platform boss`, then turn on collection, delivery, or reply monitoring only after verification.

## Core design: anti-ban, modular & low-maintenance

- **Zero-LLM collection, filtering and delivery.** Scraping, rule filtering (shared city allowlist, title/salary/company gates), human-paced delivery and original-site receipt checks run in deterministic Python—never letting an LLM blindly click live pages; models are optional for JD scoring, reply drafts, or S-tier tailoring.
- **Human pacing, fail-closed receipts and circuit breakers.** Per-platform golden-hour windows, rate limits and rest cycles (conservative pacing on 51job); uncertain outcomes stay `unverified` without auto-resend; risk/redirect pauses use half-open exponential backoff (`2h → 4h → 8h → 24h`) without blocking other platforms.
- **Modular 1-page resume blocks & human review gate.** Manage verified experiences, skills and city availability rules in one YAML truth source ([truth-blocks.example.yaml](truth-blocks.example.yaml)); opt-in vertical skills (e.g. voice engineering) stay isolated from generic resumes and activate only when matched by a target JD. Exports A4 PDF with `pypdf` 1-page enforcement, `pdftoppm` PNG preview and SHA-256 tamper verification.
- **Low-maintenance unattended operation.** Three-layer config with built-in city codes ([config.example.yaml](config.example.yaml)), `weekend_daily_limit: 0`, 21:00 daily Telegram evening report, burst-merged HR intent cards with direct chat links, and atomic runtime deployment/rollback.

## Why MCP? 40 built-in tools at a glance

Scheduled collection, paced delivery and reply monitoring need zero LLM calls. **The local MCP server is the control plane for Codex and Claude Code**: query saved JDs, inspect funnels, change runtime modes, or review batches in chat while every browser effect stays inside the deterministic engine behind explicit owner confirmation.

| Group | Representative tools (40 total; see [Tool reference](docs/en/usage.md)) | Purpose |
| --- | --- | --- |
| Job pool & JD queries | `search_jobs`, `get_job`, `jd_requirements`, `greeting_targets` | Search local jobs, full JDs and extracted requirements |
| Review & paced delivery | `preview_greetings`, `send_greetings`, `delivery_status`, `stop_delivery`, `resume_delivery_status` | Preview batches and receipts; sending requires explicit confirmation |
| Collection, scoring & monitor | `check_collection`, `start_collection`, `preview_scoring`, `start_scoring`, `start_reply_monitor`, `reply_monitor_status` | Start/stop per-platform collection or monitor; preview optional LLM scoring |
| Funnel, interviews & dashboard | `briefing`, `funnel_stats`, `greeting_stats`, `interview_schedule`, `dashboard` | Inspect conversion funnel, reply rates, interviews and offline HTML dashboard |
| Runtime mode & config | `command` (`status/today/pause/resume/only_reply`), `setup_check`, `get_settings`, `update_settings` | Pause/resume/only-reply in chat, run capability checks, preview config edits |
| Personal context & history | `profile`, `resume_import`, `experience_*`, `company_get` / `company_save`, `log_event` | Manage local resume text, experience notes, company briefs and events |

## Platform capabilities

| Platform | Collect | Apply | Reply Monitor | Status |
| --- | --- | --- | --- | --- |
| BOSS (`boss`) | Yes | Communication receipt | Yes | verified |
| Zhilian (`zhilian`) | Yes | Application; message/attachment tracked separately | Yes | verified |
| 51job (`51job`) | Yes | Application + specified attachment; no greeting | Yes | verified |
| Nowcoder (`nowcoder`) | Yes | Default online resume; formal receipt, no greeting | Yes | verified |
| Liepin (`liepin`) | Yes | Blocked: formal resume flow unverified | Yes | blocked |

> Status is delivery maturity, not platform endorsement. Maimai (`maimai`) supports experimental public directory collection and opt-in read-only Web Chat reply monitoring (off by default; delivery remains App-only).

## Architecture at a glance

```mermaid
flowchart LR
    A[Codex / Claude Code] --> B[Local MCP server · 40 tools]
    B --> C[SQLite job pool & receipts]
    B --> D[Batch preview + owner confirmation]
    D --> E[Deterministic Python worker + paced Ego Lite]
    E --> F[Fail-closed original-site receipt check]
    F --> C
    T[truth-blocks.yaml] --> M[Modular 1-page PDF + PNG preview]
    M --> D
    C --> G[Telegram intent cards / 21:00 report / Redacted dashboard]
```

Export a public redacted snapshot with `job-agent dashboard --redact --out demo.html` to hide companies, titles, messages and links. See [Architecture](docs/en/architecture.md) and [中文架构说明](docs/architecture.md).

## References

| Need | Start here |
| --- | --- |
| Install, Ego Lite & MCP registration | [Quickstart](docs/en/quickstart.md), [direct registration](docs/en/usage.md#register-with-codex--claude-code), [minimal starter](examples/mac-starter.yaml) |
| Config, 40 tools & skills | [Config example](config.example.yaml), [Modular resume blocks](truth-blocks.example.yaml), [Tool reference](docs/en/usage.md), [skills](skills/README.md) |
| Architecture, tailoring & monitor | [Architecture](docs/en/architecture.md), [Tiering & tailoring](docs/tailor.md), [Daily behavior](docs/en/daily.md), [monitoring](docs/en/monitor.md) |
| Deploy, rollback & privacy recovery | [Deployment](docs/en/deploy.md), [settings](docs/en/settings.md), [Privacy & three-ledger recovery](docs/privacy.md) |

## FAQ

**Why macOS + Ego Lite only?** This project optimizes for anti-ban reliability and low maintenance on one verified stack rather than chasing broad compatibility layers. Live browser flows and `launchd` require macOS + Ego Lite; Linux is CI-verified for local MCP queries and the [offline demo](docs/en/offline.md); native Windows is unsupported (POSIX locks required).

**Does collection or delivery consume LLM tokens?** No. Core collection, rule filtering, paced delivery, receipt checks and rule-based reply classification use zero LLM calls; model APIs are optional for JD scoring, S-tier tailoring, or draft replies.

**What notification channels are built in?** Built-in Telegram (intent badges, salary/weekend extraction, burst merge, direct chat links, 21:00 daily evening report) and webhooks (including WeCom). Personal WeChat requires an external gateway.

## Contributing, Security & License

See [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md) and the [MIT License](LICENSE). Run the offline test and property-based test suite on isolated data ([test guide](docs/en/usage.md#tests)) and never commit resumes, secrets, private chats or databases.
