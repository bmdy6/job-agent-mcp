[简体中文](../settings.md)

# Configuration management

Configuration changes go through the MCP tool `update_settings` or the CLI `job-agent settings`. `config` remains a compatibility alias and uses the same service. `--apply` on the old migration script also delegates to that service. It no longer backs up and overwrites the YAML itself.

```sh
job-agent settings show analytics
job-agent settings set analytics.activity_days 14 --reason '调整统计窗口'
# 检查预览后确认；多字段用 PATH JSON 成对传入
job-agent settings set analytics.activity_days 14 --reason '调整统计窗口' --confirm
job-agent settings history
job-agent settings rollback <id>
job-agent settings rollback <id> --reason '撤销窗口调整' --confirm
```

A string value is passed as a JSON string, for example `mode '"practice"'`. Lists, booleans, and numbers are also passed as JSON. The default is preview only. MCP `update_settings(changes, confirm=false, actor=null, reason=null)` accepts the same dotted-path object, and it writes only when `confirm=true`. actor defaults to the current system user. The operator can be labeled with the CLI `--actor` flag or the MCP `actor` argument. source is set automatically to cli, mcp, or service. When no reason is given, the operation type is recorded. actor is the operator's own declaration. It is not an authenticated identity.

Before a write, fields, types, ranges, and related constraints are checked against the existing model. Credential fields and path fields cannot be rewritten through set. After confirmation it holds the lock shared with daily and refuses a change that runs at the same time as the daily task. Existing YAML comments, newlines, and content that is not the target are preserved. After the write, the model is reloaded and checked. It does not restart services, change launchd, or start delivery.

## Company application cooldown

`engine.cooldown.company_days` defaults to 30. A normalized company can receive one application in the window across roles, recruiters and platforms. `engine.cooldown.block_replied_company_days` defaults to 30 and blocks new applications when that company has recent nonempty inbound or outbound chat messages. System messages do not count. Each accepts an integer from 0 to 3650; 0 disables that rule independently.

The existing `engine.cooldown.days` rule (default 30, range 1–3650) still checks company, role and recruiter identity. Disabling company cooldown does not disable this legacy rule. History includes `sent`, `application_confirmed_greeting_unknown` and `application_confirmed_attachment_unknown`; existing uncertain-effect protections remain. Planning and the atomic SQLite reservation before submission both check cooldown. Authorized followups on the original job retain their separate eligibility rules.

```sh
job-agent settings set engine.cooldown.company_days 30 engine.cooldown.block_replied_company_days 30 --reason 'Set company cooldown'
# Review the preview, then add --confirm to save. This does not start delivery.
```

`engine.cooldown.company_patterns` replaces the company normalization regex list. Defaults remove parenthetical notes, legal suffixes and common technology industry suffixes, matching “示例软件技术有限公司” with “示例”. Empty normalized names never match other companies.

## History and rollback

Old versions live in `$JOB_AGENT_HOME/config-history/` (the default home is `~/.job-agent`). The file name contains the UTC time, a random suffix, the first changed field, and the source file name. When one change touches several fields, the full field list is in `changes.jsonl`. The directory mode is 0700. Snapshot and log mode is 0600. A snapshot saves the original bytes, including whether the original file existed, its mode, and the SHA-256 metadata. Snapshots contain private configuration. They should not be committed or uploaded.

config.yaml is always backed up. daily.yaml is also backed up when it owns a field that was modified. The two files belong to one transaction. `changes.jsonl` appends a pending, applied, or failed event. It records the operator, the source, the field's old value and new value, the reason, and the rollback source. Only a version that passed the check after the write, and that successfully recorded applied, can be rolled back. A preview, a change that alters nothing, or a validation rejection does not create history.

At most 50 YAML snapshot files are kept by default. Cleanup removes the oldest transaction as a whole and does not split a two-file version, so a mixed transaction can leave 49 files. Audit rows continue to be kept. A version that has been rotated out shows `available=false`. A cleanup failure includes `retention_warning` in the success result. The configuration and the applied record are still valid.

