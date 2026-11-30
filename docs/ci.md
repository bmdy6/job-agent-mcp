# CI, advisory review and bounded repair

`CI` runs offline unit tests, the synthetic demo, local documentation file-link checks, wheel/sdist builds and review-runner safety tests. The two combinations are Ubuntu / Python 3.10 (minimum supported) and macOS / Python 3.13. `uv sync --frozen` uses the committed lockfile. Builds use the project's declared isolated setuptools backend. The checks do not validate real browser sessions, launchd, paid scoring, delivery, remote URLs or Markdown anchors.

`Advisory model review` is separate and is not a merge approval or replacement for CI and human review. Configure the repository Actions secret `OPENAI_API_KEY` with an OpenAI API key. It calls the official Responses endpoint once with model `gpt-6.1-sol`, `service_tier: priority`, `store: false`, no tools, a maximum 120,000-byte UTF-8 diff and 6,000 output tokens. Priority requests can cost money. The actual tier may differ according to provider availability; this workflow requests priority without silently changing model or tier. API/model access must be verified by the owner; mocked tests do not establish access.

Automatic reviews accept open, non-draft PRs by owners, members and collaborators, plus same-repository PRs by the exact `linear[bot]` or `linear-code[bot]` Bot identities. Other bots and external forks are not automatically authorized. External authors are explicitly skipped; a maintainer can run the workflow from the default branch with `pr_number` to authorize a fork review. Manual dispatch on another ref is rejected by the job and runner. PR numbers must be canonical positive decimal strings (for example `2`, never `02`, `+2` or whitespace-padded input), matching the automatic event concurrency identity before any API request. The workflow and runner must first exist on the trusted base/default branch, so the initial installation PR cannot run its own newly added privileged reviewer.

The privileged workflow checks out only the trusted base commit (default branch for manual dispatch), fetches PR Git objects, and computes the full merge-base-to-head diff with external diff, text conversion and hooks disabled. It never checks out, imports, installs or executes PR code, workflows or artifacts. It does not use caches. Only the review job has PR comment write permission. Diff text is untrusted model input; model output is escaped before posting and cannot invoke tools or commands. The API key and GitHub token are never included in model input. Public diff content is sent to OpenAI; do not put credentials or private data into a public PR.

Missing keys, oversized/non-UTF-8/binary diffs, drafts, empty diffs and unauthorized external authors produce explicit **SKIPPED** summaries. Skipped is not reviewed or approved. Binary detection matches actual Git patch marker lines, not quoted marker strings inside source or tests. No diff is truncated and presented as complete. A review only has diff context. Model/API/publishing failures fail this advisory workflow visibly. A SHA guard before the API call and before publication rejects stale results; every posted result names its exact head SHA. The complete comment, including the compact UTF-8/base64 result and escaped rendered findings, must fit a 60,000-byte publication budget. Oversized results explicitly mark the review unavailable, keep the reservation and fail; they are not truncated or accepted by repair automation.

A per-head comment reservation is published before the single billable request. Serialized runs and that reservation prevent repeated charges on rerun, even if the request timed out or comment publication failed. A reservation without completed findings means **review unavailable**, not approval; check the workflow logs. To authorize another paid attempt for the same head, a maintainer must deliberately delete that reservation comment, then manually rerun. There are no automatic API retries. A new head can incur a new review charge.

