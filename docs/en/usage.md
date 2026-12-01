[简体中文](../usage.md)

# Usage and tool reference

For a first installation use the [complete Mac walkthrough (Chinese)](../mac-quickstart.md) and [minimal starter](../../examples/mac-starter.yaml). When storing credentials in a private local file, use its MCP launcher wrapper. The direct registration below assumes the MCP process already receives the scoring key in its environment.

The only backend is `engine.backend: own`. All business data lives in `~/.job-agent/jobs.sqlite3`. MCP and the CLI share the service. Platform pages are visited only by the adapters and the Ego Lite driver. TG is currently a notification outlet. A command inlet is planned.

## Register with Codex / Claude Code

Run the following commands from the root of this repository so that `pwd` expands to an absolute path (it does not depend on the Agent's working directory). After registering, reopen the client session.

```bash
codex mcp add job-agent \
  --env "JOB_AGENT_HOME=${JOB_AGENT_HOME:-$HOME/.job-agent}" \
  --env JOB_AGENT_CALLER=codex \
  -- uv run --project "$PWD/mcp" python -m job_agent.server

claude mcp add job-agent --transport stdio --scope user \
  --env "JOB_AGENT_HOME=${JOB_AGENT_HOME:-$HOME/.job-agent}" \
  --env JOB_AGENT_CALLER=claude-code \
  -- uv run --project "$PWD/mcp" python -m job_agent.server
```

The parameters were checked on this machine with `codex mcp add --help` / `claude mcp add --help`. The registration commands are given here. They do not automatically change a client registration that is already in place.

## Tools

Queries use `search_jobs`, `get_job`, `jd_requirements`, `briefing`, `company_history`, and `funnel_stats`. Experience and the company cache use `experience_*` and `company_get` / `company_save`. `resume_import` only extracts local text. It does not upload or save a file.

Collection starts with `check_collection`, then `start_collection(confirm=true)` after authorization. Scoring first previews the request count, then requires an explicit authorization to pay. Delivery first calls `preview_greetings`, which shows the complete immutable batch. After the user confirms, call `send_greetings` with the returned token. A change to the list or the copy requires a new preview. Delivery status uses `delivery_status`. Stopping uses `stop_delivery`.

Monitoring needs its own authorization, `start_reply_monitor(confirm=true)`. Status and stop are `reply_monitor_status` / `stop_reply_monitor`. The owned monitor does not reply automatically and does not send a resume. Notifications are off by default. Enable your own Telegram or Webhook channel in the configuration. Delivery summaries and monitor alerts are sent to every channel that is enabled. Legacy configuration and removed tools are described in [backend migration](../backend-migration.md).

### Owned scoring

Set the UTF-8 file path of the main resume under `scoring:` in `config.yaml`. Experience is read from `$JOB_AGENT_HOME/experience/*.md`. When there is no experience file, only the main resume is used. Nothing is invented to fill the gap. The public example uses `key_source: env` and reads the key from the environment variable named by `api_key_env`. ai-vault is an optional local key-file source and is used only when vault is explicitly selected. A legacy configuration with no scoring section keeps its historical defaults. The model, the address, and the source can all be configured. The configuration stores names and paths, and it does not store key values.

1. `preview_scoring(job_ids)` first shows `estimated_requests`, the whole-database `pending_count`, and the skip reasons. It does not call the model and does not write the database.
2. Show the request count to the user. After authorization, call `start_scoring(job_ids, confirm=true)`. It returns a background task and a run ID. The default is at most 10 jobs per batch, run serially as one request per job, with no automatic retry.
3. `scoring_runs()` reads the per-item status, usage, and `remaining_tokens` of the most recent 20 batches. `get_job` returns the score, the reason, and the trace. Scores take part in query and sort, in statistics, and in the daily candidate order. They do not change delivery status, and they do not send automatically.

The example uses `gpt-6.1-sol` and `service_tier: priority`. Replace them with a model your account can use. If the service does not support that parameter, delete the `service_tier` line. An explicit model configuration will then not send it. A request passes only `max_completion_tokens`. It does not pass `max_tokens` or `thinking`. Obtain `x-ratelimit-remaining-tokens` with a single item before expanding the batch. A later request in the same batch is marked `blocked/rate_limit_budget` when the previous item's remaining balance is unknown or insufficient. It does not wait and does not retry. The budget uses a UTF-8 byte upper bound plus the output cap and a margin. It is not an exact tokenizer count. `scoring.require_ratelimit_header` defaults to `true`, and a legacy configuration does not need to change. If the service does not return a rate-limit header, set it to `false` so later jobs can continue to be scored. A definite insufficient balance, an HTTP rejection, or a request exception still blocks later requests.

New jobs written by collection appear automatically in the pending-score statistics. Only a job that has a JD and was not filtered can be scored. The daily task does not run paid scoring on its own. An imported old score and reason (including a zero score that has a reason) are kept and skipped. There is no automatic rescore. Fill in a missing JD before scoring. `failed/invalid_model_result` does not store a score. The user can preview and authorize again. A request that was already sent, and then timed out, lost its connection, or was cut off because the process exited, keeps an unknown status and a placeholder so it is not charged twice. A person has to check it before it is handled. It cannot be rerun directly.

`setup_check` checks the local database, scoring credentials, main resume and Ego configuration, then runs login preflight in the configured collection space. `ok/missing` aggregate only checks with `required: true`; optional experience, unstarted delivery/monitor spaces and historical run diagnostics remain separately visible. `status` distinguishes `passed/failed/not_checked/not_applicable`; daily history retains its original run status. `verified: false` is not verified success. Login checks are not applicable with no enabled platforms. Anonymous public Maimai collection needs no App login, while enabled delivery or monitoring still requires strict preflight. The Ego CLI resolves from PATH, falling back to `~/.local/bin/ego-browser`; detection and execution use the same path. CLI, connection and startup errors retain browser reason codes rather than claiming the account is logged out. `platform_limits` warnings are project reference values, not official platform quotas. Paid scoring uses the three tools above.

## Data and logs

`activity.jsonl` keeps only argument lengths and counts, the caller, and a result summary. `notified.jsonl` is the per-channel notification deduplication receipt. `monitor-runtime.json` is the monitor state. Private materials, configuration, messages, and jobs.sqlite3 all stay in `JOB_AGENT_HOME`. They are not put in the repository. The delivery audit stores the full copy in the private database. A redacted call log does not mean the database contains no private data.

## Tests

From `mcp/`, run `JOB_AGENT_HOME=$(mktemp -d) uv run python -m unittest discover -s tests -t . -v`. `uv build` builds the wheel and the sdist. [Deployment](deploy.md) includes the opt-in deployment rehearsal.

### Login preflight, rate, and input

Before every collection, delivery, and monitor run, the owned backend read-only checks the account in the configured collection space. When there is no positive login evidence, that platform is skipped, and TG prompts you to log in under 「job-agent 采集」 (job-agent collection). Account type is recorded read-only. `engine.platforms.<platform>.expected_account_type` defaults to `any`. A platform is skipped only when `student` / `professional` is set explicitly and does not match the detected result. The Liepin student edition passes the default preflight. `platform_sessions` from `setup_check` returns the login result, the account type, and the reason code. The check opens and closes a temporary page. It does not operate login or account switching.

Each platform can set `engine.platforms.<platform>.rate` (delivery) and `collect.platforms.<platform>.rate` (collection) separately. The fields are:

```yaml
engine:
  platforms:
    boss:
      daily_limit: 200  # rate.daily_limit 未配置时沿用此值
      interval_seconds: 30  # 旧字段仍可读取；新 rate.interval_seconds 优先
      rate:
        interval_seconds: [45, 120]
        hourly_limit: 20
        rest_every: [8, 15]
        rest_seconds: [300, 900]
        allowed_hours: ['09:00', '21:00']
        timezone: Asia/Shanghai
collect:
  platform_timeout_seconds: 600
  platforms:
    boss:
      rate:
        interval_seconds: [45, 120]
        hourly_limit: 20
        # daily_limit 未指定时继承 daily_page_limit；详情也消耗操作额度。
        rest_every: [8, 15]
        rest_seconds: [300, 900]
        allowed_hours: ['09:00', '21:00']
        timezone: Asia/Shanghai
```

A brand-new configuration defaults to a random interval of 45–120 seconds. A legacy delivery scalar interval x stays compatible as `[x, max(2*x,120)]`. A legacy collection range is inherited unchanged, and it moves to the new value once `rate` is configured explicitly. The old `daily_limit` / `daily_page_limit` still apply. One delivery counts as one operation. For collection, opening a list, an internal page turn (including a list replayed in order to reach a later page), and opening a detail each count as one operation. Delivery and collection each have their own hourly and daily quotas, and they share that platform's persisted interval and consecutive-operation rest counters. Concurrent processes reserve atomically in SQLite. Monitoring reuses the interval, the rest, and the hourly cap, and it does not consume the daily delivery quota. The window is closed on the left and open on the right, and it may cross midnight. Outside the window, or when the hourly or daily quota is exhausted, pending work is kept and the other platforms continue. The run does not wait for the next hour or the next day. A preflight page does not consume delivery quota.

The rate reservation is taken before the external operation. A failure still consumes that reservation, and a restart does not zero it. Old delivery history is used for the first limit check. A risk-control pause is persisted in the same `platform_pauses` table as daily. It is not cleared by the date rolling over, by a restart, or by a successful preflight. Only an explicit `job-agent resume-platform boss` (another platform may be substituted) first checks login and account type, then clears that platform's pause. The command does not mean receipt verification passed. It does not change any delivery history, and it does not redeliver automatically.

Mouse input is performed entirely by Ego's `mouse.move/down/up`. Each complete trajectory starts `ego-browser nodejs` only once. The BOSS virtual session list takes the visible box from a read-only projection keyed by a stable identity, so scrolling does not swap indexes. The end point is chosen at random after the target box is shrunk to 60%. The start point reuses the last position on that page (on the first move, a random point inside the viewport). A pure function uses a seed to generate a sparse Bézier path, 5–8 mouse points in total (including the start and the end). The overshoot point lies outside the target and then returns to the target. Input is sent one character at a time. These can be overridden in `browser.human_input`: `shrink: 0.6`, `duration_ms: [250,900]`, `steps: [3,6]` (the count of intermediate points; hesitation or overshoot uses one of them), `step_ms: [50,200]`, `hold_ms: [50,150]`, `typing_ms: [60,180]`, `noise_px: 1.5`, `overshoot_probability: 0.3`, `overshoot_px: [2,12]`. Only the time, the coordinates, the platform, and the rate-limit result are recorded. Body text, the full URL, and credentials are not recorded.

Each collection or delivery round randomly shuffles the available platforms and performs one operation per platform (one list load, page turn, or detail, or one job). A platform that is cooling down yields immediately. A paused platform, and a platform that is not logged in, do not take part in later rotation. A short wait happens only when a whole round makes no progress. Collection uses a per-platform cumulative time budget on the POSIX main thread. The budget includes preflight, this platform's own rate wait, and internal page turns, and it does not count I/O time spent on other platforms. An Ego subprocess timeout is also bounded by the time remaining. After a timeout is recorded as `collection_timeout`, the next platform continues. After collection returns from the existing daily invocation, delivery can still continue. MCP collection already runs in a CLI subprocess. Collection is not run on a background thread that cannot be cancelled. Round 4 has been rebased onto `d47fb5c`. daily places cross-platform jobs that share the same stage and a compatible attachment configuration into one batch, reusing the engine's random rotation and persisted rate limits.

Before a configuration migration or a release, back up `~/.job-agent/config.yaml` to a timestamped file. An old monitor process selects only its own configuration section, but it still strictly checks the `browser` field. It does not understand `browser.human_input`, so upgrade the monitor runtime before writing that field. After the new fields are added to the configuration, old daily runtimes that read the full configuration must be upgraded at the same time. `enabled` in `daily.yaml` stays false until the user confirms and turns it on.

The migration tool previews only the rate-limit fields by default and does not print other user configuration: `mcp/.venv/bin/python scripts/migrate-rate-config.py`. After every runtime that reads the full configuration has been upgraded, add `--apply` explicitly. It first writes a timestamped backup, then replaces the file atomically and checks it by reading it back. Migration keeps the values of the old interval, the daily quota, and the rest of the configuration. It only fills in the new `rate` and the per-platform collection timeout. It does not set `browser.human_input`, and it does not touch `daily.yaml`.

Round 2 addition: the default daily delivery quota is 140 for BOSS and 90 for Zhilian. The other platforms keep their previous defaults. An explicitly larger quota is kept. `setup_check.platform_limits` warns when BOSS is above 150 or Zhilian is above 100.

A detail page first pauses and scrolls at random. The configuration is in `browser.human_input`: `detail_seconds: [3,12]`, `detail_scrolls: [1,3]`. The mouse uses `hesitation_probability: 0.05`, backtracks `hesitation_backtrack: [0.1,0.3]` of the distance already moved, and pauses for `hesitation_ms: [100,400]`. An operation has an extra pause of `long_pause_probability: 0.03` and `long_pause_seconds: [3,10]`. Hesitation time is added on top of the base trajectory time. `mouse_sample_window: 20` stores the average duration of the current driver's most recent N mouse-move calls. With no samples, the estimate is `mouse_point_ms: 1100` milliseconds. The budget uses at least this conservative baseline, so a fast first call does not underestimate the next rate limit. The gesture budget is planned mouse points × estimated time per point, plus `gesture_margin_ms: 5000`, the planned pauses, and the press and release overhead. The outer Ego transport timeout adds the gesture budget, the per-character interval, and the extra pause budget on top of the original page budget. The page wait itself still starts when the call starts. The collection hard deadline still applies. Logs include `planned_points`, `completed_points`, the measured `duration_ms`, `point_avg_ms`, `rolling_point_ms`, `budget_ms`, and the trusted event `isTrusted`. A progress record can retain points already completed when transport times out. An event that cannot be obtained is still marked unknown. Pure geometry and scheduling tests accept a random seed.

Job preflight waits both for an operable button and for an explicit closed, offline, or stopped-hiring state. A closed job is recorded as `skipped/job_unavailable`. A click first scrolls the target to the center and waits until the rectangle is stable, then checks the element actually hit again before submit. Errors are distinguished as `target_geometry`, `target_recheck`, `mouse.down`, `mouse.up`, and `post_click_observation`. A failed click is not replayed. A new tab opened for a Zhilian result is included in the read-only check. The original-site application receipt is separate from the success dialog and from the greeting receipt.

For Zhilian, `verify-receipt` checks both the original-site application record and the exact job's 「立即投递」 (apply now) state. Only an explicit `not_applied` lets an explicit operator call `requeue_verified_not_applied`, which appends an audit record and returns the job to pending delivery. The verification evidence is bound to the job, the attempt, and the latest history ID, and it is valid for five minutes. History is not rewritten. A new round whose result is unclear continues to block redelivery. The notification entry reads the key from the process environment. When the key is missing, it reads `daily.env.json`, which must have mode 600, so `deliver --notify` and daily use the same source.

### HR activity, interview invitations, and greeting effect

Schema v6 stores `hr_activity` (now / today / three_days / week / unknown / inactive), `hr_activity_raw`, `experience`, and `education` in its own jobs database. Only an HR online or active mark, or an explicit recruiting-behavior label, counts as activity evidence. A job's publish time, a reply rate, and the absence of an online mark do not mean the HR is inactive. When the platform page does not provide a value, unknown is stored. BOSS's online boolean, the activity text on Zhilian's staffCard, and 51job's online or recruiting-behavior labels are each parsed in the platform layer. The current Liepin list is unknown when it has no HR mark.

Automatic preview and daily delivery sort inside the existing new-job and old-job batches, first by activity, then by optional experience preference, score, and collection time. The default `engine.minimum_hr_activity: null` does not filter. It may be set to now / today / three_days / week. Once it is set, unknown does not pass either, and an explicit preview checks the same rule. `engine.experience_priority: [应届, 经验不限, 1-3年]` (new graduate, experience unrestricted, 1–3 years) can prefer those experience requirements. The default empty list has no preference. The daily policy of preferring older jobs, the cooldown, and the delivery quota still apply.

The monitor classifies only newly received complete original-site messages: interview invitation, resume request, rejection, question, and other. Explicit rules decide first. The default is `engine.monitor.classification_model_enabled: false`. Only after it is turned on does a message the rules do not cover call the same model, service_tier, key source, and timeout as `scoring`. `classification_model_limit` defaults to at most 5 calls per round across all platforms, with a ceiling of 30. A failed call or an invalid output is stored as other, with confidence 0 and an error marker, and it is not retried. Imported history, excerpts, and status-only records are not treated as model evidence of an invitation. Classification, source, confidence, and model name are written to replies, and the classification queue is persisted with the reply. A crash after the row is stored can continue. A crash after the model has been dispatched is recorded conservatively as worker_interrupted, and it is not paid for again.

`interview_schedule()` returns the list of invitations waiting for the user to confirm. Each item includes the job or chat link, the message time, the original time text, and the form (online / onsite / phone / unknown). A relative time is kept as the original text, and the date is not guessed. An invitation is not accepted automatically and does not create a calendar event. TG uses the separate title “面试邀约（待确认）” (interview invitation, pending confirmation) and reuses the chunked receipt of the original reply notification, so the same item is not pushed twice.

`greeting_stats()` reuses the content hash from `greeting_version()`. Each job is attributed to the version of the first successful delivery. A repeated delivery or reply does not increase the denominator. Only complete original-site replies and interview invitations after that delivery are counted. History that is missing the body is listed on its own as unknown, and the template ID is not guessed. The result is a version summary and a platform × version grouping, with the reply rate, the invitation rate, the reply-to-invitation rate, and a Wilson 95% confidence interval. The default is `analytics.greeting_min_samples: 20`. Below that, the group is marked “样本不足” (not enough samples). The platform, the job, and the length of observation affect the result. The interval cannot prove that the copy caused the effect.

`funnel_stats(group_by='greeting_version')` can group by version. The existing platform grouping also adds `interview_invited`, `invitation_rate`, and `reply_to_invitation_rate`. A confirmed interview is still listed on its own as `interview_scheduled`. An invitation is not treated as a confirmation. `observed_conversion` is the conversion rate attributed strictly to the first successful delivery. `greeting_stats` provides the per-version interval. `briefing()` includes invitation to-dos and copy suggestions based on sample size. The query tools above are read-only. They do not migrate the database, call a model, or visit the original site.

Deployment and rollback still use `scripts/deploy.py`. The v5 → v6 migration runs in a transaction. Before returning to v5, the database backup taken before deployment must be restored. A development check can use `JOB_AGENT_HOME=$(mktemp -d) JOB_AGENT_DEPLOY_REHEARSE=1 uv run python -m unittest discover -s tests -t . -p test_deploy.py -q`. That rehearsal runs FakeLaunchd and a fake browser only in a temporary directory. It does not operate real launchd or a production service.

## Local job-search data dashboard

```bash
job-agent dashboard
job-agent dashboard --out ~/归档/job-agent-看板/dashboard.html
```

MCP `dashboard(out=None)` returns `{"path": "the generated absolute path"}`. The default output is `$JOB_AGENT_HOME/dashboard.html`, and it can be opened directly in a browser. The single file contains every style and the SVG. It can be viewed offline. The page does not connect to the network by itself. Only an intentional click on a job or chat link opens a site. The file is replaced atomically with private permissions. The output path must end in `.html`. It does not start collection, delivery, monitoring, or alerts. It does not create, migrate, or modify the database, and it does not rewrite configuration or state files. It fails when the database is missing or the version does not match.

The cumulative numbers and the platform funnel reuse the local `funnel_stats` definition of deduplicated jobs. A BOSS success means a **chat receipt**. It does not mean the resume was delivered. The HR reply count is the number of jobs that received a reply. An invitation does not mean it was accepted. Company counts are deduplicated with the existing company-name normalization rules. An empty name is not counted. The daily trend uses the configured `engine.timezone` to show the first known delivery or reply date. A resend and multiple replies are not counted again. When an old snapshot has no real action date, the missing count is shown. Collection time, import time, and snapshot update time are not substituted. Today's quota reuses the delivery rate limiter's reservation records and the earlier attempt history (which may include attempts that did not succeed). The quota timezone and cap come from each platform's `rate_policy()`. They are not the same figure as today's successful delivery count. Platform pauses, monitor diagnostics, and the heartbeat come from the last local state. A missing state is shown as not recorded. Live account status is not probed. Recent deliveries include at most 50 jobs. HR replies include at most 30 items, with the first 40 characters of the body. Historical synthetic status messages are not included. Greeting effect reuses the first-successful-delivery cohort, the sample threshold, and the Wilson 95% interval from `greeting_stats`.

To generate a review preview from a production database, first use the SQLite backup API on a `mode=ro` connection to create a consistent copy, **copy** the configuration and the required state JSON into a separate directory, and then point `JOB_AGENT_HOME` at that copy. The HTML and the screenshots contain personal data. Keep them local, and do not commit them to the repository.
