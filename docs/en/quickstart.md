[简体中文](../quickstart.md)

# Quickstart: local shortlist and MCP

Linux supports local CLI/MCP and offline data. WSL is unverified; native Windows
is unsupported (POSIX locks). Real-site collection, delivery and monitoring require
macOS and a running [Ego Lite](https://lite.ego.app/). This guide stops before that.
Core installation starts no background services; macOS background deployment needs
the full Git repository and a separately reviewed [deployment](deploy.md).

## 1. Choose a capability and platform

Start with local queries; no resume, login, model key or notification channel is
needed. Scoring needs separate paid authorization. Collection, delivery, monitoring
and notifications each need their own configuration and authorization.

| Platform ID | Delivery level | What a successful receipt means |
| --- | --- | --- |
| `boss` | verified | Communication receipt; does not prove resume delivery |
| `zhilian` | verified | Application and message/attachment evidence are separate |
| `51job` | verified | Application plus specified attachment confirmed; no greeting sent |
| `liepin` | blocked | Formal resume flow unverified; enabling cannot bypass the block |
| `nowcoder` | verified | Default online resume application; formal receipt required, no greeting |
| `maimai` | experimental | Public collection only; website hands delivery off to the App |

These are project capability levels, not official platform approval or guaranteed
live compatibility. Unknown outcomes stay unknown and are never automatically resent.

### Capability overview

| Platform | Collect | Apply | Reply Monitor | Status |
| --- | --- | --- | --- | --- |
| BOSS (`boss`) | Yes | Communication receipt | Yes | verified |
| Zhilian (`zhilian`) | Yes | Application; message/attachment tracked separately | Yes | verified |
| 51job (`51job`) | Yes | Application + specified attachment; no greeting | Yes | verified |
| Nowcoder (`nowcoder`) | Yes | Default online resume; formal receipt, no greeting | Yes | verified |
| Liepin (`liepin`) | Yes | Blocked: formal resume flow unverified | Yes | blocked |

Reply monitoring support does not imply a live session; explicitly configure and probe each platform.

## 2. Install and run the synthetic demo

Prerequisites: Git, Python 3.10+ and [uv](https://docs.astral.sh/uv/getting-started/installation/).
Install one client, Codex or Claude Code, for step 4; neither is needed for the demo.

```sh
git clone https://github.com/bmdy6/job-agent-mcp.git
cd job-agent-mcp
uv sync --project mcp --frozen
```

Run all following blocks from that checkout root, in the same shell.

<!-- ci-quickstart -->
```sh
uv run --project mcp --frozen python examples/offline-demo.py
```

Expected: `saved_jobs: 1` and `Local dashboard ready: true`. The script always
creates its own temporary directory, even if JOB_AGENT_HOME was set. Its printed
HTML path contains synthetic queryable data, not a real application.

## 3. Initialize a separate data directory

<!-- ci-quickstart -->
```sh
export JOB_AGENT_HOME="$(mktemp -d)"
uv run --project mcp --frozen job-agent init
uv run --project mcp --frozen job-agent doctor
```

Keep the printed directory for this session. This is a disposable empty installation;
for later manual use choose a new empty persistent directory instead of `mktemp`.
Existing nonempty directories are checked without repair or overwrite. Initialization
creates private config, an empty `jobs.sqlite3`, launcher and client settings.
`capabilities.local_query.ready` should be true; other capabilities may be blocked.
Legacy aggregate `ok: false` does not mean local installation failed.

## 4. Register one client

<!-- ci-quickstart -->
```sh
uv run --project mcp --frozen python - <<'PYCLIENT'
import json, os
from pathlib import Path
home = Path(os.environ['JOB_AGENT_HOME'])
print((home / 'CLIENTS.md').read_text())
print(json.dumps(json.loads((home / 'mcp-clients.json').read_text()), indent=2))
PYCLIENT
```

Choose **one** generated object. For Codex copy its `command` and `args` into
`[mcp_servers.job-agent]` in your Codex `config.toml`. For Claude Code put the
Claude object under `mcpServers.job-agent` in the project's `.mcp.json`; approve
that local server when prompted. Preserve existing servers. Restart the client,
then check that job-agent tools are listed. Do not commit these absolute private
paths. The generated interpreter and launcher paths stay bound to this installation;
review them after moving or upgrading it. No API key belongs in client arguments.

## 5. Check by capability, then stop

In the client call `setup_check()`, `search_jobs(query="Agent")`, then
`funnel_stats()`. Expected: local-query ready, zero jobs, zero deliveries/replies.
The synthetic demo's job is in a different directory. Default diagnostics are local;
they neither log in nor open platform pages. See the `missing` and `next_step` of
each capability rather than requiring every optional check to turn green.

Optional offline collection rehearsal:

<!-- ci-quickstart -->
```sh
uv run --project mcp --frozen job-agent collect --once --dry-run --platform boss
```

It writes `collect-dry-run.sqlite3` with FakeBrowser/FakeSource. Your initialized
`jobs.sqlite3` stays empty; query it through MCP to confirm. Thus the three results
are expected: demo directory has one synthetic job; initialized directory has no
jobs; dry-run has its own database. None proves a real application or login.

**Stop here before real collection.** Next, the account owner installs/opens Ego,
sets collection keywords/cities and explicitly enables one collection platform in
private config. Keep delivery, daily and notifications disabled. After authorization
and when platform automation is idle, `job-agent doctor --live-probe --platform boss`
(or `setup_check(live_probe=true, platforms=["boss"])`) checks temporary site pages.
Login, QR/SMS, CAPTCHA, risk controls and account switching go to the owner;
never bypass or automatically retry them. A successful probe is no send permission.

## Navigation

- Getting started: this page; [more offline examples](offline.md).
- Concepts: [architecture and safety boundaries](architecture.md).
- Reference: [tools and scoring](usage.md), [full config](../../config.example.yaml),
  [local initialization details](../local-init.md).
- Operations: [monitoring](monitor.md), [deployment and rollback](deploy.md).
- Historical troubleshooting: [51job investigation](../51job-apply-button-diagnosis.md)
  is a dated case, not an installation prerequisite or current support promise.
