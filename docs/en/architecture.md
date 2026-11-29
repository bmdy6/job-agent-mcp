[简体中文](../ARCHITECTURE.md)

# job-agent self-built engine architecture

Agents maintain this project against actual call paths and the boundaries below. Architecture documentation changes should explain their evidence in the delivery record.

## In one sentence

job-agent consists of Python processes sharing local data. MCP, CLI, daily automation and monitoring reuse the owned service and platform adapters through Ego Lite. Main business state lives in `~/.job-agent/jobs.sqlite3`; notifications support Telegram and webhooks. Personal Weixin needs an external gateway and separate verification. See the source-backed diagram in the [Chinese architecture guide](../ARCHITECTURE.md).

## Layers

Ego Lite provides dedicated Chromium task spaces. A normal Chrome login or CDP port does not replace the project's `ego-browser` driver contract.

## Agent, API and task ownership

Codex / Claude Code interprets the goal, selects jobs, calls MCP and reviews results. MCP is a structured tool interface; Python workers execute collection, scoring and delivery with durable status and receipts. Model APIs perform authorized scoring, text generation or classification. Ego Lite adapters perform website actions through the existing state machine. Daily mode is launchd-driven service orchestration and does not need a continuously connected interactive Agent.

Use existing status/scoring/delivery interfaces for staged tasks rather than introducing another task store. A task does not authorize new platforms, a larger recipient batch or bypassing confirmation.

Daily business quotas are optional: a platform `daily_limit: null` removes that cap; `0` means no daily deliveries. Explicit weekday, weekend and `rate.daily_limit` caps still take the minimum. Hourly pacing, active hours, risk pauses, cooldown and uncertain-result protection remain independent. Upgrade every runtime and MCP configuration reader before using nullable limits; older versions reject them.

```
MCP tools (server.py)          ← Agent calls: preview / send / status / stop / monitor
   │
Service layer (mcp/job_agent/service/)          ← batch confirmation, summaries, scheduling; calls only the interfaces of the two layers below
   │
 ┌─┴──────────────┐
Engine (mcp/job_agent/engine/)    Monitor (mcp/job_agent/monitor/)
queue · state machine · limits    pull replies · dedupe · push TG
   │                     │
Platform adapters (mcp/job_agent/platforms/<platform>/)   ← one directory per platform: apply.py (delivery), replies.py (replies), pages.py (selectors and parsing)
   │
Browser driver (mcp/job_agent/browser/ego.py)      ← the only place that calls ego-browser
   │
Data (mcp/job_agent/store/)                   ← the only place that accesses SQLite
```

Rules:

- An upper layer depends only on the interface of the layer below. It does not call across layers. Adapters do not touch the database. The engine does not touch `ego-browser`.
- Page selectors and parsing logic go only in `pages.py`, and the unit tests use the offline fixtures in `mcp/tests/fixtures/platforms/`. When a platform changes its pages, only this file changes.
- All behavior goes in the `engine:` section of `config.yaml`. The defaults are conservative.

## Data: one database

`mcp/job_agent/store/` is the access point for runtime data. Schema v7 folds monitor state, notifications, approvals, and the MCP audit into `jobs.sqlite3`. The service passes in the business data. The store owns SQL, transactions, read-only snapshots, and migration of old files.

