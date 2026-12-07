# Tiering and grounded tailoring

Both `tiering.enabled` and `tailor.enabled` default to false. Configure all weights, truth sources, revision limits and output paths through YAML or `settings set`. See [the configuration example](../../config.example.yaml) and [the detailed workflow contract](../tailor.md).

```sh
job-agent tailor run --job-id 123
job-agent tailor list
job-agent tailor approve RUN_ID
job-agent tailor reject RUN_ID --feedback 'Do not apply'
```

The graph is `load_truth_sources → analyze_jd → tailor_artifacts → critic_grounding → human_review_gate`. Critic failure loops back for at most two rewrites by default. Generation selects and reorders verified source facts rather than accepting free-form candidate claims. Output includes Markdown, printable HTML and a greeting using the shared salutation policy. Model calls use the existing `llm.draft_reply` routing and budget. LangGraph transitively requires `langchain-core`; the `langchain` and `langchain-community` packages are not installed.

Daily removes S-tier jobs before ordinary delivery quotas are allocated, even when tailoring is disabled or fails. A-tier jobs retain the engine's safety, old/new cohorts and configured platform concurrency, sorted within each cohort by tier score. The full salary band must be inside the configured sweet spot to enter S. Scores include configured city, salary, company, weekend and HR activity bonuses. Monitor can trigger tailoring for recent inbound resume requests independently of notification settings.

Private SQLite checkpoints live separately under `$JOB_AGENT_HOME/tailor-state`; core schema v7 is unchanged. A persistent LangGraph interrupt always requires explicit human review, including when `require_human_approval` is false. Approval checks source, policy and artifact integrity, and only marks artifacts deliverable. It never uploads, enqueues a normal application or sends messages. Rejection is terminal for the same input; changed sources, job or policy produce a new run. Existing authorized resume-request notifications can include a redacted review summary. Source and output paths are redacted in settings queries, previews and audit records.
