[简体中文](../browser.md)

# Browser and task spaces

Ego Lite ([ego(lite)](https://lite.ego.app/)) is a separate free Chromium browser. This repository does not include it. Download the macOS or Windows app from [lite.ego.app](https://lite.ego.app/) and finish onboarding so the `ego-browser` command is on your PATH. Confirm with `ego-browser --help` and `ego-browser skill`. Install steps: [ego lite install guide](https://github.com/citrolabs/ego-lite/blob/HEAD/skills/ego-browser/references/install.md) ([macOS](https://github.com/citrolabs/ego-lite/blob/HEAD/skills/ego-browser/references/install-macos.md), [Windows](https://github.com/citrolabs/ego-lite/blob/HEAD/skills/ego-browser/references/install-windows.md)). Linux has no installer.

The engine drives a running Ego Lite through `ego-browser nodejs` and reuses sessions you logged in yourself. Ordinary Chrome or a CDP address cannot replace this CLI. Live page automation and launchd in this project are macOS-only and these notes were checked against Ego Lite 0.6.3.17. The text printed by your installed `ego-browser skill` is the API that build actually provides. If it no longer matches the task-space calls below, do not assume a newer app is compatible. Without a matching Ego Lite, only offline features work. The Linux / Windows support matrix is in the [README](../../README.md).

## Current connection and task-space lifecycle (2026-11-24)

The owned engine runs `ego-browser nodejs` only through a **running Ego Lite**. It reuses or creates a dedicated Agent space by the configured name. Delivery, collection, and monitoring each use their own space. It does not start another browser instance, and it does not use a CDP proxy.

### Which actions make a space disappear

This is based on the current CLI's `help("TaskSpace.finish")`, `help("taskSpace")`, and `help("claimTaskSpace")`, and on measurements of our own spaces, saved in the lifecycle fixture (the original working materials have been removed):

| Situation | Current evidence and conclusion |
| --- | --- |
| Close a temporary tab while another tab remains | After our own p4 and p2 were closed, space 29 still existed. |
| Close the last tab | Queried immediately after p1 was closed, space 29 was still there. Resolving the same name right after still returned 29. **This run did not reproduce “closing the last page deletes the space immediately”.** The observation window was very short, so asynchronous cleanup or behavior on another version cannot be ruled out. |
| `finish({keep: []})` with no protected tab | The built-in help says explicitly that this closes the space. This run returned `closedSpace=true / preservedUnmanagedCount=0`, and our own space was then gone from the list. This is the deletion condition confirmed this time. |
| finish while keeping pages, or while user or unmanaged pages exist | The help says the keep / protected policy affects whether the whole space closes. This run did not borrow a user page to verify this branch. Do not force-close those pages in order to clean up a space. |
| User takeover, the space is inactive, or the name is owned by the user | This is a control problem. It is not the same as already deleted. A same-name user-owned space reports `EGO_TASK_SPACE_NAME_IN_USE`. The help requires user approval before claim. Do not quietly take it back, and do not work around it by creating another space with the same name. |
| The user closes or deletes the space from the UI | This run did not operate the user interface to verify this, so it cannot be used to decide that an earlier event was triggered by the user. |
| Automatic deletion on timeout or idle | The skill and API help read at the time of P0 gave no TTL, and no long-running experiment was done then. The later A/B measurement from R is below. |

**Why spaces 14 and 23 disappeared today is still unknown.** There is no deletion-event record for them, and there is no finish receipt from that time. “The number is gone” is not enough to tell finish, a user action, asynchronous cleanup, and other causes apart. The single experiment above cannot be used to infer a historical cause, and the old experience that “closing the last page always destroys the space” should not keep being treated as a current guarantee. Full event times and receipts (the original working materials have been removed).

### How the engine should manage spaces

- The name is configuration. The numeric ID is the result of the current connection and is not hardcoded as persistent configuration. At the start of a round of work, resolve by name, and create a same-name Agent space only when it is truly missing. When the space is alive but has no Page, `newPage()` is required. Do not assume `p1` is always there. API help and measurements (the original working materials have been removed).
- During delivery and monitoring, keep one anchor tab of our own. Open a separate temporary Page for each job, and close that Page when it is done. Do not close the user's login page, and do not `finish` when the process ends either. In the historical forensics, finish removed a space that had no protected page. The current implementation always keeps the anchor and Agent ownership. Lifecycle evidence (the original working materials have been removed).
- On user takeover, inactive, or a same-name user-owned space, stop and wait until the user explicitly continues. Rebuilding a missing space cannot bypass control. `claimTaskSpace` and `takeOverTaskSpace` are not shortcuts for automatic recovery. Built-in help excerpt (the original working materials have been removed).
- A rebuild after a true absence only restores the browser container. Whether a delivery was already submitted has to be checked against the original site and the persistent queue. An unclear result stays `unverified`. It must not be sent again because the space changed. This is a requirement of the engine implementation. P0 A did not implement or verify the engine's recovery logic.

When investigating, record the time, the space name and current ID, the temporary Page label, the close or finish action and its receipt, and ownership. Do not record cookies, securityId, chat body text, or URLs from other spaces. Forensic run A's lifecycle fixture contains only our own space state and the boolean check “28 still exists”. When the experiment ended, our own space was finished.

## Round 2 lifecycle correction

The process does not call `finish` when it ends either. Shutdown closes only the temporary pages this instance created. The anchor page is always kept, and the task space stays held by the Agent. Do not close the last page, and do not take over a user space. The old “finish + keep on exit” rule is abolished, because keep still hands the space back to the user.

## Measured idle reclaim and keepalive (2026-11-24)

Observed in full for 60 minutes: B was still present at minute 25 and was already missing at minute 30. A ran one lightweight call every 5 minutes. All 13 sample points were alive and the call succeeded, always the same space 47. The measurement supports idle reclaim, and it supports using a 300-second keepalive.

### Method and evidence

- Environment: a running Ego Lite 0.6.3.17 (Chromium 156.0.8078.96, embedded Node v24.22.1). No other browser instance was started.
- At 2026-11-24 20:55:48 (UTC+8), 「job-agent 保活测试 A」 (job-agent keepalive test A) = 47 and 「job-agent 保活测试 B」 (job-agent keepalive test B) = 48 were created. Each had only p1 `about:blank`.
- Every 300 seconds, A resolved its own TaskSpace by ID, then ran `evaluate("1")` on p1. After B was created, it was not resolved again and its page was not visited again.
- Every 300 seconds, `listTaskSpaces()` was called. Only the existence and ownership of these two names and IDs were saved. B was not rebuilt along the way, finish was not called, and no other experimental space was added.
- The first sample was about 24 seconds after creation. Later samples were taken every 300 seconds from the creation time. Timestamps were recorded in UTC and are converted to UTC+8 below.
- The original 13 sample records (the original working materials have been removed), the help excerpts (the original working materials have been removed), the real-driver lightweight check (the original working materials have been removed), and the cleanup receipt (the original working materials have been removed) have been archived.

| Time (UTC+8) | Minutes after creation | A=47 | B=48 | A evaluate |
| --- | ---: | --- | --- | --- |
| 20:56:12 | 0.4 | present, agent | present, agent | 1 |
| 21:00:48 | 5 | present, agent | present, agent | 1 |
| 21:05:48 | 10 | present, agent | present, agent | 1 |
| 21:10:48 | 15 | present, agent | present, agent | 1 |
| 21:15:48 | 20 | present, agent | present, agent | 1 |
| 21:20:48 | 25 | present, agent | present, agent | 1 |
| 21:25:48 | 30 | present, agent | missing | 1 |
| 21:30:48 | 35 | present, agent | missing | 1 |
| 21:35:48 | 40 | present, agent | missing | 1 |
| 21:40:48 | 45 | present, agent | missing | 1 |
| 21:45:48 | 50 | present, agent | missing | 1 |
| 21:50:48 | 55 | present, agent | missing | 1 |
| 21:55:48 | 60 | present, agent | missing | 1 |

### What this can confirm

This round supports the judgment that “an Agent space left with no operation for a long time is cleaned up, and a periodic lightweight call can keep it alive”. Spaces were not continually created, and B still disappeared, so “each new space crowds out an old one” cannot be the only explanation. Querying the space list by itself did not keep B alive. A's operations included both resolving the TaskSpace and evaluate. This round cannot tell those two actions apart as the one that renewed the space.

Sampling every 5 minutes can only place B's disappearance between minute 25 and minute 30. It cannot prove a fixed 30-minute TTL, and one set of samples cannot guarantee the same result on every version, in every window state, or across system sleep. Without Ego's deletion events and its internal cleanup implementation, the individual reasons historical spaces 14, 23, 28, 43, 45, and 46 were deleted still cannot be read backward as confirmed.

The current CLI `--help`, `ego-browser skill`, the TaskSpace and Page help, and the local API reference do not describe a space TTL, an idle threshold, or a lease. `help("ttl")`, `help("idle")`, and `help("lease")` all return Unknown helper. `finish({keep: []})` is still the active close condition the help states explicitly.

### Keepalive in the new engine

```yaml
browser:
  keepalive_seconds: 300 # 默认 5 分钟；0 表示关闭
```

The default is the 300 seconds A used in this round, clearly shorter than B's 25–30 minute disappearance window. The driver thread starts only after the process has obtained its own space. Monitoring, delivery, and collection all receive this configuration, and they can still touch the anchor lightly during a poll interval or a delivery wait. Keepalive is serialized with foreground commands. It does not drive the same driver concurrently.

- When the name exists and is owned by the Agent: keep our own `about:blank` anchor, and evaluate `1` only on that anchor. If the anchor is missing, add our own page. Do not navigate a user's page.
- When the name is truly missing: create a space and an anchor with the same name. When an ID the process already knew changes, the rebuild is reported through the Telegram channel that is already enabled. Obtaining a space for the first time is not treated as a loss alert.
- A Space kept by a long-lived caller can open a new temporary page for a later read. An old Page stays bound to the old space ID. Clicks, sends, and navigation are not migrated and are not replayed. An unclear result is still recorded as `unverified` by the original queue, and that platform is stopped.
- On user takeover, inactive, a same name that belongs to the user, or an ambiguous duplicate name: stop keepalive for that name and alert. The current instance no longer resolves it, and it does not claim or takeOver. The user has to check it explicitly and restart.
- On a CLI timeout or an ordinary keepalive failure: do not replay page actions, and do not treat the error as “the space is missing” in order to bypass control. Consecutive keepalive errors of the same kind alert only the first time, and the counter resets after recovery. A TG failure is only logged. It does not overwrite the business result.
- Shutdown first stops the corresponding keepalive, then cleans up its own temporary pages, and does not finish. The anchor is kept. **After the process exits there is no more keepalive, and the anchor can still be reclaimed for being idle.** The next run resolves it by name again. System sleep, and a very long foreground command, can also delay keepalive. Permanent survival is not guaranteed.

TG follows `notify.enabled`, the enabled Telegram channel, and the environment variables. When notifications are off, only the log remains. This task does not actually send TG, does not deliver, and does not send an HR message.

## Offline evidence boundary

Platform fixtures are redacted DOM fragments. They keep class, hierarchy, and generic interface copy, and they replace identity, job, message, attachment, and ID. They can be used for parsing and deduplication tests. They are not a complete web page, and they are not a real send receipt. The keepalive observation supports idle reclaim and renewal by a periodic call only on that version. It does not prove a fixed TTL.
