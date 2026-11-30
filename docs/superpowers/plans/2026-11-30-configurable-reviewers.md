# Configurable reviewers implementation plan

Goal: implement #43 without production writes, merge or deploy.
Architecture: normalized named reviewer list, shared model invocation builder,
per-reviewer v3 receipts and durable controller state. Keep lane prompt selection.

1. Config (mcp/job_agent/config/ops.py): add invocation model/model_arg validation,
   named reviewers, review_login, read-time legacy conversion, fixer/deep_fixer.
   Tests: defaults, invalid list names/env/argv, old settings show and replacement.
2. Execution and receipts (ops/invocation.py, review.py, local.py): builder returns
   argv/env; hash full normalized entry + trusted prompt/contract; receipts carry
   reviewer name. Substitute commands exercise argv and env, each prompt mode.
3. Gates (ops/controller.py, github.py): iterate enabled reviewers, persist each
   status/hash, require completed or optional recorded skip; all important block.
   Test optional/required failure, independent same-lane review, config invalidation.
4. Document configuration in docs/ops.md, skills/job-agent-ops/SKILL.md,
   config.example.yaml; preserve all protected settings write behavior.
5. Run full isolated ci-checks with deployment rehearsal, perform structured correctness/security self-review of
   final diff, hygiene; commit requested author/trailer,
   push and create ready PR with Closes #43. Write private result with production
   suggestion and validation evidence. Keep worktree for PR iteration.