| Table | Purpose | Writing module (through store) |
| --- | --- | --- |
| `jobs` | job identity, JD, and HR activity; unique key `(platform, platform_job_id)` | collect, importer |
| `deliveries` | append-only delivery attempts, results, and greeting and attachment evidence; original-site verification results with `kind=reconcile` | delivery engine, explicit reconcile apply |
| `delivery_queue` | each job's current five-state status, reason, and batch | delivery engine |
| `batches` | immutable preview, confirmation, and execution progress | deliver, MCP preview/send |
| `approvals` | hashed one-time confirmation tokens, TTL, and the consumed mark | mcp_backend |
| `delivery_identities`, `delivery_attempts` | cooldown identity and attempt time | delivery engine |
| `replies`, `replies_legacy_duplicates` | platform-message deduplication, and the old duplicate evidence kept at migration | monitor ingest, importer |
| `source_history` | import history and job-search events recorded explicitly | importer, read_tools.append_event |
| `scoring_runs`, `scoring_items`, `job_scores` | scoring tasks, per-job request evidence, and results | scoring |
| `interview_invitations` | structured invitation information waiting for the person to confirm | reply_classification |
| `monitor_baselines`, `monitor_conversations` | the monitor's first baseline and the per-conversation cursor | monitor delta/ingest |
| `monitor_platform_state` | current diagnostics for each platform (and space); associated when runtime reads | monitor poller/runtime |
| `monitor_settings` | the global notification cutoff and backfill policy, and old chat links; a single row | monitor notifications, migrator |
| `runs` | daily reports, monitor runs, heartbeat deduplication, browser-start cooldown, and background-worker run snapshots | daily, monitor runtime, heartbeat, browser, tasks |
| `worker_state` | the current `runs` row for each kind of background task; the snapshot is not saved again | tasks |
| `worker_requests` | background-task requests and cooperative stop marks | tasks |
| `notifications` | the unique dedup key, target channel, body, pending/sent/failed, attempts, and receipts (including alert time and platform) | daily, delivery, monitor notifications, observability, notify |
| `events` | the append-only redacted MCP audit log, and reconcile audit records that carry a run_id | activity, explicit reconcile apply |
| `collection_cursors`, `collection_usage`, `collection_platforms`, `collection_days`, `collection_filters` | collection pagination, quotas, and filter reasons | collection repository |
| `platform_pauses`, `operation_rate`, `operation_rate_state` | persistent pauses, rate reservations, and pacing | safety, rate limiter |
| `store_mode`, `schema_migrations`, `schema_extensions`, `legacy_imports` | mode isolation, schema and extension versions, and the idempotent import ledger | store |

`approvals` stays its own table. Its primary key is the token hash, and it carries a TTL, which is a different contract from the frozen preview in `batches`. Both live in the same database. The confirmation check and token consumption share one transaction. `monitor_settings` stores the global cutoff, so the same policy is not copied onto every platform. Notification receipts reuse `notifications`. A second deduplication file is no longer kept.

In the **same transaction** that updates the queue and appends the final result, the delivery engine writes the batch-summary notification intent. That same transaction uses a read-only renderer to freeze the original summary body. A separate send step sends that body and stores the receipt. The monitor and the heartbeat also send intents that a crash left behind. While the flock send lock is held, a SQLite write transaction is not held, so a network wait does not block other writers. A crash in the window where the remote side has already received the message, but the local receipt has not been committed, can still duplicate. The notification providers in use have no idempotency key that can be reused.

An existing database from an older version must be upgraded explicitly with `Store(migrate=True)`. An ordinary open refuses an old schema. The deployment migration step is responsible for making that choice explicit. The migrator imports old state only onto the real `jobs.sqlite3`. The SQL data and the checksum ledger commit in the same transaction, and the source file is then renamed to `*.migrated-YYYYMMDD`. A failed archive can be retried. An invalid source file is left as it was, and an error is reported. An upgrade must first have deploy.py stop the old writer processes. A deployment snapshot saves both the old database and the old state. `--rollback --restore-database` restores the original schema and the old files, and it keeps the v7 database safety backup and the migration archive. WAL, the 30-second busy timeout, and one connection per worker remain.

daily reuses the existing `run_id` and keeps `last_failure`, the interrupted state, and the resume checkpoint in full. The result transaction saves the daily report together with the single updatable summary intent, and it freezes the final body when the run ends normally. If the process is interrupted, the monitor or the heartbeat sends the saved body after the daily lock is released. Alert receipts import `alert_at` and `platform`, and `alert_reset` is applied in file order. Recovery clears only that platform's alert cooldown. It does not clear reply deduplication, and it does not clear a risk-control pause.

The test-package entry point automatically replaces a `JOB_AGENT_HOME` that is unset, or that resolves to the real production directory, with a temporary directory. The test marker is passed to child processes. Configuration and Store also independently refuse to let a test process reach the production directory, including through a symlink or an explicit database path. A real production-database upgrade must enter the `deployment_migration()` context inside the installed-runtime subprocess of `deploy.py`. Passing `migrate=True` by itself is not enough to authorize it. An ordinary production service opens only a database that has already been upgraded. A temporary copy can still be migrated explicitly. Configuration, the `config-history/` audit history, logs, company research documents, and process locks remain files.

## Browser: task spaces

Per [browser.md](browser.md), “Task-space lifecycle”:

