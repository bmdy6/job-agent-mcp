[简体中文](../offline.md)

# How to use this without Ego Lite

After Python 3.10+ and uv are installed, `uv sync --project mcp` is enough to use the local job database, JD extraction, the scoring preview, the funnel, and the offline HTML dashboard. Collecting a real site, delivering, and reading original-site replies require Ego Lite. Paid scoring needs only a configured model API and the user's authorization.

## Try it once with temporary data

Run the commands below from the repository root. `JOB_AGENT_HOME` points at a newly created temporary directory. The demo configuration and the jobs are created by the example.

<!-- ci-offline -->
```sh
export JOB_AGENT_HOME="$(mktemp -d)"
cat > "$JOB_AGENT_HOME/config.yaml" <<'YAML'
collect:
  keywords: [Agent]
  cities: [杭州]
YAML
uv run --project mcp job-agent collect --once --dry-run --platform boss
```

Collection dry-run uses FakeBrowser / FakeSource and writes only `collect-dry-run.sqlite3`. To try the read tools, the next block creates a separate synthetic job in the temporary directory's `jobs.sqlite3`. It was not collected from a recruiting site, and it was not scored by a model.

<!-- ci-offline -->
```sh
uv run --project mcp python - <<'PY'
import json
from job_agent.store import Store
from job_agent.service.read_tools import search_jobs, funnel_stats
from job_agent.service.scoring import preview_scoring
with Store() as store:
    ident = str(store.upsert_job(
        platform='boss', platform_job_id='offline-demo',
        title='Agent 开发（合成示例）', company='演示公司', city='杭州',
        salary='10-20K', jd='任职要求：\n熟悉 Python 和 SQL。',
        url='https://example.invalid/job'))
print(json.dumps(search_jobs(query='Agent'), ensure_ascii=False))
print(json.dumps(preview_scoring([ident]), ensure_ascii=False))
print(json.dumps(funnel_stats(), ensure_ascii=False))
PY
uv run --project mcp job-agent dashboard --out "$JOB_AGENT_HOME/dashboard.html"
```

The dashboard is a local HTML file and can be opened directly. Generating it only reads the database. It does not start a browser, call a model, or send a notification. The demo has no deliveries and no replies. A funnel of zero is the expected result.

## Use your own job database

Point `JOB_AGENT_HOME` at a local data directory that already exists and has already been initialized. The saved data can then be viewed through the MCP tools `search_jobs`, `get_job`, `jd_requirements`, `funnel_stats`, `greeting_stats`, and `dashboard`. The registration commands are in the [usage guide](usage.md). A read-only tool will not create or migrate a missing job database for you.

`preview_scoring` only estimates the requests and checks the configuration. For a real score, first set the model, the resume, and the credential references as described in [scoring configuration](usage.md). The Agent then shows the preview, and after the user authorizes it, call `start_scoring(confirm=true)`. This can incur an API charge. Scoring goes through service/store and does not depend on Ego Lite. Without model credentials you can still search the jobs you already have, read historical scores, extract the original JD sentences, and view the statistics.

`setup_check` defaults to local diagnostics; live login probing is explicit opt-in. Missing Ego blocks live capabilities but not local queries. Start with the [quickstart](quickstart.md) to initialize and register MCP. Delivery dry-run also has its own database and a FakeAdapter. The preview and confirmation flow is in the [delivery guide](usage.md). A real delivery is still held by the default-off switch, batch confirmation, and the receipt guardrails.

## Storage and read-only auditing

The store layer owns connection and schema creation for three databases:
`jobs.sqlite3` holds business data and sanitized events, `llm-usage.sqlite3`
holds shared model budget claims, and `greeting-generation.sqlite3` holds
persistent generation claims and cache entries. File names, tables and claim
transactions remain compatible. Services delegate connection opening to store.

Run the explicit initialization example above before using MCP tools. The MCP
business query opens only an existing current schema: a missing database requests
initialization, an older schema requests the protected deployment migration,
and a future schema is rejected. Queries never initialize or migrate business
storage, change business tables or advance cursors. They may append sanitized
records to the existing `events` table: tool names, argument counts/lengths and
result counts, without argument values, body text or exception messages. An
audit write probe fails closed before dispatch; a final audit failure also
prevents a successful return. Read-only calls cannot upgrade old databases.

Before business initialization, diagnostics that do not need jobs may still run.
Their sanitized audit goes to private `logs/mcp-activity.jsonl`, never a fourth
database or a business import source. Job queries still request initialization.

Bootstrap auditing persists a started record before execution and a result with
the same call_id afterwards. A started record without a final result means an
unknown outcome, never success or permission to replay effects.
An incomplete trailing record blocks later bootstrap calls; preserve and inspect
the journal locally rather than automatically truncating unknown evidence.
CI executes the marked shell blocks above verbatim with synthetic data in a temporary
`JOB_AGENT_HOME`. Ubuntu CI verifies local Linux behavior. WSL has not been tested
in a real WSL environment; native Windows is unsupported (POSIX locks are required).
