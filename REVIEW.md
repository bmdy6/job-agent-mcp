# Review and CI

This project adapts the deterministic checks, bounded review loops and
evidence-first review described in [Anthropic's review article](https://claude.dev/blog/solving-code-review-at-anthropic/).

## Automated checks

`.github/workflows/ci.yml` runs on every PR, main push, merge-group request and
manual dispatch. There are no path filters that can leave a required check pending.
It runs fatal Python lint, the complete offline unittest suite on Linux/Python
3.10 and 3.14 and macOS/Python 3.13, and builds sdist/wheel. Each artifact is installed
in a separate fresh environment and checked from outside the checkout for every module,
runtime prompt, browser JS resource, CLI entry point and real stdio synthetic query.
CI does not upload data directories, failure logs or distributions. New PR pushes cancel obsolete runs; main and
merge-group checks run to completion. Workflow tokens have read-only contents
permission and checkout credentials are not persisted.

The fixed `CI gate` job fails if any required job fails, is cancelled or is skipped.
Configure it as a required status check in the repository ruleset. The workflow
supports merge queues; adding the event does not itself enable a merge queue.

Local equivalent, from the repository root:

```bash
uv sync --project mcp --frozen
uvx --from ruff==0.14.6 ruff check --select E9,F63,F7,F82 mcp/job_agent mcp/server.py scripts
JOB_AGENT_HOME=$(mktemp -d) JOB_AGENT_TESTING=1 uv run --project mcp --frozen python -m unittest discover -s mcp/tests -t mcp -v
uv build mcp
```

Use a clean checkout when verifying packaging/public-export hygiene: stale ignored
build outputs can contain removed source files. Tests need Node for fake DOM
projections and zsh for private export checks. The two historical deployment
rehearsals are opt-in; they are not part of ordinary CI. Enable them locally as
documented in [deployment](docs/en/deploy.md), with their private Git baselines
available. A public/shallow snapshot may also skip private-baseline checks. Independent public
synthetic v6 fixtures always test migration, uncertain delivery protection and guarded
rollback through the real deployment transaction with FakeLaunchd. See
[public CI evidence](docs/ci.md#public-ci-evidence) for support and remaining gaps.

## Review focus

Report actionable regressions introduced by the diff. Include the affected path,
trigger, consequence and a reproducible test or concrete call-path evidence.
Separate important bugs from optional nits and pre-existing problems. Report all
instances of the same issue together; do not repeat resolved findings. Later
rounds focus on the new diff while checking earlier fixes. After three rounds,
stop automatic edit/review loops and have the owner reassess remaining findings.

For independent review, use a reviewer without the author's conversation history.
Provide the diff, requirements, call paths and evidence. A second pass should
explicitly examine security and private-data boundaries. The separate advisory
review uses the trusted base rubric; it does not replace this human review.
The bounded repair controller can propose up to three repair commits; see
[the pipeline's safety and recovery rules](docs/ci.md#bounded-pr-repair).

High risk: delivery/send boundaries, uncertain receipts and deduplication,
schema migrations/deletion, credential or privacy handling, deployment, CI and
dependency changes. These need owner review of the latest commit and an explicit
rollback plan. Routine logic changes need correctness review. Documentation-only
changes may use lighter review. Agent approval never substitutes for owner approval.
This personal project does not assume two available human reviewers or permit
automatic low-risk merges.

When configuring GitHub rules, require `CI gate`, resolve review conversations,
and dismiss stale approvals after new commits. Human approval and merge-queue
enforcement require repository settings; these Markdown rules alone cannot enforce
them. Repository settings are not changed by this patch.

## Safety and acceptance boundaries

- Preserve uncertain send attempts as uncertain. Never retry a real application
  just to obtain evidence, or classify a click/browser timeout as delivery success.
- Check write-before-send, persistent deduplication, platform locks, cooldowns,
  shared pauses, login/risk stops and restart behavior in affected call paths.
- Keep tests in temporary `JOB_AGENT_HOME` directories with fake browser, model and
  notification providers. Do not place production secrets, CVs, cookies or private
  data in CI inputs, logs or artifacts. No live-site sending/deploying in CI.
- Review credential retrieval, subprocess arguments, prompt injection from job/chat
  text, redaction, data deletion and read-only guarantees separately from logic.
- Preserve deployment backups and schema compatibility. Use the existing
  [deploy/rollback procedure](docs/en/deploy.md); a code revert may require restoring
  the matching database backup. This patch adds no release or deployment automation.
- Turn confirmed incidents into offline regression cases at the failed boundary.
  Passing those tests is distinct from evaluating a model reviewer's recall; a
  model evaluation dataset needs labeled incidents and a defined scoring method.