- A space is taken by name. Delivery uses `job-agent 投递` (job-agent delivery). Monitoring uses `job-agent 监听` (job-agent monitoring). The two spaces are separate and do not affect each other.
- Each space keeps one anchor tab (`about:blank`) that is never closed. Each job opens a temporary tab, and that tab is closed when the job is done.
- The whole process does not `finish` on exit either. It only closes temporary pages it created, and it keeps the anchor and Agent ownership.
- If the space does not exist → create a space with the same name. If the space was taken over by the user, or the same-name space belongs to the user → stop, notify by TG, and do not seize it.
- Platform login state: one Ego profile shares cookies, so a newly created space generally does not need a new login. If preflight finds that the user is not logged in → stop that platform and have TG tell the user to log in.

## How each platform delivers (based on P0 forensics)

| Platform | How the greeting reaches HR | Length cap (measured) | Attachment |
| --- | --- | --- | --- |
| BOSS | The platform default greeting is off. We send the full text in the chat box | 1000 | not required |
| Zhilian | On apply, the platform automatically sends the default greeting (already set to our full text, with a cap of 500). The engine **does not send a second message** | settings 500, chat box 2000+ | pending P1 confirmation |
| Liepin | Formal resume delivery is blocked by `resume_flow_unverified`; do not bypass the hold | historical 800; recheck current UI | unverified |
| 51job | `greeting_mode: none`; no greeting is sent. Verify application and selected attachment | empty-copy config sentinel; not a site limit | **Apply first, then select the attachment with cvLogId**, read it back after the selection. A failed read-back is recorded as `unverified`, and TG reminds the user to fill it in by hand |

Each platform has `greeting_mode` in the configuration: `send_message` (the engine sends) / `platform_default` (rely on the platform default and do not send) / `none`.

## Delivery flow

```
preview_greetings → batches (pending confirmation)
User says "send" → send_greetings(token) → batches (confirmed) → enqueue delivery_queue
Engine run:
  Preflight (space, login, attachment)
  Each job: open a temporary page → already delivered? yes → skipped
          → persist unverified/interrupted (prevent a resend after a crash)
          → apply / send greeting / select attachment (order decided by the adapter)
          → read the receipt back → sent or unverified
          → close the temporary page → wait for the interval
End → TG summary (success / failure reason / link)
```

- An unclear result is always `unverified` and never automatically retried. Stopping the remaining platform batch follows `engine.stop_on_unverified`.
- Daily caps, pacing and active windows follow each platform configuration. New pacing defaults to 45–120 seconds; weekday limits, hourly reservations and durable pauses also constrain remaining capacity.
- A captcha or a risk-control prompt → stop that platform and notify by TG.

## Reply monitoring

- A separate process (launchd) polls the chat lists of the four platforms every N minutes (default 10).
- It accepts only jobs that have already been delivered. It excludes messages we sent and system cards, deduplicates into `replies` by `(platform, message_id)`, and pushes a new message to TG (company, job, original text, and link).
- It does not reply to HR automatically, and it does not send a resume automatically.
- `watch.py` notifies from the `replies` table. `notify.py` provides the transport for user notifications.

## Runtime and migration

Every entry uses the owned service directly. Historical state is kept. Configuration migration and removed interfaces are in [backend migration](../backend-migration.md). Original-site acceptance, service installation, and production deployment remain separate operations.

## Round 2 lifecycle correction

The process does not call `finish` when it ends either. Shutdown closes only the temporary pages this instance created. The anchor page is always kept, and the task space stays held by the Agent. Do not close the last page, and do not take over a user space. The old “finish + keep on exit” rule is abolished, because keep still hands the space back to the user.

## Collection (P3; the interface is in mcp/job_agent/platforms/base.py)

- Each platform's `mcp/job_agent/platforms/<platform>/search.py` implements `JobSource` (the search list page plus the detail page). Selectors and parsing go in `pages.py` and are unit-tested with fixtures.
- `mcp/job_agent/collect/` schedules collection. It searches page by page from the `collect:` section of the configuration (the keyword list, the city list, the per-platform page cap, the interval, and the daily cap), deduplicates into `jobs` by `(platform, platform_job_id)`, and then fills in the JD. It only applies hard filters (the configured salary floor, exclude words, and blocked companies). It does not do AI scoring.
- Collection uses its own space, `job-agent 采集` (job-agent collection), separate from delivery and monitoring. A captcha or risk control stops that platform and notifies by TG. It is not bypassed.
- Collection is a read-only action, but it produces a large number of page visits. The defaults are conservative: a random 8–15 seconds between pages, and 20 pages per platform per day.

