[简体中文](../monitor-live/README.md)

# Reply-monitor round 1 live acceptance (2026-11-25)

> Follow-up on 2026-11-25: 51job was changed to a read-only application-status fallback. A live fetch returned `ok / 无数据`. None of the three applications then on record had a viewed, interested, or interview-invite entry. There is still no sample of a real 51job event pushed to Telegram, so acceptance is not complete. [Evidence and limits from this round](monitor-51job.md). The rest of this page is the round-1 historical record. It is not the current state after that follow-up.

This branch was authorized for a temporary deployment. After Claude reviews and merges, the final install has to be done again from a commit snapshot of main. Existing conversations were read only through the Ego Lite namespace `job-agent 监听`. No HR message, resume, or application was sent. The delivery space and the other services were not operated.

## Scope of the historical check

The body on the original site and the body in Telegram were checked against each other. Private messages, message IDs, and screenshots of the original site have been removed. This historical record keeps the method and the limits. Current platform status is in the repository README.

## Platform boundaries

BOSS virtual-list scrolling reuses row numbers, so an existing chat is opened by the conversation's stable ID. Each message's own time is read, and the job and the conversation identity are checked. A Liepin system welcome (extType 201/202) is not a human reply. A missing job mapping no longer blocks the whole platform by mistake. A human message still requires a unique job mapping.

The 51job desktop page shows a WeChat service-account bridge. The adapter in place cannot obtain the body, the time, or a stable message ID. The live fetch reported `receipt_unknown`. That is unfinished acceptance. It must not be written up as “无数据” ("no data"). This part still needs acceptance on the original site. It is not finished body monitoring.

The 51job desktop offered only a message-bridge prompt (original process material removed).

Private full logs, the old configuration, and backups do not enter the repository.

After three 51job fetch failures in a row, Telegram received one platform alert. The other platforms kept running:

The real 51job Telegram alert (original process material removed).

Live MCP stdio acceptance: `reply_monitor_status`, `status`, and `briefing` returned the same service and the same PID. `confirm=false` was rejected. After stop, the service was confirmed offline. `confirm=true` started a new PID. The MCP already configured in the user's client still pointed at the main directory. After Claude merges, the client has to be reconnected so it loads the new code. This round did not change the global client configuration.

## Final service acceptance

- The temporary runtime was commit `5eccaa55de50`. Commits after it contain only tests and acceptance material. The old watch service was unloaded. launchctl lists only `com.bmdy6.job-agent-monitor`.
- PID 55776 was the SIGKILL target. Within 1 second, launchctl showed the new PID 58021. The new process then updated its state and finished a live fetch. Receipts went from 10 to 10. The existing count on each receipt was unchanged, and there was no duplicate key. After the restart, sent=0 and skipped=10. The full counts are in restart-check.json (original process material removed).
- Full round before the restart: BOSS 110/0, Zhilian 53/0, and Liepin 12/0 were all ok. 51job was 0/0 with receipt_unknown. Liepin's 12 items were system events or non-HR events. HR replies were 无数据.
- Full round after the restart: BOSS 110/0 and Zhilian 53/0 were both ok. Liepin hit page_timeout on that round and was isolated. 51job was still receipt_unknown. That round's timeout must not be rewritten as success or as 无数据.
- The Telegram page actually showed 10 replies in this project's own format (still 10 after the content was deduplicated) and 1 alert. Trusted time samples earlier than the cutoff were 0 this time. Another 7 old migrated records whose time zone was unknown were suppressed. The 48-hour boundary, expiry, and the restart policy are covered by unit tests.
- The final full suite was **312 tests PASS**. A clean commit snapshot was also 312 PASS. The wheel and sdist build succeeded. This pull request on GitHub has no automatic checks. A 51job body fetch is still missing, and so is a check that a naturally new HR message arrives within ten minutes. The pull request stays a draft, and the issue stays open.
