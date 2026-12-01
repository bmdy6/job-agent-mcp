[简体中文](../deploy.md)

# Unified deployment

New owners should first complete the [local quickstart](quickstart.md), then install Ego, log in themselves and separately authorize a single monitor pass. Native deployment requires the default `$HOME/.job-agent`; custom homes are supported for manual use and injected-controller rehearsals only. First deployment starts monitoring; keep `daily.enabled: false` until daily automation is separately authorized.

Monitor and heartbeat launchers resolve configured Telegram tokens from the environment, then the private (0600) `daily.env.json`, then the optional legacy key file. An invalid private file stops startup instead of silently falling back. Only configured Telegram token names are exported to the monitor child. Daily loads all values from this file, including scoring credentials. MCP needs the walkthrough's wrapper to load the file for scoring.

`scripts/deploy.py` builds `~/.job-agent/runtime/<12-character commit>/` from a specified committed revision, including its own `.venv`. It uses the local `origin/main` by default. It does not fetch, pull, or switch the main repository on its own. Daily tasks and monitoring share `runtime/current`, and the symlink is switched with an atomic rename. Python 3.10+, Git, and uv are required. Native service control requires macOS user launchd.

When daily tasks and monitoring are deployed, both must use the same reviewed runtime. This page describes the deployment mechanism. Running a deployment still requires the target commit to be reviewed and other writers to be stopped first.

## Production operation order

Stop write activity from the MCP and the CLI first, including collection, scoring, and manual delivery. During deployment, do not restart the job-agent MCP, and do not pull the main repository that is the MCP entry point before the deploy. The script refuses active own-tasks and checks the running locks for daily, collect, and monitor. A hand-written SQLite script, or a second MCP, is outside those locks. The operator has to stop it beforehand.

Run the following in the deployment code directory that passed review. The unmarked `deploy.py` line uses origin/main. The commented line pins one reviewed commit:

```sh
export PATH="$HOME/.local/bin:$PATH"
git fetch origin
uv run --project mcp python scripts/deploy.py --inventory
uv run --project mcp python scripts/deploy.py                       # 默认 origin/main
# 或固定一个已审查提交：uv run --project mcp python scripts/deploy.py --revision <full-commit>
```

One deployment proceeds in this order:

1. Check Label and JOB_AGENT_HOME on the existing plists. Back up both plists, the load state, config.yaml, daily.yaml, and the previous current target.
2. Stop monitoring and wait until the original PID has exited. Unload the daily calendar so it cannot fire during the migration.
3. Back up jobs.sqlite3 with the SQLite backup API, including records already committed in the WAL. The backup mode is 0600.
4. Build the new runtime from the committed `mcp/uv.lock` with git archive and `uv sync --frozen --no-editable`. The environment is placed at runtime/.venv, and the Python requirement is the one pyproject declares. deployment.json is written after a complete build. An existing incomplete directory is refused for reuse and left for a person to inspect.
5. Validate the existing configuration through the new runtime, and smoke-test it with a temporary database, FakeBrowser, and the real poller. The smoke test does not open web pages, send notifications, or deliver.
6. Migrate the database of the actual deployment target automatically with the new runtime's Store. Schema v4 adds the owned scoring tables. Schema v5 adds the monitoring baseline and session-summary tables.
7. Switch current atomically, and write the two plists atomically and separately. The switch finishes while both services are stopped. On failure, the whole set of state is restored.
8. Reinstall the daily plist. The calendar stays, and RunAtLoad plus a 1800-second interval trigger are added. Then start monitoring. Daily does not set KeepAlive and is not kickstarted. On start it checks that day's completion marker and the active window first. While deployment holds daily.lock, it does not deliver. Monitoring must finish one new poll on the new PID with no failures. The default wait limit is 600 seconds, and `--health-timeout` changes it.

After the output shows `status: deployed` and a new poll record, the Mac main repository can pull the deployed commit, and then the MCP can be restored. Verify background upgrades and MCP reconnection separately:

- `setup_check.deployment` and MCP `status.deployment` retain the installation target's `commit/schema_version/runtime` and the querying client's `executing_commit`. A worktree without a deployment manifest returns null for `executing_commit`; its client version cannot be confirmed from the manifest.
- `reply_monitor_status.deployment` (also `status.monitor.deployment`) preserves the background process's saved startup identity. Queries never overwrite it with the current installation target. With no background record, the existing keys return null and `verified: false`.
- `reply_monitor_status.installation_deployment` identifies the current installation target; `client_deployment.executing_commit` identifies the querying client when known. Neither proves the background version. Check a running PID, a `last_poll_at` after this deployment, and the background `deployment.executing_commit` matching the reviewed target. A stopped process's historical record remains visible and does not mean it is running.

Reconnecting MCP does not upgrade the background service. Deploying the background service does not reload an existing MCP process. Check both identities separately.

For an MCP registered from a source checkout without a deployment manifest, verify the querying client separately:

