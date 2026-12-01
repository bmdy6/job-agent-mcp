# Local initialization and capability checks

From a source checkout after `uv sync --project mcp --frozen`:

```sh
export JOB_AGENT_HOME="$(mktemp -d)"
uv run --project mcp --frozen job-agent init
uv run --project mcp --frozen job-agent doctor
```

An installed core package also supports `job-agent init` and `job-agent doctor`
from any directory. Initialization creates a private starter, empty queryable
SQLite database, absolute-path MCP launcher, `mcp-clients.json` and `CLIENTS.md`.
No browser, background service, platform login, paid model or notification starts.
Set your own collection keywords/cities before enabling collection.

Only an empty directory is initialized. A nonempty directory is checked without
repairing, migrating or replacing its config, database or credentials. An invalid
config stays intact. Use a new empty directory for a new installation. Interrupted
initialization leaves a partial directory for inspection; it is never reset.

Copy the generated `command` and `args` into Codex's
`[mcp_servers.job-agent]` TOML table or Claude's `mcpServers.job-agent` JSON object.
They bind the current absolute interpreter, package/project and data paths;
spaces do not require shell escaping in these structured fields. Keep this
generated private configuration outside public Git. Regenerate in a new directory
or review paths manually after moving/upgrading the interpreter or checkout.
Optional `daily.env.json` must contain a string mapping, have mode 0600 and not
be a symlink. The launcher validates it before loading; process environment wins.
No credentials are copied into client arguments. `doctor` validates that file but
uses its own process credentials, so run the generated launcher with `--check`
when checking credentials supplied only by the private file.

`setup_check()` and `doctor` default to local checks. Legacy `ok`, `missing`,
`checks`, and `deployment` keys remain; `ok` retains the legacy aggregate meaning.
CLI exit status follows local-query readiness; optional external capabilities may
still be blocked. Use `capabilities.local_query`, `collection`, `scoring`, `delivery`, `monitoring`
and `notifications` for each task's `ready`, `required`, `missing` and `next_step`.
Local queries need neither Ego nor a model credential/resume. Experiences are
optional, and unchecked task-space ownership does not create a failed prerequisite.
External readiness is a preflight snapshot, not authorization or delivery proof;
runtime engines still enforce locks, pauses, budgets and confirmation.

Only an explicit named probe opens temporary platform pages:

```sh
uv run --project mcp --frozen job-agent doctor --live-probe --platform boss
```

The MCP equivalent is `setup_check(live_probe=true, platforms=["boss"])`.
Wait for platform automation to be idle before probing. Login, CAPTCHA and risk
controls go back to the account owner. Diagnostics show the actual resolved Ego
executable. Monitor diagnostics retain the persisted background deployment and
poll timestamp; querying clients do not rewrite that identity.
