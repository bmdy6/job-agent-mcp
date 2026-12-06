[简体中文](../daily/README.md)

# Daily collection and delivery: live acceptance record

This is the record of one live acceptance run on 2026-11-25 with Ego Lite. launchd fired on its own at 11:36, and the full round finished from 11:36:07 to 11:50:24. That run used 1 page per platform and at most 3 jobs from the original batch. The timer was put back to 08:00 every day, and the temporary parameters were removed. The figures below are what that run recorded. They are not a procedure for repeating those live results without Ego Lite.

## Measured figures

| Platform | List rows stored or refreshed | New | Refreshed | Collection filter marks | JD backfill | List rows the parser skipped | New jobs with a complete JD and HR |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| BOSS | 15 | 6 | 9 | 0 | 9 | 0 | 6/6 |
| Zhilian | 20 | 7 | 13 | 3 | 20 | 0 | 7/7 |
| Liepin | 35 | 18 | 17 | 0 | 14 | 0 | 0/18: risk control aborted |
| 51job | 19 | 2 | 17 | 3 | 16 | 1 | 2/2 |
| Total | 89 | 33 | 56 | 6 | 59 | 1 | 15/33 |

The filter marks come from the minimum-salary configuration that was already in place. Automatic delivery still included those jobs. The 51job parser skipped 1 row. The parser that was in place can skip an unsupported company page or a duplicate ID in the list. The original round did not save a finer reason, so this record cannot say which of those it was.

| Platform | Selected in the original round | Success / failure / skip in the original round | Final state after the original batch was rechecked | Actually sent |
| --- | ---: | --- | --- | ---: |
| BOSS | 3 | 0 / 1 / 2 | 2 in cooldown, 1 job does not exist | 0 |
| Zhilian | 3 | 0 / 1 / 2 | 3 in cooldown | 0 |
| Liepin | 0 | 0 / 0 / 0 | risk control; delivery was not entered | 0 |
| 51job | 0 | 0 / 0 / 0 | risk control; delivery was not entered | 0 |

Both failures in the original round happened before anything was sent. The BOSS site itself showed that the job does not exist. The Zhilian selector included a parent container that had already changed, and navigation timed out at 3 seconds. Status recognition and the navigation wait were fixed. Only those original two jobs were rechecked. No extra job was added for acceptance. In the end all 6 unique jobs were skipped. A skip is not a successful delivery.

The old-job boundary was ID=696. The IDs actually selected were 23, 182, 207, 586, 480, and 491, all inside that boundary. Jobs collected as new were not delivered. The internal acceptance records are not published with the public source.

## Acceptance items

- [x] launchd was moved temporarily to about 5 minutes later and finished collection, then delivery handling, then the Telegram summary on its own. The internal trigger evidence is not published with the public source.
- [x] Unit tests passed for the six cooldown rules, cross-platform ID isolation, the 30-day boundary, historical identity snapshots, old-job order, quotas, both switches, locks, and the guard that blocks a resend after an uncertain receipt.
- [ ] Every new job on the four platforms has a complete JD and HR: Liepin risk control left 18 records unfilled.
- [x] Every job actually selected was an old job. No new job was picked ahead of them.
- [x] The Telegram collection result and the delivery summary were received, and screenshots were taken.
- [x] The README records the time, how it is turned off, the logs, and the risk-control recovery method.
- [x] The timer was restored to 08:00, with no temporary acceptance cap left. The internal restore evidence is not published with the public source.

After the monitoring implementation was brought in, 346 unittest items passed, and the sdist and wheel build passed. The path that successfully sends on the live site was not hit this time. This round is not a passed live-send acceptance for the four platforms.

## State at the time, and what was left

The Liepin and 51job risk pauses were stored persistently. They do not clear themselves the next day. The account owner has to deal with the original site and then run `job-agent resume-platform liepin` or `job-agent resume-platform 51job` explicitly. The command only lifts the pause. It does not start collection or delivery. The run did not bypass a captcha, switch accounts, or change the greeting or the resume.

Deployment used a separate stable runtime and extra extension tables on the shared SQLite v3 database. The new configuration is in `daily.yaml`. The main configuration changed only collection fields that already existed. The original greeting, the attachment name, the daily quota of 200 per platform, and the 30-second delivery interval all matched the backup taken before the task.

That round kept the monitor's 5-minute poll and 48-hour backfill settings. The monitor service that was already running was not changed.

## Additions to candidate planning

- Duplicate jobs are excluded first from the saved history of confirmed sends and from cooldowns. A queue `pending` state that can be stale is not enough on its own. While history for the same job is still valid, a missing HR is handled conservatively under the rule already in place. A candidate that is not the same job, and that still has no HR data, is left to the existing check before send. A different HR that is already known is not blocked by mistake.
- A pending or failed snapshot that already has a send-attempt mark, and an uncertain receipt, do not enter a new batch. Confirmed batches that already exist, the live recheck before send, original-site pauses, and receipt verification stay as they are.
- `planning_exclusions` records, per platform, why jobs were excluded at the first planning pass. It is kept apart from this round's actual browse, send, and skip counts. The order of job IDs that were passed in explicitly stays in the confirmed batch.
- The greeting, the resume, access quotas, and risk pauses are left unchanged. A paused platform is resumed only after the account owner has handled the original site and resumes it explicitly.

## 11-25 follow-up acceptance of candidate planning and receipts

The follow-up used the same authorized configuration that was already in place, processed only the old queue, did not rerun that day's collection, and took at most three candidates per platform, from 12:22 to 12:24. The first planning pass excluded 74 known cooldown matches, including records that had already been sent or skipped. Those exclusions are not new deliveries. The two paused platforms still did not enter delivery.