`rollback <id>` restores the complete files from **before** that change, including comments, newlines, and the state in which the original file did not exist. Other changes that happened later in the same file are undone as well. It first backs up the current version and records a new rollback transaction, so the rollback itself can be undone with the new ID. After a rollback, the current model is validated as well. If the historical configuration is incompatible with the current schema, the current files are restored and an error is reported. While reading a rollback, the snapshot hash is checked. A symlink, an unknown ID, and a damaged snapshot are rejected.

An ordinary failure, and Ctrl-C, restore every file changed in this operation. A power loss or SIGKILL cannot run the restore. pending is not treated as success. Inspect the snapshot and the configuration in private before handling it. Do not retry blindly. A write failure or an audit failure keeps the snapshot for investigation. If the history log is damaged, further appends are refused.

The audit and history interfaces record a redaction marker and a summary for greetings, fact text, recipient IDs, and full connection URLs. The exact values remain in the protected snapshot. Do not put an HR name, a message body, a URL, or a key in the reason either. The CLI does not create an extra run log.

## Production directory inventory

```sh
python3 scripts/home_inventory.py --report /tmp/home-inventory.md \
  --archive-script /tmp/archive-home.py
```

The inventory reads only file names and metadata. It does not open the database or a log body. Unknown items and runtime data are kept conservatively. Directories such as runtime, deployments, backups, and evidence are kept whole. Only logs and bin are expanded. The report and the script must be written outside the production home.

The script previews by default. Only after Claude has reviewed the script, the inventory, the callers of the four temporary scripts, and how they have been running, may `python3 /tmp/archive-home.py --execute` be run. Every file labeled “可以归档” (can be archived) and every file labeled “可以删除” (can be deleted) is only moved into `backups/archive-<date>/`. It checks the inode, size, modification time, and file type of every candidate, and it stops before moving if any of them changed. A symlink is rejected, and so is a target directory that already exists. It does not overwrite, and it does not delete directories recursively. If execution is interrupted, files that were already moved stay in the archive. Inventory again, then review again.

## Public repository sync

`scripts/job-agent-sync-public.sh` is a reviewable versioned script. It excludes root `result*.md`, DONE, and shots, and the internal plans, tasks, and migrations. `--export-only` only exports from the local origin/main into a target that does not yet exist. It does not fetch, commit, or publish. A normal sync keeps the existing fetch and the local public commit, and it does not push automatically. The paths can be set with `JOB_AGENT_PRIVATE_REPO`, `JOB_AGENT_PUBLIC_REPO`, and `JOB_AGENT_PUBLIC_LICENSE`.

## llm: models, usage, and cost

`llm.models.<name>` defines `base_url`, `model`, `service_tier`, and `pricing`. `scoring.model_ref` and `greetings.generate.model_ref` refer to the scoring model and the greeting model. Reply classification uses `llm.reply_classification.model_ref`. The references can also be set together at `llm.scoring.model_ref` and `llm.greetings.model_ref`, and those two take priority over the references in the old purpose sections. When no reference is set, the old `scoring.model/base_url/service_tier` and `greetings.generate.model/service_tier` continue to apply. Reply classification follows the scoring configuration. Credentials, timeouts, and the scoring input limits still come from the original `scoring` configuration.

```yaml
llm:
  models:
    primary:
      base_url: https://api.openai.com/v1
      model: your-model
      service_tier: priority
      pricing: {}  # 未配置价格，不包含任何内置真实价格
  scoring:
    model_ref: primary
  greetings:
    model_ref: primary
  reply_classification:
    model_ref: primary
  budget:
    daily_cost: null
    daily_calls: null
    currency: null
```

When a price is configured, `input_per_million`, `cached_input_per_million`, `output_per_million`, and `currency` must all be filled in. The numbers come from the billing rules of the service you actually use. Input tokens already include the cached input. The cost is `(input − cached input) × input unit price + cached input × cached unit price + output × output unit price`, then divided by one million. When a price is missing, only tokens and call counts are recorded, and the display is 「费用未知（未配置价格）」 (cost unknown, price not configured). A price is not inferred, and historical records are not backfilled. The cost stays unknown on an HTTP failure, a timeout, or missing usage. When the model output is invalid but usage was returned, the call is still booked.