## All MCP tools moved onto the owned backend

`engine.backend` accepts only `own`. Every MCP tool reads and writes only `~/.job-agent/jobs.sqlite3` and the owned engine, and no longer calls `127.0.0.1:8686`: search_jobs, get_job, jd_requirements, briefing, status, funnel_stats, company_history, check_collection/start_collection, preview/send, delivery_status/stop, and monitor start and stop. `preview_scoring` / `start_scoring` / `scoring_runs` have moved into the owned scoring service. The old delegated-evaluation interface has been removed.

## Scoring

Scoring follows these layer boundaries. `server.py` only routes. `service/scoring.py` orchestrates the materials, the authorization, the serial model requests, and the result checks. `store/scoring.py` manages all scoring SQL. Configuration is in `config/scoring.py` and is loaded from the `scoring:` section of the main configuration. Scoring does not need a browser or platform selectors.

- Schema migration 4 adds `scoring_runs`, `scoring_items`, and `job_scores` inside the single SQLite database, executed through the existing `schema_migrations` transaction. It does not keep adding an implicit schema extension. The jobs, deliveries, replies, and old scoring fields that v3 already had are kept as they are. Back up and upgrade the old monitor and daily runtime directories first, then migrate the production database. An old runtime refusing v4 is an explicit upgrade boundary.
- preview is a read-only snapshot. It lists the expected number of paid requests, the count of jobs waiting to be scored in the whole database, and the skip reasons. start accepts only the boolean `confirm=true`. After it checks the materials and the credentials, it claims the jobs atomically and reuses `service/tasks.py` to start the scoring worker. The same job cannot be scored more than once at the same time.
- The worker uses the main resume, the experience, and the JD snapshot from the moment of confirmation. It rechecks the scoring configuration hash before it runs. A job that is missing a JD, already filtered, already deleted, or already carrying an imported score does not request the model. When the run finishes, the material snapshot is removed. The input hash and the model, service tier, and usage are kept. Resumes, JDs, and keys do not enter Git or the task logs.
- Native scores take part in search, detail, briefing, score grouping, and the daily candidate order through query projections. They do not overwrite an imported legacy_score or reason. They do not change the delivery queue, authorization, risk-control pauses, or the send rules.
- The cap per batch defaults to 10 (the configuration can set it lower). Requests are serial and single, with no automatic retry. Check the quota with one item first. A later item is blocked when the remaining balance is missing or insufficient. The model JSON must contain a valid integer score and a non-empty reason. A failure does not invent a zero score. An unknown request result keeps a placeholder and is handled after a person checks it. A process restart does not automatically replay a paid request.
- `setup_check` checks local resources and the configured Ego login session. `daily.enabled`, reply sending, and follow-up authorization keep their current boundaries.

## Python package and module boundaries

Runtime code is installed only into the `job_agent` namespace. The CLI is `job_agent.cli:main`. MCP starts with `python -m job_agent.server`. Configuration models are concentrated in `job_agent/config/`. The existing YAML and environment-file formats stay compatible.

| Module | Responsibility |
| --- | --- |
| `context_tools.py` / `delivery_tools.py` | registers the context tools and the delivery and statistics tools; tool names and schemas stay the same |
| `dashboard_html.py` | pure HTML and SVG rendering; does not read the database |
| `service/dashboard.py` | the read-only snapshot and statistics projection; generates HTML atomically |
| `approvals.py` | the compatibility entry for a one-time approval token, stored in approvals in jobs.sqlite3 |
| `service/deliver.py` | batch preview, authorization confirmation, dependency construction, and the result summary |
| `store/delivery.py` | the persistent queue, batches, results, and the notification intent in the same transaction |
| `service/read_tools.py` | typed local reads; an MCP caller calls search_jobs and get_job directly |

Deployment installs a non-editable package from the committed lockfile. The launch script imports the installed `job_agent`. It does not depend on a flattened generic package name.

## Run IDs and error records

`observability.run_scope` stores this run's `run_id` (a 32-character UUID hex) in a contextvar. The daily task, an independent delivery batch, and an independent scoring run each create an ID. Nested collection, scoring, delivery, and notification inherit the current ID. Each monitor round is forced to create a new ID, so a long-running monitor process does not collapse every round into one run. The scoring subprocess restores `scoring_runs.id` from the database. It does not substitute the worker process ID for the scoring ID. daily still does not start paid scoring on its own. The offline fixture inserts a scoring step explicitly in order to verify context propagation. It does not add paid behavior in production.

