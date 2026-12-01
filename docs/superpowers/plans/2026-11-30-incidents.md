# Incident ledger implementation plan

> **For agentic workers:** Execute inline with executing-plans. Steps use checkbox syntax.

**Goal:** Track every diagnostic fingerprint once, route ordinary and deep Codex repairs, and reserve user notifications for user actions.

**Architecture:** Extend the existing schema-v7 ops state with incident metadata and history. Persist sanitized events in the existing journal and export daily JSONL; retain the existing serialized controller, subprocess supervisor, review contracts and transactional deployment.

**Tech Stack:** Python, Pydantic, SQLite, unittest, existing gh adapter.

## Global constraints

- Base: latest public origin/main; isolated worktree.
- Temporary JOB_AGENT_HOME, JOB_AGENT_TESTING=1 for all tests; deployment rehearsal included.
- No production mutation, merge or deployment for this implementation task.
- Owners: auto-ops, codex-deep, user. Stable GitHub titles and labels; Linear mirrors GitHub through its native integration.
- Deep fixer: highest reasoning, at most one start per day and one running process; two failures suspend only the affected scope.

### Task 1: Durable ledger and diagnostic intake

Files: ops/incidents.py, ops/check.py, ops/controller.py, tests/test_incidents.py.

- [x] Write failing tests for classification, source-watermark deduplication, history, recurrence, redaction and rotation.
- [x] Implement safe incident projection and journal export using existing ops state.
- [x] Ingest all diagnostic classes independently of actionable frequency thresholds; suppress superseded interrupted markers.

### Task 2: Codex escalation and recovery

Files: config/ops.py, ops/controller.py, ops/github.py, ops/task.md, tests/test_incidents.py.

- [x] Replay four self-ops failures with one fingerprint and Issue; test restart and unknown-worker capacity.
- [x] Route self-ops faults and exhausted ordinary repairs to deep ownership; create history-rich task books and enforce separate budget.
- [x] Require full CI, deployment rehearsal, general/security/cross review and regression tests for protected changes.
- [x] Test breaker recovery and scoped suspension after two deep failures.

### Task 3: Operator surfaces and delivery

Files: ops/cli.py, service/dashboard.py, dashboard_html.py, docs/ops.md, skills/job-agent-ops/SKILL.md.

- [x] Add owner/open CLI filters, grouped dashboard ledger and evening pending counts.
- [x] Replace obsolete manual escalation instructions and document native Linear mirroring.
- [x] Run complete tests with deployment rehearsal, shared CI, public hygiene and delivery review.
- [ ] Commit with requested attribution, push non-draft PR with Closes #40, write private result receipt.