1. Inspect the effective registration in the environment of the client you are using. Choose the corresponding read-only command:

   ```sh
   codex mcp get job-agent
   # For Claude Code instead: claude mcp get job-agent
   ```

   Check the executable, absolute `--project` path, launcher path and `JOB_AGENT_HOME`. Another client's registration is not evidence for this client. If a launcher wraps startup, check which project it actually imports. Inspect environment values locally; do not copy them into public logs.
2. Replace the example path below with the registered `--project` path. Verify the repository and full commit against the reviewed target. If the path differs, correct this client's registration using the [Mac setup guide](../mac-quickstart.md), rather than updating a different checkout.

   ```sh
   git -C "/absolute/path/to/job-agent/mcp" rev-parse --show-toplevel
   git -C "/absolute/path/to/job-agent/mcp" rev-parse HEAD
   git -C "/absolute/path/to/job-agent/mcp" status --short
   ```

   Uncommitted source changes affect execution too. A matching HEAD with a modified worktree does not establish that the reviewed commit is running unchanged.
3. Use the current client's MCP reconnect/restart control. If unavailable, end and restart only the current CLI session. Call `setup_check()` and `status()` in the new connection. Do not use global `pkill` or stop other clients or the background monitor to refresh MCP.
4. Use that client's startup logs or process information to identify its new MCP child process after reconnection. Correlate its actual launch command, project path, PID and start time. On macOS, inspect the MCP PID already identified as belonging to this client:

   ```sh
   ps -p "<MCP_PID>" -o pid=,ppid=,lstart=,command=
   ```

   `reply_monitor_status.pid` belongs to the background monitor, not MCP. Source mode may still return null for `executing_commit`. Without evidence of a new process and its launch path, report only the verified disk checkout and reconnection attempt. Git HEAD, callable tools and the installation target's `commit` (sometimes displayed as installed commit) do not establish that this client loaded the target version. Keep that uncertainty explicit and verify the background identity separately as described above.

`service.deployment.status()` is the shared deployment-status interface. A Telegram command entry point should reuse it. Real sending and receiving of Telegram commands still has to be accepted on its own in that notification environment.

The transaction acquires the daily lock before taking its snapshot or stopping either service. An active daily run makes the CLI return exit code 75 and reason `daily_busy`. The ops controller retains the confirmed merge SHA, then retries on a later poll after the lock is free.

## Daily tasks and credentials

config.yaml, daily.yaml, daily.enabled, delivery quotas, and secret files are left unchanged. An existing calendar, environment variables, and temporary cap parameters of the daily task are kept. hour and minute are read from the merged configuration only on the first install. A redeploy does not turn daily tasks on. When the calendar reaches its set time, it still runs under the authorized configuration that was already there.

The monitor launcher `monitor-launch.py` reads the configured token environment variables by default. `JOB_AGENT_LOCAL_KEYS_FILE` can name an optional local key file. Environment variables take precedence. Daily tasks can use the private `daily.env.json` of `daily-launch.py`. The deployment itself does not read the vault or print credentials. Launchers, Ego Lite pages, platform logins, and Telegram credentials have to be accepted separately in their own deployment environment.

The executable install entry points of the old install-daily.py and install-monitor.py are disabled, and they point operators to deploy.py. Only the plist and bootstrap helpers that existing tests still use remain. If the old watch service is still installed, the unified script refuses to run before it stops services. The old service has to be retired explicitly.

## Rollback

```sh
uv run --project mcp python scripts/deploy.py --rollback
```

This restores current, both plists, and the load state from before the previous deployment. When the schema is the same, database records added after that deployment are kept. Rollback can be repeated. A deployment that has been undone is removed from the active history. The rollback itself also keeps a safety backup. The script does not delete any runtime snapshot.

A move from v4 back to v3, or from a first install back to no database, needs an explicit database restore:

```sh
uv run --project mcp python scripts/deploy.py --rollback --restore-database
```

Services are stopped first. The latest database from before the rollback is saved to the safety_backup path that the command prints, and then the pre-deployment backup and the services are restored. **Restoring the database undoes records written after that backup, including the matching delivery deduplication and pause state.** The operator has to check deliveries added since the backup, and risk-pause records, before the old timer is restored, so those records are not processed again. The newer data stays in the safety backup. The script does not try to migrate v4 data backward to v3, and it does not merge the two.

An ordinary failure — build, smoke test, migration, plist, bootstrap, health check, or Ctrl-C — tries to stop the new services, archive the database from the failure, and restore the pre-deployment state. If that restore itself fails, the script reports the error and keeps the backups. It does not report the rollback as finished. SIGKILL, power loss, and similar events cannot run the Python restore flow. Stop every writer and both services first, inspect `deployments/<id>/before.json`, the database backup, the plists, and current, and recover by hand. Do not deploy again without that check. Backups live in JOB_AGENT_HOME/deployments/ and are not cleaned up automatically.

## Snapshot cleanup