API schema reference: [OpenAI Responses create parameters](https://github.com/openai/openai-python/blob/main/src/openai/types/responses/response_create_params.py) and [service tiers](https://github.com/openai/openai-python/blob/main/src/openai/types/responses/service_tier.py). The runner uses only the Python standard library.

## Controlled local deployment

There is no automatic CD. CI and the advisory review run before a maintainer decides whether to merge. A skipped or unavailable review must be assessed explicitly. The review rubric in [review-prompt.md](../.github/review-prompt.md) covers send/deduplication safety, configuration/migration compatibility, concurrency locks, delivery-to-notification consistency, privacy and overengineering. The public example configuration is copied into a fresh temporary home and parsed with `load_config`; the full test suite also exercises packaging and stdio behavior. The root command is `uv run --project mcp --frozen python -m unittest discover -s mcp/tests -t mcp -q`, because there is no root `tests/` directory.

After manual merge and explicit owner authorization for local deployment, use the [deployment procedure](en/deploy.md): fetch the selected repository, inspect `scripts/deploy.py --inventory`, and deploy with `--revision` set to the exact reviewed commit SHA. Verify the installed runtime revision, health and fresh monitoring evidence. Keep the before-deploy backup and rollback route; database rollback requires the matching backup. Changes to platform delivery or monitoring need at least one observation cycle on the real site, using existing activity or authorized operations; never send an application merely to manufacture acceptance evidence. Unit tests and a successful process start do not replace that observation.

Maintainers who keep a separate private development repository must perform their own reviewed public synchronization before this process; that repository and its synchronization tooling are not part of this public distribution. No private paths or repository links are required for public contributors. The offline checks are intended to stay small, but no fixed three-minute deadline is promised until GitHub-hosted Linux and macOS timings are measured.

The deterministic public hygiene check scans Git-tracked paths, including force-added ignored files, for production state (`.job-agent`, databases, owner config, result reports and personal resume artifacts), personal absolute paths and obvious API/private-key patterns. Generic documentation placeholders and synthetic fixture filenames are distinguished; fixtures do not exempt credential-shaped content or personal paths. Findings name the file and rule, never the matching secret. Binary content and unknown secret formats still require human review. Workflow ref checks prevent accidental dispatch from another branch; they do not constrain a collaborator who can maliciously modify trusted workflows.


## Bounded PR repair

No Linear Loop is needed. A PR created or linked through Linear enters the same GitHub Actions pipeline as any other PR. The existing advisory reviewer now returns validated JSON findings, bound to the exact PR head and base. Findings and CI logs are evidence to inspect, not commands to execute. Prior prose-only review comments cannot authorize a repair.

`Bounded PR repair` runs after CI completion or the reviewer's explicit dispatch. The CI event router reads PR identity from GitHub itself, not run artifacts. Each canonical PR number has one serialized repair controller. It waits for both a completed current-head CI run and a structured review; stale, pending, cancelled, skipped or unavailable evidence is never treated as clean. With successful CI and no priority 1/2 finding, it records verified status without calling the repair model. Priority 3 nits do not start a repair.

Repair eligibility uses the same maintainer/exact-Linear-Bot rule and always requires a same-repository branch targeting the default branch. For an eligible failure, the controller writes a bot-authored reservation **before** its single model call. The PR's cumulative reservations are the counter: new commits and duplicate events do not reset it. At most three repair attempts can be reserved. The same head cannot be charged twice; an incomplete reservation stops automatic work, including after a timeout, process crash, invalid model proposal or failed publication. A malformed, duplicate or discontinuous ledger fails closed. Third-round failure produces a stopped comment and requires the owner to reassess the root cause, approach and findings.

The repair model reuses `gpt-6.1-sol`, priority, the existing `OPENAI_API_KEY` and the Responses endpoint. It has no tools. Input contains bounded complete source files, complete diff, validated findings and up to two failed-job log tails; no credentials are supplied to the model. Output must be at most eight complete text replacements totaling at most 120,000 UTF-8 bytes. Existing replacements are limited to supplied package sources, Python tests/examples, Markdown documentation and public example YAML configuration; new `test_*_regression.py` files cannot overwrite unseen tests. Symlinks, executable/deleted/binary sources, oversized contexts, workflow/dependency/deployment changes and unsupported paths stop for owner handling. Source files may still be security-sensitive: a generated commit always needs human review before merge.

Only trusted default-branch Python executes in the controller. Git reads objects without checking out PR head or invoking hooks, external diff or text conversion. File replacements are published with GitHub's atomic `createCommitOnBranch` mutation and `expectedHeadOid`, after rechecking the head. Both a concurrent advance and an owner rewind reject the entire mutation instead of restoring obsolete commits. PR code only executes in ordinary read-only CI. Failed-job log downloads follow signed redirects without forwarding the GitHub Authorization header to storage.

A push made with `GITHUB_TOKEN` does not trigger ordinary PR/push workflows. After publishing, the controller explicitly dispatches CI on the PR branch and advisory review on the trusted default branch. Neither the push nor the dispatches mean the fix passed. If publication or dispatch fails, inspect the workflow and reservation; there is no automatic retry or silent counter reset. GitHub may also create an approval-blocked duplicate PR run. When another current-head CI run exists, the controller selects the newest run whose conclusion is not `action_required`; actual failures remain failures. If all runs require approval, verification stops. The controller never approves, merges, deploys, writes to Linear, accesses owner runtime data or sends job applications.

### Installation and recovery

These privileged scripts must first be reviewed and merged into the trusted default branch. The installation PR cannot safely run its own new controller. The previous base reviewer also falsely classifies quoted binary-marker fixtures as binary changes, so this upgrade PR can show a green advisory job that actually skipped review; inspect the step log, do not treat it as approval. The new anchored-marker regression fixes that behavior once installed. The existing Actions secret is sufficient; no Linear credentials or new service are required. Repository Actions permissions must permit contents/PR writes and workflow dispatch. Add `CI gate` as the required status check after the new workflow is installed; `merge_group` support does not itself enable a merge queue.

Use the Actions page to dispatch `Bounded PR repair` from the default branch with a canonical `pr_number` to inspect a PR. This never resets attempts. Do not delete the bot ledger to hide failed attempts. For a stuck reservation, first inspect the model request outcome, branch and commit state, and dispatched checks; resume verification manually. After three attempts, review the design instead of repeatedly rerunning the workflow. A new repair cycle requires an explicit owner decision and an auditable recovery change, not another PR event.

Reviewers should follow [REVIEW.md](../REVIEW.md) and the PR evidence template. The deterministic gate covers correctness lint, both platform test/build jobs, separately installed wheel/sdist resources, CLI and stdio query. No failure-log or
data-directory artifacts are uploaded. Model review and automatic repair remain separate from owner approval and production acceptance.


## Public CI evidence

The shared `scripts/ci-checks.py` gates fatal lint, full business/CI-tool tests,
public hygiene, local Markdown targets/heading anchors, the offline demo and the
marked commands in [the offline guide](en/offline.md). Those commands run verbatim
in a temporary data directory and must produce a dashboard and one synthetic job.
The existing full suite gates budget claims, approval expiry/one-use, and process
death at the send boundary; unknown deliveries remain blocked after restart.

Both wheel and sdist are built from the selected source checkout, then independently
installed from those exact local artifacts outside the checkout. Python import
path overrides are removed; isolated-mode stdio must expose all 40 tools, query a
synthetic job and leave business tables unchanged; the sole allowed change is a
validated, redacted audit event. Runtime resources and CLI
help are checked for each artifact. Core installation never invokes launchd.
No registry upload, floating main installation, site login or paid API is involved.

Public `public-v6.sql` and frozen old settings in `test_public_recovery.py` do not
require private commits. They test explicit v6 upgrade, state-file import, uncertain
history protection, future-schema rejection, failure recovery, and rollback refusal
until database restore is explicit. The backup of newer writes remains readable.
FakeLaunchd replaces all service operations; these are transaction/database tests,
not evidence of macOS service installation. Private-history comparisons and the two
opt-in archive rehearsals remain a separate layer and may still skip on public clones.

| Required runner | Evidence and cost rationale |
| --- | --- |
| Ubuntu / Python 3.10 | Declared minimum Python; local Linux behavior |
| macOS / Python 3.13 | Existing macOS/POSIX regression coverage |
| Ubuntu / Python 3.14 | Locally validated runtime family; one added full job |

This is three pairs, not an OS/version Cartesian product. The declared Python
range is 3.10+; unlisted newer versions have no CI evidence until added and run.
WSL has no real-environment evidence here. Ubuntu and Markdown checks cannot mark
WSL verified. Native Windows is unsupported because of POSIX locks. Real recruiting
sites, paid models and background service acceptance require separate authorization.

Existing leaf Protocol modules have a lightweight import-direction check. Contracts
introduced by I08-I12 must add their own behavior tests and extend that check when
merged; this ticket does not invent their future interfaces. `CI gate` still fails
on failure, cancellation or skip of any required job. Model review remains advisory
and does not replace owner approval. No CI artifacts contain databases/configuration;
console output comes only from temporary synthetic inputs, never owner data.