The global money cap is `llm.budget.daily_cost`. The per-purpose caps are `llm.scoring.daily_cost`, `llm.greetings.daily_cost`, and `llm.reply_classification.daily_cost`. `daily_calls` can likewise be set globally and on each purpose. The greeting's existing `daily_budget_calls` continues to take the stricter value. The compatibility purpose fields `scoring.daily_cost` and `greetings.generate.daily_cost` remain, and the unified llm section takes priority. The default money cap is `null`. The day is the calendar day of `engine.timezone`. Once the cap is reached, scoring stops, greetings use the configured fallback copy, and reply classification degrades conservatively. Only one TG budget alert is enqueued that day, and the normal notification queue sends it.

The money cap is based on actual usage that has already been returned. A single in-flight request can carry the cost across the cap. The next request stops. When a money limit is configured, only one in-flight call is allowed inside the same limited scope, so concurrent calls cannot slip past the check. A call that is interrupted and has no usage keeps an unknown result and is not retried automatically. A person has to check the `in_progress` row in the ledger before handling it. When no price is configured, the money limit is not enforced, and the call-count limit still is. When a price is configured but a call's usage is missing, later requests that are constrained by the money budget pause, so an unknown spend is not treated as zero and called again. Different currencies are not added together. When a money budget is configured, `currency` can be set. A mismatch blocks the call.

`$JOB_AGENT_HOME/llm-usage.sqlite3` stores a unified ledger with no body text: the call ID, run_id, purpose, date, model, tokens, cost, and a price snapshot. The original greeting ledger and `scoring_items.usage_json` also keep the cost. Reply classification previously had no call ledger. The unified ledger fills that in. `funnel_stats.llm_usage`, the offline dashboard, and the daily TG delivery summary provide per-purpose figures for today and for the most recent 7 calendar days including today. History from an old version that recorded no price is not marked as zero cost. Reports read the old greeting ledger and the old scoring ledger compatibly, and they keep the old tokens and the unknown cost. Old scoring has only the run's creation time, and the date is attributed by that time.

## profile: identity section

```yaml
profile:
  name: 候选人
  role: 做软件开发的
  availability: ''
  graduation: ''
```

Fill in your own name, the kind of work you do, and when you can start. `availability` and `graduation` may be empty. Identity lint uses the values here. Every field that is non-empty must appear in the first paragraph, and a fixed personal name is no longer matched. The default prompts, the fallback copy, and the style templates refer only to the identity in the configuration. They do not carry the repository author's personal experience. A fixed `engine.platforms.<platform>.greeting` is still the full copy the user maintains.

```sh
job-agent settings set profile.name '"候选人姓名"' --reason '设置个人资料' --confirm
job-agent settings set profile.role '"做软件开发的"' --reason '设置工作方向' --confirm
job-agent settings set profile.availability '"下月可以到岗"' --reason '设置到岗状态' --confirm
```

## prompts: prompt and template overrides

Scoring, greetings, reply classification, and the fallback copy use `scoring.md`, `greeting.md`, `reply_classification.md`, and `fallback.md`. The read order is:

1. The local file path set explicitly in `prompts.scoring`, `prompts.greeting`, `prompts.reply_classification`, or `prompts.fallback`.
2. The file of the same name under `$JOB_AGENT_HOME/prompts/`.
3. The `job_agent/prompts/` file shipped with the installed package.

An explicit path that does not exist, or a file that is empty, is an error. The default prompt is not quietly substituted. To keep the local-path permission boundary of the settings tool, a change made through settings may only point at a Markdown file under `$JOB_AGENT_HOME/prompts/`. Any other location is set by the user directly in the YAML. `{name}`, `{role}`, `{availability}`, and `{graduation}` are supported. `{availability_clause}` and `{graduation_clause}` automatically add a leading comma when the value is non-empty. These placeholders are replaced only once. JSON braces, and any other placeholder in the user's text, stay as they are.

```sh
job-agent settings set prompts.greeting '"$JOB_AGENT_HOME/prompts/greeting.md"' --reason '使用自己的提示词' --confirm
job-agent settings set greetings.generate.hook_prefixes '["岗位里提到", "看你们在做"]' --reason '调整开头词表' --confirm
```