```sh
uv run --project mcp python scripts/deploy.py --inventory
```

This command is read-only. It does not call launchctl, create a directory, or delete a file. It prints each directory, the full-commit clues, every plist reference, current, and the reason the directory is kept. It keeps the latest three versions, any snapshot that is referenced, the snapshots the latest rollback needs, and directories whose identity is unknown. An old snapshot's Git hash is taken from the directory name only. The files inside are not checked one by one. `candidate` only marks a directory a person might clean up. Deleting it needs a separate confirmation.

The one-off inventory write-up for old snapshots has been removed. Run inventory again for the current picture.

## Local ops PR reservation recovery

`job-agent ops status` shows held local PR receipts. The controller can recover
the repository from a matching legacy repair task. It starts fresh checks for
an inactive, unbound receipt with no repair attempts, and archives receipts
from other repositories after their workers have finished. Each archived
receipt remains in the local ops ledger.

For an unresolved reservation, first identify the original PR and task and
verify that the earlier worker and its subprocesses have stopped. Also check
the original branch for a push whose result was lost. Then use
`job-agent ops release-local-pr NUMBER --head STORED_HEAD_SHA --confirm-worker-stopped`.
The command matches the full stored head, archives the receipt, and frees the
slot. The next scheduled poll can evaluate the PR afresh.

## Isolated rehearsal and the full test suite

```sh
cd mcp
PATH=$HOME/.local/bin:$PATH JOB_AGENT_DEPLOY_REHEARSE=1 \
  uv run python -m unittest discover -s tests -v
```

The test creates a temporary JOB_AGENT_HOME and a LaunchAgent directory, and it injects LocalLaunchd into Deployer. It does not call launchctl. Daily only registers in-memory state. Monitoring starts a real separate Python child, the existing monitor.runtime loop, and FakeBrowser. Collection sources are empty, notifications are off, and the vault is not read.

The rehearsal really archives and installs a historical v3 commit and the current v4 commit, migrates, switches, and watches a new poll under a different PID. It refuses a cross-schema rollback that does not explicitly restore the database, then rolls back and checks the new poll. Without the opt-in, this heavier test is skipped. The other deployment-transaction tests still run. `JOB_AGENT_REHEARSAL_DIR=/tmp/<new-directory>` keeps the full receipt. `JOB_AGENT_DEPLOY_REVISION=<commit>` pins the v4 revision used in the rehearsal. The new directory must not exist yet. The test does not reuse or overwrite a rehearsal that is already there.

Deployer's home, agents, and launchd can be injected. A custom path is refused when no controller is injected, so a temporary plist cannot operate a production service label. bootout and PID waiting, bootstrap retries, and the fresh-poll condition of native launchd have separate synthetic tests. A real macOS bootstrap and a real website poll are left to production deployment acceptance.

## Closing out temporary scripts

Four temporary scripts in the production directory are listed only as archive candidates. They are moved after Claude reviews them. This code does not perform that move:

| Original script | What it actually did | Replacement |
| --- | --- | --- |
| wk.sh | Pull a revision, stop daily, deploy, overwrite the weekend quota configuration by hand, then start again | After fetch, use deploy.py. Change the quota with settings set engine.weekend_daily_limit |
| dep.sh | Pull a revision, stop and start daily by hand, and run deploy.py | Use the unified deployment transaction directly. Do not add a separate kill or kickstart |
| night-deploy.sh | Poll whether daily is running, deploy, and record the result | deploy.py --wait-idle 7200 --health-timeout 900. On timeout it exits and does not stop daily |
| apply-smallco.sh | Overwrite the whole staged configuration, hand-edit the daily-last-run state, then start daily | Use settings set for business fields that have to be kept. There is no entry point for hand-editing a state marker |

The comment in the next block says to run it only after the person responsible for deployment has reviewed the target commit, and that this task does not run it:

```sh
# 由部署负责人审查目标提交后执行；本任务不执行
uv run --project mcp python scripts/deploy.py --revision origin/main --wait-idle 7200 --health-timeout 900
```

`--wait-idle` is a bounded read-only wait on daily.lock. It does not create the lock and it does not send a signal. It is an extra wait before deployment. The original transaction still takes every lock it needs after that wait. If a new task appears between the end of the wait and the real lock acquisition, deployment refuses and restores service state, which is the behavior it already has. Configuration management and directory inventory are in [settings.md](settings.md). The standalone heartbeat installer manages only the extra heartbeat service. It does not build a runtime snapshot and it does not switch one.


## Ops poll logs

The scheduled controller records redacted failures in `$JOB_AGENT_HOME/logs/ops.log`.
It keeps these logs within the configured observability size and backup limits.
For failures before the controller runs, check `logs/ops-launcher.log` in the
same directory. This file rotates at 5 MB and keeps five backups. New ops
LaunchAgent installations discard stdout and stderr. Existing installations
retain their legacy root-level `ops.log` as history. Manual
`job-agent ops poll` still prints its result and errors in the terminal.
