[简体中文](../daily-pacing.md)

# Daily tasks

`collect.platform_timeout_seconds: null` (the default) is computed from each platform's page budget × operations per page × the average interval, plus the expected rest and a margin. `operations_per_page` defaults to 2. When JD fetch is on, `details_per_page` is added as well (default 30). `timeout_margin_seconds` defaults to 120. Pagination inside a platform, and the actual length of the list, change how many operations really run. The budget is an estimate. The hard timeout remains. An explicit number keeps a manual timeout override. A 600 already present in configuration is an explicit override too. Switching to the automatic calculation means changing that value to null.

The daily JSON `summary`, and the notification, include collection status, the page count, deliverable candidates (jobs that pass local eligibility, activity, and the cooldown filter, before the quota and this round's cap cut the list), cooldown exclusions, the number of contact receipts that actually succeeded, and the reason for zero deliveries. A successful BOSS contact does not mean the resume was delivered.

Collection, delivery, and monitoring use `$JOB_AGENT_HOME/<platform>.automation.lock`, a non-blocking flock. When the lock is busy, the platform is not accessed. The lock file must not be deleted. The process releases it when it exits. For the round, collection and delivery each hold the platform lock they have acquired. Monitoring holds the lock for that platform's read cycle.

`delivery.max_parallel_platforms` defaults to `1`, preserving serial delivery. Set `2..6` with settings, for example `job-agent settings set delivery.max_parallel_platforms 3 --confirm`. Parallel workers each own a browser, SQLite connection and `<engine.task_space_name>-<platform>` space. Each platform remains serial and retains its automation lock, persistent pacing, hourly/daily caps and allowed hours. Daily old-before-new ordering is local to each platform, so another platform's new jobs can proceed while a slow platform handles old jobs. Identity cooldown checks and reservations before external effects are atomic across platforms. Unknown receipts are never replayed. Errors are isolated by platform; stop requests and SIGTERM stop new claims, join in-flight work and release locks after outcomes are persisted. Follow-ups retain their existing serial path and shared budget.

An external resume sync has to run the whole platform operation through this same entry point, including the read, the upload, the save, and the read-back. For example:

```sh
python3 scripts/platform-lock.py boss -- ego-browser nodejs /absolute/path/boss-resume-sync.mjs
```

A busy lock exits with code 75. Every worker process must use the same JOB_AGENT_HOME. An older sync script that calls the browser directly from outside is outside the Python lock. Connecting it requires this wrapper entry. This work does not deploy other agents that are already running, and it does not change them.

If the target does not match after a BOSS click, the flow only opens the existing conversation and checks it. It does not click 立即沟通 ("contact now") again, and it does not send. skipped/not_started requires that the target and the current conversation each have a unique identity, that both have loaded completely, and that two reads found no outbound message. If the target cannot be found, the load is incomplete, a default message is present, or a form has already been submitted, the result stays unverified.


## Shared detail budget for lists and backlog

`details_per_page = D` caps distinct detail candidates per list response (default 30).
`0` or `fetch_jd: false` disables details. Duplicates across this run are selected once
and do not spend another page slot. Hard-filtered rows are excluded except under
`refresh_daily`, preserving its existing refresh behavior. Lists and cursors are saved before details.

The per-platform, per-run detail request cap is `daily_page_limit × D`, shared by
current lists and backlog. Fresh candidates come first; backlog spends only the remainder.
Rows seen in this run cannot bypass their page cap via backlog; unselected rows remain
eligible in later runs. With no new lists the same cap permits catch-up; a zero page cap
disables catch-up. Backlog retains newest-first ordering. Once finite lists finish,
repeated catch-up runs can drain missing JDs without replaying completed lists.
Continuous arrivals above capacity offer no oldest-row latency guarantee; run catch-up
after lists finish, still subject to all rate limits.

Examples, assuming rate and time budgets permit:

- Page cap 1, D=1, three eligible rows: at most one detail now and one per backlog-only run.
- Page cap 2, D=1, two pages with three distinct rows each: at most two details now;
  a backlog-only run also permits at most two.
- Page cap 3, D=1, only one new page: at most one fresh detail and two old backlog details.
- D=0 permits no details. Duplicates and filtering can reduce these counts further.

`check_collection.detail_budgets` and each platform's runtime `detail_budget` expose
`per_page`, `cycle_limit`, and `backlog_only_limit`. Runtime `details_selected` counts
planned candidates; `details` still counts successfully saved JDs. Failed or empty reads
also spend a candidate opportunity and a shared operation. Search steps and details
retain the persistent shared limiter; smaller explicit hourly/daily limits and timeouts
can tighten actual access further.

## Catch-up and resume after boot

The daily LaunchAgent keeps the configured 08:00 calendar trigger, and it also sets `RunAtLoad=true` and `StartInterval=1800`. This is a LaunchAgent of the logged-in user. It starts after the Mac user logs in, and it depends on an Ego Lite logged-in session. It is not a daemon that starts before login. The entry point adds `--scheduled`. It takes `daily.lock` first and checks `daily-last-run.json` against the Mac local date. When `status=completed` and `started_at` is today, it exits at once. Every other state, including running with no finished_at, can continue. Outside the active window it holds the lock, checks every 30 seconds, and waits until the next active window.

The active window reuses `rate.allowed_hours` and `rate.timezone` of delivery or collection platforms that are enabled. The run may start when any one of those platforms is inside its window. Each of the others is still stopped by its own rate limiter. When none of those platforms is enabled, the window is 09:00–21:00 in Mac local time. A collection result already finished for that day is reused. An unfinished collection resumes from the SQLite cursor that is already there. Sent history, unconfirmed receipts, attempt quota, and platform pauses stay protected by SQLite. `NotStarted` goes back on the queue only when a persisted event proves that no side effect occurred. Any real uncertain receipt still blocks a retry. A transient collection failure, or a delivery that still has work left, is not written as completed. Reaching the daily quota, a feature that has not passed acceptance, or a persistent risk-control pause still follows the original rule and is not cleared on its own.

If the connection to Ego fails, `open -g -a "ego lite"` runs only inside the safe boundary of resolving the namespace. A read-only CLI/CDP probe then waits until it is ready. The default wait is 60 seconds. `browser.startup_timeout_seconds` may be set from 5 to 300. On failure the run writes `ego-startup-failure.json` and alerts through the Telegram channel that is already configured. The same failure is cooled down for 300 seconds across processes. Clicks, typing, and navigation are not replayed on their own, and a space the user is controlling is not taken over.

The heartbeat uses the time of a successful poll. A failed poll does not refresh it. A daily task uses the time it first started, `last_progress_at`, and delivery and collection progress read from SQLite. Restarting on the interval alone does not refresh business progress. An alert carries the stage, the step, the reason code, and the time of the last success, and it is sent only as a Telegram sendMessage. The comments in the default configuration below mean, in order: monitoring has gone more than three configured poll periods with no success; inside an active window the daily task should have started and did not; the day is unfinished and there has been no progress; and this is the gap before the same ongoing problem is alerted again. Configuration (defaults):

```yaml
observability:
  heartbeat_stale_polls: 3  # 监听连续超过三个配置轮询周期无成功
  heartbeat_daily_grace_minutes: 30  # 活跃时段内应启动但未启动
  heartbeat_daily_stale_minutes: 120 # 当天未完成且无进展
  heartbeat_cooldown_minutes: 120   # 同类问题持续存在时的重复提醒间隔
```

After the merge, Claude deploys with `scripts/deploy.py`. The unified deployer also reinstalls the plist described above. The install entry point of the old `install-daily.py` is disabled. Trigger updates go through `scripts/deploy.py` only. During deployment, daily.lock protects the schema switch. If RunAtLoad exits because it meets that lock, the following 30-minute trigger runs the catch-up. A real boot after deployment, recovery from a dropped network, Ego startup, and arrival of the Telegram message each need their own acceptance. Local unit tests do not perform a live delivery.

## Uncertain result (unverified)

The default is `engine.stop_on_unverified: false`. A job whose result is uncertain is skipped and is never resent automatically. The other jobs on the same platform continue as usual. The platform is not paused, and there is no alert. The summary counts these as unverified_skipped.

When the setting is `true`, the following conservative policy is used:

- One unverified result (an uncertain outcome) on a platform stops only that platform for this round. That job is never resent automatically.
- This round's state is recorded as deferred. After the cooldown `daily.unverified_cooldown_minutes` (default 30 minutes), the trigger that fires every 30 minutes continues the jobs still left on that platform.
- If that platform reaches `daily.unverified_daily_stop` uncertain results on the same day (default 3), it stays stopped until the next day. Risk control, login failure, and a space error still stop under the original rule and are not cleared on their own.
- Hitting the day's page cap for collection (collect `daily_limit`) is treated the same way as a collection timeout. It no longer blocks delivery of jobs that are already stored.
- If the 51job apply button cannot be located before the click (resolve / target_geometry), the first visible button is tried once more. If that also fails, the result is recorded as skipped/not_started. It does not count as an uncertain result.

## Weekday rules and the order they apply

The engine and each delivery platform accept `day_limits` and `day_allowed_hours`. Weekday keys accept only `mon/tue/wed/thu/fri/sat/sun`. Which day today is comes from `engine.timezone`. A day that is not set keeps the configuration it already had. A cap of `0` means no delivery on that day. The example is merged into nodes that already exist. The comment on `weekend_daily_limit` says the old field stays compatible, and that null turns the old rule off:

```yaml
engine:
  weekend_daily_limit: 2 # 旧字段继续兼容，null 关闭旧规则
  day_limits: {mon: 10, sat: 2, sun: 2}
  day_allowed_hours: {sat: ['10:00', '16:00'], sun: ['14:00', '18:00']}
  platforms:
    boss:
      daily_limit: 20
      day_limits: {mon: 5, sat: 1}
      day_allowed_hours: {sat: ['11:00', '15:00']}
```

The platform's rule for that day takes precedence over the global rule for the same day. The final cap is `min(the platform daily_limit, that day's day_limits from the platform or else from the global settings, and weekend_daily_limit on Saturday and Sunday)`. An item that is not set does not enter the minimum. An explicit `rate.daily_limit` can tighten the result further. It cannot raise the final cap. The old `weekend_daily_limit` is an extra cap on Saturday and Sunday, so when both ways of writing the cap are present the stricter one is the one that applies. In the BOSS example above, Monday's cap is 5, Saturday's is 1, and Sunday's is 2. Attempts are counted on the calendar day of `engine.timezone`. A failed attempt and an uncertain-result attempt consume quota as well. That count is separate from the number of successful receipts.

The delivery hours for the day come from the platform `day_allowed_hours`. If that is absent, they come from the global setting for the same day. If that is also absent, they come from the platform `rate.allowed_hours`. A window may cross midnight, for example `['21:00', '02:00']`. The start and the end cannot be the same. Whether the current time is inside the window is still judged in that platform's `rate.timezone`. The weekday is chosen with `engine.timezone`. The rules take part in daily candidate selection, in live delivery rate limiting, and in the scheduled wait. They leave a collection platform's own rate configuration unchanged.

## Shared MCP settings tool and CLI

`get_settings(section=None)` returns the full user configuration after `load_config()` has merged and validated it, together with the model defaults. `section` is an optional dotted path, for example `engine`, `engine.platforms.boss`, `collect.filters`, or `daily`. A section that is not recognized, or that is not configured yet, is an error. Whichever section is selected, today's cap and usage for each platform are attached. Usage accounts for both limits. `attempts_used` is the persisted attempt count for that day in the engine time zone. `rate_used` reuses the rate limiter's reservation records and the historical deduplication rule. It is counted in the platform's `rate.timezone`, and it includes an operation that was reserved and then interrupted. `used=max(attempts_used, rate_used)`, and `remaining=max(0, limit-used)`. A collection reservation does not use up delivery quota. With no database, usage is 0. When a database exists but cannot be read safely, usage and remaining are `null`, and `usage_status` is `unavailable`.

```json
{"settings":{"daily_limit":20,"enabled":false,"day_limits":{"sat":1}},"today":{"date":"2026-11-28","timezone":"Asia/Shanghai","usage_status":"available","platforms":{"boss":{"enabled":false,"limit":1,"used":0,"remaining":1,"allowed_hours":["11:00","15:00"],"hours_timezone":"Asia/Shanghai"}}}}
```

The example above leaves out the other platform parameters inside `settings` and the other platforms inside `today.platforms`. A real response contains every field of the selected section, and that day's state for all six platforms. A disabled platform still shows its configured cap, marked `enabled:false`. The displayed cap does not mean delivery is allowed.

`update_settings(changes, confirm=false)` takes an object from dotted paths to JSON values. The Pydantic model is a field allowlist. Ranges, enums, unknown fields, and cross-field constraints all have to pass. Several related fields can be changed in one call, for example a greeting length the model accepts together with the greeting text. It covers platform switches, daily_limit, rate, weekday rules, company, title, and salary filters, collection keywords and cities, greeting text, attachment_name, the daily switch, and the other model parameters. A nested object that is not empty is expanded into updates of the leaves. An empty plain mapping can clear weekday rules or city codes. Replacing a whole parent that carries credentials, or clearing that parent, does not bypass the restriction. Deleting a field is not supported, and neither is an update by list index.

Credentials and local file paths are returned only as `{"configured": true/false}`. For `*_env`, the flag is whether the current process has the matching environment variable set. The other protected fields mean a configuration reference is present. They do not mean a credential in the vault has been resolved or checked. The call does not return the environment-variable name, the vault reference, or the secret value. It does not read the vault, and it does not change the process environment. `key_source`, every `vault_*`, `*_env`, `*_path`, `*_token`, `*_secret`, and `*_key` cannot be modified. Those are managed by the local trusted configuration process. A model API address and a browser connection address can be changed when model validation accepts the value. Only an HTTP or WS address with no username, no password, no query string, and no fragment is accepted. If the URL already stored contains credentials, the response shows only whether it is configured, and it does not return the address. `attachment_name` is the attachment's name on the platform, and it can be changed in the normal way.

Call example:

```json
{"changes":{"engine.day_limits.sat":2,"engine.platforms.boss.daily_limit":10,"daily.deliver_enabled":false}}
```

Preview return shape (the example lists only one change):

```json
{"applied":false,"changes":[{"path":"engine.day_limits.sat","before":null,"after":2,"file":"config.yaml"}],"backups":{}}
```

After reading the preview, apply the same `changes` with `confirm:true`. Confirmation returns the same structure, with `applied:true`. `backups` maps each file name to the absolute path of its timestamped backup, for example `config.yaml.backup-20261128-100000-123456`. When nothing actually differs, the result is `applied:false, changes:[], backups:{}`.

A preview does not take a lock, does not make a backup, and does not write configuration or the database. The MCP call itself still follows the existing redacted audit in `activity.jsonl`. On confirm, the same non-blocking `daily.lock` that daily uses is acquired first. If daily is running, or waiting on its schedule, the call is refused with `Daily round already running`. The lock file is not deleted, and the process is not interrupted. The lock covers the read, the validation, the backup, the write, and the read-back. Every write that actually happens backs up `config.yaml`. When `daily.yaml` is changed, that file is backed up too. The original permissions are kept. Backup files are mode 0600.

The edit replaces the target value, or inserts the target block, at the YAML node's location. Comments, quotation, order, and whitespace outside the target stay. Multiline text keeps its block style and the comment at its head. The inside of a list or mapping block that is replaced as a whole is generated from the new value. A duplicate key, an anchor, an alias, or a merge key causes the edit to be refused, and the original file is left as it was. By default the field is written to `config.yaml`. If the field comes from `daily.yaml`, it is written back to that file. The existing shallow-merge rule applies: a direct child of the same section in `config.yaml` replaces the whole corresponding block in `daily.yaml`. After the write, `load_config()` has to validate the result and check that the target value is the one in effect. On failure, every file the write touched is restored. A file that did not exist before is removed. The backups remain. The write does not restart a service. A process that has already started keeps the configuration it loaded. A new call, or the next round, loads the new configuration. The LaunchAgent calendar trigger for daily.hour and daily.minute still has to be reinstalled afterward by the deployment flow. This tool does not run an install script.

Tool annotations: `get_settings` uses the existing READ hints (`readOnlyHint=true, openWorldHint=false`). `update_settings` uses WRITE hints (`readOnlyHint=false, destructiveHint=false, idempotentHint=false, openWorldHint=false`). The default call is only a preview, and it is still declared as a writable tool. A validation failure, or a busy lock, comes back as an MCP tool error. A CLI error writes JSON to stderr and exits with code 1.

The CLI and the MCP call the same service. Values are JSON. Text has to include the JSON double quotes:

```sh
job-agent config show
job-agent config show engine.platforms.boss
job-agent config set engine.day_limits.sat 2 engine.day_limits.sun 2
job-agent config set engine.day_limits.sat 2 engine.day_limits.sun 2 --confirm
job-agent config set collect.keywords '["Agent开发工程师", "AI应用开发工程师"]' --confirm
job-agent config set engine.platforms.boss.greeting_max_length 100 engine.platforms.boss.greeting '"您好，想了解这个岗位。"' --confirm
job-agent config set daily.deliver_enabled false --confirm
```

Changing a delivery switch or a greeting does not grant the user's authorization for a particular delivery. An interactive send still needs a new complete preview and an explicit confirmation. A change to the engine configuration invalidates confirmation of an older batch. Tests and rehearsals always use a temporary `JOB_AGENT_HOME`.