`greetings.generate.templates_path` still accepts a personal YAML style sample. When it does not exist, the package file `prompts/styles.yaml` is used. The default word lists are in `prompts/vocabulary.json`. `greetings.generate.hook_prefixes`, `hook_suffixes`, and `closing_lines` can override them. A personal sample also supports the placeholders above. The sample is used only to learn the tone. Facts still come from the configured facts and from stories that have been confirmed.

`deploy.label_prefix` defaults to `com.job-agent`, and the monitor label is `com.job-agent.monitor`. Any other prefix produces `<prefix>.job-agent-monitor`. An old installation, for example, should keep the original prefix explicitly. The daily-task label stays `com.job-agent.daily`. When `deploy.py` finds that the same data directory already has a different monitor label, it refuses the deployment before it stops services, and it requires the original prefix to be configured first. It does not rename, delete, or install another monitor on its own. Before upgrading an old installation, use the new version's settings command to set the profile, the prompt overrides, and the original label prefix, and then start the deployment transaction.

## followup: follow-up when HR has not replied

Off by default: `followup.enabled=false` and `followup.auto=false`. After new deliveries, the daily task selects follow-ups, and the summary lists “跟进” (follow-up) on its own line. With `auto=false`, it pushes “公司｜岗位｜话术” (company｜job｜wording) once a day, and only to the Telegram channel that is enabled. It does not enter the send queue. It sends only when `auto=true` is set explicitly, and it still requires `engine.live_send_enabled=true`, `engine.dry_run=false`, and the daily delivery switch. When daily delivery is turned off, automatic follow-up stops as well.

```yaml
followup:
  enabled: false
  auto: false
  after_days: [1, 3]  # 每个岗位随机取闭区间内的整数天，首次规划后固定
  max_age_days: 7
  daily_limit: 10
  messages:
    - 你好，我还在关注这个岗位。有需要补充的材料或项目细节，随时找我就好。
  generate:
    enabled: false
```

A candidate must have a first-delivery record of `sent` (a reconciled `sent_confirmed` is also `status=sent` in v7), must have no record of that job at all in `replies`, must have reached the persisted number of wait days, and must be no more than `max_age_days` from the first delivery. Reaching the wait days exactly, or the maximum age exactly, is inside the window. A later receipt or a later reconcile does not reset the age of the first delivery. A historical time with no timezone follows the Store's UTC convention. An old mark that says the job was already followed up is also excluded. A platform that has been deleted, has no URL, is disabled, or is paused does not take part. Only a platform with `greeting_mode=send_message` whose adapter explicitly supports follow-up is eligible. That is currently BOSS.

Each job is followed up at most once. The random number of wait days, the daily preview, and the attempt mark are all stored in `jobs.sqlite3`, with no schema upgrade. Follow-up uses the existing immutable batch and `delivery_queue`. The original first-delivery history and the quota records are kept. A follow-up consumes quota, and it is not counted in the success total of new deliveries. The delivery event is marked `kind=followup`. It reuses the delivery time window, the platform lock, rate control, that day's platform quota, and a positive receipt. Before sending, it checks the time window and the replies again. BOSS opens only an existing conversation, checks the job against the conversation identity, and stops if a message from the other party is present. An unclear result is kept and is not retried. The same batch, if it was deferred before any side effect because of the time window, the quota, or a busy platform, can be continued by a later daily task. After the configuration changes, a batch that is already frozen still requires the configuration to match.

When generation of the wording is turned on, it uses the same `llm.greetings` model, billing, and budget as greetings, and the same `profile` and prompt-override mechanism. `prompts.followup` points at a custom file, which may also be placed at `$JOB_AGENT_HOME/prompts/followup.md`. The default prompt is shipped with the package and contains no personal information. The copy is 20–50 characters. It reuses the greeting blacklist, the sentence-length check, the terminology check, and the number check, and it also rejects contact details, identity information, urging, and a sentence that repeats the original greeting. On a generation failure, an exhausted budget, or a failed check, it picks a valid piece of copy at random from `followup.messages`. Configured copy has to pass the checks too. If there is no valid copy, nothing is sent. Whether the wording is natural, and whether it states a fact the lexical checks did not catch, still has to be reviewed in the default TG preview.