| Platform | Selected this round | Complete receipt, sent | Uncertain receipt | Still to continue | Read-only check on the original site |
| --- | ---: | ---: | ---: | ---: | --- |
| BOSS | 3 | 0 | 1 | 2 | The target's existing conversation appeared, but there was no stable message ID, so the greeting cannot be confirmed as sent |
| Zhilian | 3 | 1 | 1 | 1 | Both exact jobs showed 「成功投递」 ("successfully delivered"), and both times were after this attempt |
| Liepin, 51job | 0 | 0 | 0 | 0 | Persistent risk-control pause; the sites were not visited and nothing was submitted |

The original-site check that was verified does not depend on a later jump into chat. `page_timeout` on the Ego delivery adapter in use at the time happens after the external action, so that timeout cannot be used to assert that nothing was submitted. An application record also cannot be treated as a complete greeting receipt or a complete attachment receipt. The added `verify-receipt --job-id <local id of the uncertain record>` is a read-only audit. It checks the exact job, the time, and a positive record or message on the original site. It does not submit again, it does not modify SQLite, and it does not raise a record to `sent`. Operation and stage diagnostics were added to the browser and to the two adapters. They do not save the original text or credentials. The live dynamic branch of a BOSS first contact was still unverified and still needed acceptance on the original site.

## Checked against the full business state

The check followed the historical Ego delivery implementation and kept this project's confirmed batch, cooldown, quota, platform pause, separate space, and complete-receipt contract. It did not switch back to the old runtime.

| Stage | What the new implementation does |
| --- | --- |
| BOSS first contact | After one explicit contact action on the original site, observation is limited to the original page on a normal redirect, or to chat pages owned by the Agent appearance that is new this time. Host and path, job, company, title, and a stable conversation identity are checked. Historical tabs are never taken over. |
| BOSS first dialog or unknown path | A separate editable first-contact form is used. It must still be the exact job. The only editable box is filled with the full configured text, the text is read back, the visible submit control is checked and must be explicit, and the form is submitted once. After that confirmation, the flow waits only for a positive message receipt in the exact chat. It does not send a follow-up in the chat box. A preset greeting, or any other dialog that is not clear, still stops the flow. A private redirect is not called, and the contact button is not replayed. |
| BOSS send a message | The chat must be fully visible, and there must be no outbound message already there. If the first contact itself already has a fresh positive message receipt that matches exactly, a second message is not sent. The full text is filled in and read back, the conversation and any late outbound message are checked again, and only then is the existing single send performed. A complete receipt accepts only a new stable message in the conversation. |
| Zhilian apply | A job identity that can be checked is frozen before send. The application is submitted once. Waiting for the success modal is optional. 「继续沟通」 ("continue the conversation") is no longer a required click. |
| Zhilian verification | Following the original site's application-record check, positive application evidence is taken for the exact job, the company or title, and this attempt's time. The full greeting and a fresh delivered receipt in the existing matching conversation are then checked read-only. The two kinds of evidence stay separate. When the application is confirmed and the greeting is not, the record stays unverified so it will not be resent, and the summary counts the application confirmed on the original site on its own. |
| Liepin and 51job | Checked against the existing adapters' contract for first contact, attachment selection, and a positive receipt. The persistent risk pause stays. There is no live-send acceptance, and the resume and attachment configuration are not changed. |

Later live acceptance on 11-25 used only new candidates. Uncertain records were not sent again.

- Zhilian confirmed a new successful application from the original site's application records. The application receipt was not presented as delivery of the greeting or of the attachment.
- The visible input and the confirm button on the original site, in the BOSS first-edit dialog, were actually used. After submit, the original page did not redirect the way that had been assumed. A separate conversation on the original site confirmed a positive delivered receipt matching this attempt's time, the job, and the full greeting. That established a further root cause, 「已发送但未跳转」 ("sent, but the page did not redirect"). The adapter and `verify-receipt` now share the read-only message check on the original site. After a dialog submit has been attempted, there is no second send and no wait for a forced redirect.
- Final code `4a2607e` completed a live end-to-end acceptance on a new BOSS job that had no historical attempt. The normal program returned `sent`. The database was not edited by hand, and the job was not sent again. The full 384 unittest items, on an isolated data directory, passed, as did the offline sdist and wheel build and the diff check. The existing daily 08:00 run entry was updated to that version. The original configuration, the quotas already in place, and the platform pauses were kept. Installation did not send immediately.
- Coverage can be extended to a preset greeting, or to another unknown dialog, only when there is a clear state visible at that moment and evidence of the original configured text. An offline fixture, a chat that already exists, or a later page timeout cannot be treated as delivered. Uncertain historical records that already exist still cannot be resent automatically. The audit command does not modify SQLite. Original-site branches this run did not cover still have to be rechecked and accepted.

## Telegram samples

Screenshots of third-party chats and of private pages have been removed. The aggregate counts and the acceptance limits above remain.


## Daily receipt counts

Daily reports persist `today_receipts` and `round_receipts` from the append-only
ledger. The former covers the configured timezone's current date; the latter
restricts that same cohort to this invocation's batches. Both deduplicate jobs
and attribute later reconciliation to the original attempt date. Native attempts
establish the cohort; followups, imports, legacy snapshots and external manual
records do not. Reconciliation must link to an owned native attempt.

Formal applications, complete receipts and partial receipts are separate counts.
BOSS confirms greetings only. Zhilian can confirm an application while its full
greeting receipt remains uncertain. 51job's native complete receipt confirms the
specified attachment; an application-record audit alone does not. The existing
`today_success` field keeps its historical sent-only semantics. Older reports
without these explicit receipt snapshots display “未记录”, not an inferred zero.
These reporting fields never change quotas, retry eligibility or delivery state.
