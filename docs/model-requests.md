# Shared model requests (I10 increment 1)

`service.model_requests.ModelRequest(config, purpose, run_id)` snapshots effective
provider settings and prices. `reserve()` persists a budget claim in the existing
usage ledger; `complete(payload)` consumes its dispatch right before any network
operation. The same interface accepts a synthetic transport in offline tests.

A claim transitions from `in_progress` to `dispatched` using one conditional SQLite
update bound to its call ID, purpose, run and model. Both states block concurrent
requests under a money budget. A second dispatch is rejected even after rebuilding
an object with the same identity. Interrupted or unknown requests retain their call
count and unknown cost. There is no shared automatic retry.

The caller still owns the domain claim, prompt, response validation and retry
permission. Scoring retains its immutable item claim, rate-limit header handling,
old score records and public output. Reply classification retains its processing
claim, per-poll limit, deterministic rules and restart fallback. Their existing
production and Fake transports now pass through this interface. Errors retain
HTTP status or safe failure kind, never provider bodies or exception text.

This is an independently reviewable increment of [the shared-model issue](https://github.com/bmdy6/job-agent-mcp/issues/58), not completion of all
four production migrations. All four purpose policies have shared-interface
success, reservation-denial and interruption tests. Production scoring and reply
classification are migrated here; greetings and draft replies still use the old
compatibility transport and their existing budget/claim logic. Their follow-up
must migrate the generation cache's second claim and bounded content-repair retry,
and the draft event cache, together with their legacy Fake injection fixtures.
Each permitted greeting retry must reserve a new counted request; unknown requests
must not authorize a retry.

`scoring.resolve_key`, `scoring.request_completion` and `scoring.ProviderRejected`
remain compatible for existing callers. No MCP schema, configuration format,
physical database or database schema version changes. No data migration or new
production command is required. Revert this increment to roll back code; unknown
ledger entries remain counted and must not be cleared to force a retry.
