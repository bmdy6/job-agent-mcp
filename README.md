# job-agent

[简体中文](README.zh-CN.md)

An MCP system for Claude Code / Codex to collect jobs, score saved JDs, prepare greetings and review applications on BOSS, Zhilian, Liepin and 51job. Reply monitoring can notify your own Telegram account. Live sending and daily automation are disabled by default; manual delivery requires a preview and your confirmation. A successful delivery requires an original-site receipt.

**Installing on your own Mac? Start with the [complete Mac walkthrough (Chinese)](docs/mac-quickstart.md).** It covers persistent data, resume/model credentials, MCP registration, login, single-job review, Telegram and background services. The public distribution is `bmdy6/job-agent-mcp`; each owner runs an independent installation. Liepin formal resume delivery remains capability-blocked despite its existing adapter.

<img src="docs/images/architecture.zh-CN.svg" alt="MCP and CLI route through services, engine, platforms, browser and SQLite storage" width="838">

The [architecture guide](docs/en/architecture.md) describes the current layers. The diagram is a schematic, not a runtime screenshot; dashed routing is planned.

## Quick start: offline first

Python 3.10+ and [uv](https://docs.astral.sh/uv/) are required. Start with an independent `JOB_AGENT_HOME`; use a POSIX shell (WSL on Windows; the runtime currently uses POSIX file locks). These commands use synthetic data. They do not start a browser, call a paid API, or send notifications. A minimal offline configuration avoids session checks against enabled browser platforms.

```sh
export JOB_AGENT_HOME=$(mktemp -d)
git clone https://github.com/bmdy6/job-agent-mcp.git
cd job-agent-mcp
uv sync --project mcp
cat > "$JOB_AGENT_HOME/config.yaml" <<'YAML'
collect:
  keywords: [Agent]
  cities: [杭州]
scoring:
  key_source: env
  resume_path: $JOB_AGENT_HOME/resume.md
YAML
uv run --project mcp job-agent collect --once --dry-run --platform boss
uv run --project mcp python - <<'PYTHON'
import asyncio, json
from job_agent.store import Store
from job_agent.server import mcp
from job_agent.service.read_tools import search_jobs, funnel_stats
with Store() as store:
    store.upsert_job(platform='boss', platform_job_id='offline-demo',
        title='Agent developer (synthetic)', company='Demo company', city='杭州',
        jd='Requirements: Python and SQL', salary='10-20K')
async def check():
    result = await mcp.call_tool('setup_check', {})
    print(json.dumps(result[1], ensure_ascii=False))
asyncio.run(check())
print(json.dumps(search_jobs(query='Agent'), ensure_ascii=False))
print(json.dumps(funnel_stats(), ensure_ascii=False))
PYTHON
uv run --project mcp job-agent dashboard --out "$JOB_AGENT_HOME/dashboard.html"
```

Dry-run collection writes `collect-dry-run.sqlite3`; the synthetic saved job uses a separate `jobs.sqlite3`. Expect one saved job, zero deliveries/replies and a local HTML dashboard. Read-only tools do not initialize or migrate missing databases: the example initializes the empty job pool explicitly. New databases can be created directly; existing production schema upgrades require the deployment migration context. See [offline examples](docs/en/offline.md) and [backend migration](docs/backend-migration.md).

## Supported platforms

| Capability | Linux / Windows (WSL) | macOS |
| --- | --- | --- |
| MCP, saved jobs/JDs, offline collection preview, scoring, funnel and dashboard | Yes | Yes |
| Live browser collection and delivery through Ego Lite | Unsupported | Requires Ego Lite and your own sessions |
| launchd daily tasks, reply monitoring and `deploy.py` | Unsupported | Supported with explicit setup |

Ego Lite ([ego(lite)](https://lite.ego.app/)) is a separate free Chromium browser with the `ego-browser` task-space CLI. It provides the dedicated collection, delivery and monitoring spaces used by the engine. This repository does not include it. Download the macOS or Windows app from [lite.ego.app](https://lite.ego.app/), finish onboarding so `ego-browser` is on your PATH, then run `ego-browser --help` and `ego-browser skill`. Install steps are in the [ego lite install guide](https://github.com/citrolabs/ego-lite/blob/HEAD/skills/ego-browser/references/install.md) ([macOS](https://github.com/citrolabs/ego-lite/blob/HEAD/skills/ego-browser/references/install-macos.md), [Windows](https://github.com/citrolabs/ego-lite/blob/HEAD/skills/ego-browser/references/install-windows.md)). Linux has no installer.

Live collection, delivery and monitoring here are macOS-only and were written against Ego Lite 0.6.3.17. The `ego-browser skill` text from the installed app is the API that build provides. If it no longer matches the task-space calls in the [browser notes](docs/en/browser.md), do not assume a newer app is compatible. Without a matching Ego Lite, only offline features are available. Model scoring still requires your own API credentials and authorization.

## Connect Codex / Claude Code

Register the [stdio MCP server](docs/en/usage.md#register-with-codex--claude-code) from the repository root and restart the client session. Set `JOB_AGENT_HOME` to the same directory in the MCP server environment; clients may not inherit your terminal environment. Then call `setup_check()`, `search_jobs()` and `funnel_stats()`.

An initial `setup_check()` result of `ok: false` is normal. Its `missing` list can include:

| Missing item | How to complete it |
| --- | --- |
| `ego` | Install [ego(lite)](https://lite.ego.app/) and finish onboarding so `ego-browser` is on your PATH. Skip for offline use. |
| `ego_spaces` | After authorizing live use, let the corresponding engine preflight resolve its configured task-space name. This check stays unverified before those engines start. |
| `platform_sessions` | Log in yourself in the configured collection space; enable only the platforms you intend to use, then recheck. No selected sessions is unverified, not a failed installation. |
| `scoring_credentials` | Set the environment variable named by `scoring.api_key_env` (default `OPENAI_API_KEY`), with `key_source: env`. If this stays missing, `setup_check` names the unset variable or the vault file it could not read. |
| `resume` | Put your UTF-8 main resume at `scoring.resume_path`; the example uses `$JOB_AGENT_HOME/resume.md`. A configured path that is missing or empty is named in the `resume` reason. |
| `experience` | Optional: add your own Markdown files under `$JOB_AGENT_HOME/experience/` or use `experience_add`. Scoring can use the main resume alone. |

`ego` may already pass when installed. Other missing items, such as `database` before initialization or a platform limit warning from a customized configuration, are reported separately. Local searches, offline previews and analytics remain available without browser sessions, resume or scoring credentials.

### First run: what an AI agent does and what you do

Hand installation to Codex or Claude Code, for example: "Follow the Mac walkthrough and check each stage. Wait for my login, paid API and sending authorization."

1. Install uv and Ego Lite, clone the repository and register the MCP server.
2. Create `JOB_AGENT_HOME`, copy `config.example.yaml` and set your target roles and cities.
3. Add your main resume and experience files, and set the scoring key.
4. Run `setup_check()` and verify configuration, database and the materials required for your chosen feature. Experience files are optional. The current `ego_spaces` check always reports unverified, including for running services; do not require every item to be green.

Only you can do the last step:

5. In the Ego Lite collection space, log in to each platform you plan to use (QR code or SMS code; an agent cannot do this for you), then run `setup_check()` again. When a login expires, the alert names the space to log in again.

## Configuration and workflow

For a new Mac installation use [mac-starter.yaml](examples/mac-starter.yaml) with the [walkthrough](docs/mac-quickstart.md). [config.example.yaml](config.example.yaml) is the full field reference and includes browser monitoring settings; `setup_check()` can inspect those configured sessions. Back up existing configuration before editing. Keep the minimal Quick start configuration for a purely offline trial.

The example uses environment credentials. ai-vault is optional: existing explicit vault configurations remain compatible; a monitor launcher can optionally use a local key file via `JOB_AGENT_LOCAL_KEYS_FILE`, with environment credentials taking precedence. Legacy configurations without a scoring section keep their historical defaults. Set model names to ones your account can access. Delete `service_tier: priority` if your provider does not support that parameter.

| Stage | Tools and behavior |
| --- | --- |
| Collect / filter | `check_collection(platforms=["boss"])`, then authorized `start_collection(platforms=["boss"], confirm=true)`; selection is required. |
| Score / write | `preview_scoring`, then authorized paid `start_scoring`; use JD and your own experience to prepare greetings. |
| Review / send | `preview_greetings`, show the complete batch, obtain your confirmation, then `send_greetings`. |
| Replies / analytics | Independently authorize `start_reply_monitor`; inspect `delivery_status` and `funnel_stats`. |

[Usage and configuration](docs/en/usage.md) · [Agent skills](docs/en/skills.md) · [daily tasks](docs/en/daily.md) · [settings and rollback](docs/en/settings.md).

The four main platform adapters are implemented. Availability depends on the original site's current interface and your sessions; disabled platforms and uncertain receipts require review. Experimental Nowcoder/Maimai adapters are disabled by default. Rate limits and login/risk-control holds are enforced. An uncertain receipt is `unverified` and is never automatically retried; stopping the rest of that platform's batch is configurable. QA suggestions and follow-up lists go only to you unless sending is explicitly authorized.

Keep personal information in your local data directory. Automation may be restricted by recruiting platforms; use your own account and start with dry-runs. Call logs contain summaries rather than raw arguments; the local database can contain private greetings and replies. Diagnostics include scoring run IDs, token usage, runtime state and platform reason codes; see [monitoring](docs/en/monitor.md).

## macOS deployment

Review [deployment and rollback](docs/en/deploy.md) before changing an installed runtime. Use the project environment, including for inventory:

```sh
uv run --project mcp python scripts/deploy.py --inventory
# Only after reviewing the target revision and stopping other writers:
uv run --project mcp python scripts/deploy.py --revision <reviewed-commit>
```

Deployment is not needed for the offline trial. It controls launchd and existing-schema migrations on macOS.

## Tests

From the repository root:

```sh
export JOB_AGENT_HOME=$(mktemp -d)
JOB_AGENT_DEPLOY_REHEARSE=1 uv run --project mcp python -m unittest discover -s mcp/tests
```

Tests use temporary data and fake browsers. Historical comparisons skip when private baseline commits are unavailable. The public release uses the [MIT License](https://github.com/bmdy6/job-agent-mcp/blob/main/LICENSE).