After deployment, Claude runs the following settings commands, preview first and then confirm. auto stays false, so this does not start sending follow-ups to HR:

```sh
job-agent settings show followup
job-agent settings set followup.enabled true followup.auto false followup.after_days '[1,3]' followup.max_age_days 7 followup.daily_limit 10 --reason '启用每日跟进预览'
job-agent settings set followup.enabled true followup.auto false followup.after_days '[1,3]' followup.max_age_days 7 followup.daily_limit 10 --reason '启用每日跟进预览' --confirm
job-agent settings show followup
# 如需按岗位生成文案，单独预览并确认；会使用模型预算：
job-agent settings set followup.generate.enabled true --reason '生成跟进预览文案'
job-agent settings set followup.generate.enabled true --reason '生成跟进预览文案' --confirm
# 安全停用：
job-agent settings set followup.enabled false --reason '停用跟进' --confirm
```

The exact text of `followup.messages` is stored only in the private configuration snapshot. The settings history log uses a redaction marker and a summary. Preview wording is kept only in the private database and in TG. It is not written into the daily result report.

## qa: standard answers to common questions and suggested replies

The private file defaults to `$JOB_AGENT_HOME/qa.yaml`. The format is “question category → standard answer”. See `qa.example.yaml` at the repository root. The example is not loaded into the runtime automatically. Fill in your own real answers first. Supported categories include expected salary, the reason for leaving, when you can start, your current city, whether you accept outsourcing, and whether you can work overtime. A custom category matches when the category name appears directly in the message. When one message matches several categories, all of them are given to the model as reference. If the file is missing, the format is invalid, a key is duplicated, the file contains a YAML alias, or the size limit is exceeded, no suggestion is given. The original reply notification is still kept.

The configuration field `qa.path` can name another path (`$JOB_AGENT_HOME` and `~` are supported). Changes still go through settings:

```sh
job-agent settings show qa
job-agent settings set qa.path '"$JOB_AGENT_HOME/qa.yaml"' notify.draft_reply true --reason '启用问答库建议回复'
job-agent settings set qa.path '"$JOB_AGENT_HOME/qa.yaml"' notify.draft_reply true --reason '启用问答库建议回复' --confirm
# 可选：引用已配置的命名模型，MODEL_NAME 替换为 llm.models 中已有的名称
job-agent settings set llm.draft_reply.model_ref '"MODEL_NAME"' --reason '选择回复建议模型'
job-agent settings set llm.draft_reply.model_ref '"MODEL_NAME"' --reason '选择回复建议模型' --confirm
```

A message that does not hit the QA library can also be drafted by category, using profile, `greetings.generate.facts`, and the confirmed `greeting-facts.yaml`. The default is empty, so a draft is produced only for a QA-library hit:

```bash
job-agent settings set notify.draft_reply_categories '["question","resume_request","interview"]' --reason '按经历起草回复'
```

When `notify.draft_reply=true`, an HR reply is matched to a standard answer before it is pushed to TG, then rewritten into a suggestion for that message. The push attaches “建议回复（未发送）” (suggested reply, not sent) and the original chat link. A status-change record does not produce a suggestion. A category that does not match keeps the original notification. On a model failure, an exhausted budget, or a failed output check, the original text of the standard answer is attached. The same reply, once drafted, is stored in `jobs.sqlite3`. A repeated push does not call the model again. **A reply is never sent to HR automatically.**

`llm.draft_reply` supports `model_ref`, `daily_calls`, `daily_cost`, and `currency`. It shares the `llm.budget` total and the billing records. When no named model is set, the scoring model is used (a legacy configuration that explicitly sets `notify.ai.model` stays compatible with that model and address). Credentials and timeouts use the shared scoring settings. `prompts.draft_reply`, or `$JOB_AGENT_HOME/prompts/draft_reply.md`, can override the prompt. Do not put a salary answer, an HR name, a message body, or a chat URL in a settings reason or in a public log.

See [tiering and grounded tailoring](tailor.md) for configurable scoring bonuses, truth sources and the human approval CLI.