Logs attach `run_id`, `platform`, and `stage` automatically through a LogRecord factory, and the rotation format prints those fields directly. An exception record contains `error_type`, a safe message of at most 300 characters, the reason code, the platform, the stage, and the innermost three `filename:line` locations. It does not print source lines, variables, or a full stack path. When the platform and the stage are not yet known, they are `all` and `startup`. The failed platform cannot be inferred from the exception type. A raw exception may contain a YAML value, an HR name, a message body, or credentials, so only known infrastructure messages and structured error codes are kept. Other body text is hidden and located by line number. Model prompts, response bodies, and token traces are not recorded.

Public exception alerts reuse the per-channel receipts in `notified.lock` and `notified.jsonl`. The deduplication identity does not include run_id. The receipt is written only after a successful send. An unrecognized message is also distinguished by its innermost source line, so two hidden causes are not treated as the same event. The same cause alerts only once during the `observability.heartbeat_cooldown_minutes` cooldown (default 120 minutes) and can alert again when the cooldown expires. After a platform check passes, a recovery marker is appended and that platform's alert deduplication state is cleared, so the next failure alerts immediately. The recovery marker affects only alerts. It does not automatically lift a risk-control pause. Old alert receipts have no timestamp. After an upgrade, alerting once more is allowed. Contention on `notified.lock` waits at most 5 seconds. On timeout the alert only enters the existing outbox and waits for a later notification on the same channel to trigger a resend. A failed alert send is only logged, and the outbox is kept. It does not raise, and it does not change the platform check or the daily result. Alert deduplication state is managed by the store and persisted to SQLite. The monitor keeps the stage and reason receipts and the failure thresholds it already had. Alerts describe the stage and the reason in Chinese and include a handling suggestion. The end of a Telegram message keeps `运行编号：xxxxxxxx` (run ID: xxxxxxxx). Trimming a long message reserves room for the ID. A persistent retry keeps the original message's ID.

Delivery audit continues to use `deliveries.error_detail`. It does not add a column, a table, or a schema version. The value written during a run is JSON: `{"run_id":"...","detail":"original text"}`. Existing JSON (for example `resume_selection`) gets `run_id` appended at the top level, and the other keys stay. An old record with no run context keeps its original format. Readers have to accept both historical text and JSON. A JSON string must not be used directly as the error message.

After the daily task acquires `daily.lock`, and before configuration validation and database initialization, it writes `running`. When it finishes it writes `completed`, `deferred`, or `failed`, together with the reason code and the run_id. `KeyboardInterrupt` and `SystemExit` keep `interrupted` and also save `last_failure`. Checkpoint resume and the heartbeat continue to treat the run as unfinished. An exception keeps the redacted diagnosis and `finished_at`. A later run keeps the most recent failure in `last_failure`, visible from `status.daily` and `setup_check.daily_last_run`. An existing completion credential for that day returns immediately. A second caller that loses the lock records the exception and does not overwrite the status of the caller that is running. Run state is managed by the store and persisted to SQLite. Killing the process by force cannot run finally. The existing heartbeat still detects a lack of progress.

`funnel_stats.daily_trends.rows` aggregates the existing tables by the date in the configured timezone and by platform. For each job, only the last non-pending result of that day is taken (success, unclear, skipped, or failed). Old import snapshots are excluded, so a pre-side-effect `interrupted` and the final receipt are not counted as two results. `top_reasons` is the top three reasons among that set of final results. `quota_used` combines the `operation_rate` delivery reservations with `delivery_attempts` from before the reservation mechanism was enabled. The definition matches the rate limiter. It also reports the quota cap from the current configuration, the remaining quota, and the pages already used in `collection_usage`. A historical daily quota cap is estimated from the current configuration. Historical configuration is not fabricated. A failure from before the side effect, which consumed no quota, can still be counted among the failed results. No extra storage is required.

Offline integration: `uv run --project mcp python mcp/tests/fixtures/observability_daily.py /tmp/job-agent-observability-smoke` (use a new empty directory). Collection uses FakeSource and FakeBrowser. Scoring responses, send actions, and the Telegram network are all replaced by fixtures. SQLite, daily orchestration, score parsing, audit writes, and notification truncation stay real. Grep the printed ID in that directory's `logs/daily.log` to check the whole chain and the database audit. This fixture does not open a browser and does not visit a recruiting platform.
