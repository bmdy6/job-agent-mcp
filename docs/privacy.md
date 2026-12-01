# Local diagnostics, backup and data lifecycle

`job-agent privacy` never uploads, sends, logs credentials, opens a browser or
starts services. Preview is the default. Keep all paths below outside the active
home, on a private local disk. Output parents must already exist. Permission,
checksum and SQLite errors fail the operation; errors expose only their type.

```sh
job-agent privacy diagnostics
job-agent privacy diagnostics --output "$HOME/support.json" --confirm
# Inspect support.json locally before choosing whether to attach it to an issue.
job-agent privacy backup
```

The support JSON contains the installed version/source revision, known table row
counts, schema version, exact delivery reason enum counts and one aggregate count
for other reasons. It excludes config, environment, logs, SQL definitions, table
names outside the fixed list, model names, filenames, paths, URLs, IDs, resume/JD
and HR text. Missing databases stay missing. Counts can still reveal activity;
review the entire JSON before sharing. There is no automatic upload.

## Private complete state backup and recovery

Backup contains **private plaintext**, including credentials, HTML, messages,
configuration history, outbox targets and deployment rollback archives. It is not
a support bundle or encrypted storage. Use disk encryption and private storage;
do not attach it to an issue. Files are 0600 and directories 0700 even with a
permissive umask. The manifest lists file hashes, not credential values.

Before confirming, let in-flight work finish and stop **all** writers: daily,
monitor/watch, heartbeat, ops controller/workers, collection/delivery/scoring,
MCP clients, settings edits and deployment/install processes. Prevent scheduled
restarts as well. Follow [deployment operations](deploy.md) for your installed
service inventory; this command does not stop processes or manipulate launchd.
`--writers-stopped` is your attestation, not a lock or an automatic check. A
metadata check detects some accidental changes but cannot prove quiescence.

```sh
# Only after all writers and schedulers are quiescent:
job-agent privacy backup --output "$HOME/private-job-backup" --confirm --writers-stopped
job-agent privacy restore --source "$HOME/private-job-backup" --output "$HOME/job-recovery"
job-agent privacy restore --source "$HOME/private-job-backup" --output "$HOME/job-recovery" --confirm --writers-stopped
```

Each SQLite file is copied using SQLite backup, including committed WAL pages,
and checked for integrity. The three active databases (`jobs.sqlite3`,
`llm-usage.sqlite3`, `greeting-generation.sqlite3`) retain unknown attempts,
pauses, approvals, notification outbox, budget reservations and generation claims.
**Three independent SQLite backups are not a cross-database transaction.** Keep
all writers stopped throughout the entire backup and restoration.

All regular home files are included, including legacy state and `deployments`.
`runtime` (executable environments), lock files and SQLite WAL/SHM/journal sidecars
are excluded. Symlinks or special data files cause failure rather than silently
omitting external data. External resume/config references, Ego session data,
environment variables, OS keychain/vault entries and installed service definitions
outside the home require a separate private backup. Empty directories are not
preserved. Reinstall the pinned runtime version before using restored state.

Restore verifies every listed hash, rejects traversal/symlinks and only creates a
**new** directory. It never overwrites an existing home or replays its old WAL.
Keep the original home and rollback archives until recovery is verified. Check
all three restored ledgers, outbox receipts/targets, persisted pauses and unknown
attempts offline; tests exercise the real queue and generation-claim guards.
Do not restart workers just to validate restore. A stale backup lacks attempts,
budget reservations and notifications created later: reconcile that newer state
before any resumption, or an old snapshot can permit duplicate effects. Paths in
config/plists/deployment metadata are preserved, not rewritten for the new home;
review them privately and use the existing deploy procedure for service setup.

## Data flow, retention and credential changes

| Data | Destination / lifetime / manual cleanup boundary |
| --- | --- |
| Resume/profile, JD, QA, prompts; HR text used for classification/suggestions | Selected model provider when that capability is enabled. Review effective provider/model and prompts first; provider retention is governed by its own policy. Local SQLite is not encrypted. |
| Reply text, job links and summaries | Enabled Telegram/Webhook recipients. HTTPS is transport protection, not end-to-end encryption or recipient access control. Old recipient copies cannot be recalled locally. |
| Main DB activity, attempts, approvals, outbox, pauses; auxiliary budget/claim ledgers | No new automatic expiry. Do not delete to resolve privacy or retry problems: deletion destroys replay, budget and deduplication protection. |
| Logs | Size rotation uses configured `observability.log_max_bytes` and `log_backups`; new/reopened command logs are 0600, log directory 0700. Incident projections have their existing 30-day rotation. Existing unrelated archives are not automatically rewritten. |
| HTML, config history, legacy state, private backups and deployment archives | May contain raw private data; no general automatic expiry. Preview inventory locally, preserve required rollback/audit evidence, then explicitly choose individual obsolete artifacts for manual deletion. No cleanup command deletes anything automatically. |

Rotate/revoke a model key at the provider, update its existing environment/vault
reference privately (never put the value in command arguments), and restart the
processes that inherited it. Previously reserved calls/claims remain reserved;
a key change does not authorize replay or increase budget. Remove exposed keys
from external history and revoke them rather than relying on local redaction.

Preview target changes through `settings show notify` and the existing protected
settings flow. New intents use the effective target; already persisted target
bindings/manifests retain their original destination and content. Existing legacy
rows follow their transport's compatibility rules; this command does not rewrite
any binding or migrate outbox formats. Resolve old pending work before switching
recipients; changing a target cannot recall an already sent message. Revoke old
bot/webhook credentials and rotate recipient access separately.

When an Ego session expires or CAPTCHA/2FA/risk controls appear, keep the persistent
pause and have the account owner use the official interface. Do not export session
cookies, solve/bypass challenges or clear pause/audit history as a repair. Resume
only after the owner resolves the original condition using the normal guarded flow.
