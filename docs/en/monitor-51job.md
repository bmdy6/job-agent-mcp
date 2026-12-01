[简体中文](../monitor-live/51job-status.md)

# 51job status fallback and entry-point evidence (2026-11-25)

Monitoring was checked against reply and status evidence on the original site. This round was read-only. It did not contact HR, send a resume, or deliver, and it did not run collection.

## What each entry showed

| Entry | What was actually observed |
| --- | --- |
| Mobile web | iPhone user agent, 390×844. On the logged-in personal page, “申请记录” (“application records”) only opened the prompt “打开微信小程序，看最新申请记录” (“open the WeChat mini program to see the latest application records”). The logged-in home page hid “求职消息” (“job-search messages”). No message body was found. |
| Desktop messages and XHR | The desktop page still prompts for the WeChat service account. Among the calls the page itself made in Network, user.php has news / coName / jobid / QR metadata and has no message body, time, or ID. The other calls are personal information, recommendations, WeChat bind status, and similar. They do not provide a usable body. |
| My applications | The All view has 3 applications. 已查阅 / 感兴趣 / 邀面试 (viewed / interested / interview invite) each showed an explicit empty prompt. Job and company could be matched stably. |
| WeChat service account (evaluation only) | The local wechat-mac-export README limits itself to ordinary private chats. Its messages.py source skips gh_ official accounts on purpose. The existing 知音 export does not include service accounts. It cannot be reused directly as a live service-account source. The WeChat path was not exported and was not altered. |

The raw Network evidence contains private data. It stays on the machine. Cookies, tokens, HR personal information, and full responses are not committed.

## The approach that was settled on

The 51job temporary page reads All and then the three status filters. It checks the job ID, the company, the job title, and the application date, finishes pagination, and then emits one result. An empty list requires an explicit empty prompt on the original site. A structure change, a failed login, risk control, a pagination loop, or a missing page all fail. An error is not recorded as 无数据 (no data). An explicit in-row “不匹配 / 不合适” (“does not match / not suitable”) can also produce a status. That in-row branch currently has only a synthetic test and no live sample.

A status is not an HR message body. It uses id_origin=application_status on the replies table that already exists, and the schema is not changed. message_id is a local deduplication key made from the job ID, the application date, and the status. It is not a message ID from the original site. The Telegram title and the Telegram body both say “51job 状态变化，没有正文” (“51job status change, no message body”), and they state “首次观测时间 / 原站未提供状态发生时间” (“first observation time / the original site did not provide the time the status occurred”). The first fetch may find a status that already existed, so the status cannot be described as having just occurred. The same application in the same status is notified once. Returning to that same status does not send again. Only jobs eligible for reply monitoring are considered (see the I06 eligibility rules below). The window, the failure retry, and the per-channel receipt that were already in place are used.

This approach watches application status that is visible on the web page. It does not cover WeChat chat bodies. The real time a historical status occurred is unknown when it is first observed. For a status event, the 48-hour window is counted from the observation time. For an HR message that already exists, it is still counted from the message time on the original site.

## What was verified, and what did not pass

- The new tests failed before the fix. After the fix, the full suite of 319 tests PASS with HOME and JOB_AGENT_HOME isolated. compileall succeeded, and the wheel and sdist build succeeded. Under the default configuration on this machine, three existing JD tests go through the local own backend. They passed once the directory was isolated. The real configuration was not changed in order to make the tests pass.
- A live fetch from the Ego Lite source read four pages in about 7 seconds and returned ok / 无数据 (original process material removed). There was no real positive HR status, so no event was fabricated, and a successful delivery or a news reminder was not presented as a reply.
- Synthetic tests cover a positive status and a mismatch status, an explicit empty list, identity, date, and pagination errors, cleanup of the temporary page, the first-observation label, restart deduplication, retry after a notification failure, and no push for a job that was not delivered. A synthetic positive sample is not acceptance on the original site.
- **The item “at least one real 51job reply or status pushed to Telegram, with a screenshot” has not passed.** The wait is for a real application to produce a status event. Monitoring will store it and push it on its own. That item is still awaiting acceptance. This round did not connect WeChat message bodies. The ten-minute arrival delay of a naturally new message was not verified either.

Deployment found that the shared configuration had already gained daily, collect.refresh_daily, and engine.cooldown. The old check of Settings as a whole refused to start. Monitoring now strictly checks only notify, browser, engine.monitor, and the space-isolation fields. The installer checks them read-only and does not write the shared config.yaml back at all, so it does not overwrite collection and delivery settings being changed alongside it. The matching regression was reproduced as a failure first and passed after the fix. The change does not loosen the checks on sending to HR or on delivery.

## The live run after deployment

A new runtime was installed from commit `2b771513e2c5`. The only monitor service was PID 11457. The first round had finished at 11:34: BOSS 110/0, Zhilian 53/0, and Liepin 12/0 were all ok; 51job was 0/0, status=ok, detail=无数据. sent=0 / failed=0 / skipped=10 / suppressed=7. The 51job consecutive-failure state was cleared. This round skipped 10 HR receipts that were already there. The global notification log, including other tasks and historical receipts, has 15 entries and 15 unique keys, with no duplicate. See the run-state note (original process material removed) and the receipt check (original process material removed).

The shared config.yaml was the same byte for byte before and after installation. See the configuration-retention check (original process material removed). The runtime that had failed earlier was kept for investigation. It was not modified and it was not reused. The old watch service was not loaded. The space stays with the resident monitor. No new real 51job status was added this time, so a non-empty side-by-side screenshot of the original-site status and Telegram is still missing. This run cannot be used to declare monitoring fully accepted.

## Reply eligibility (I06)

Monitor ingestion and notification filtering share `Store.list_monitor_jobs()`.
Existing sources retain their exact site job identities. The read-only view uses
append-only delivery history: `sent`, `already_applied`, and both
`application_confirmed_*_unknown` receipts preserve positive application facts.
An unresolved `unverified/interrupted` write-before-effect marker from an
actual attempt also permits listening. A legacy import without attempt provenance
does not establish that boundary. An explicit `not_started` or a verified negative
audit linked to an exact delivery row cancels only that batch's provisional marker.
Missing batch IDs cannot prove two events belong to the same attempt.
Later failed attempts cannot erase earlier positive facts. A preflight failure or
standalone `receipt_unknown` does not establish a possible external effect.

This covers BOSS, Zhilian, Liepin and Nowcoder messages and 51job status observations.
Maimai still has no verified web recruitment-message source. Existing deduplication,
shared pauses and first-poll baselines remain in force. Eligibility does not update
success statistics or queue state, mark unknown outcomes as sent, or authorize retry.
Offline source-to-SQLite regressions do not establish live-site or notification
transport acceptance; notification routing and chunking remain I07 scope.
