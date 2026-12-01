# Contributing

Use the public repository alone; no private history, accounts or credentials are
needed. Install Git, Python 3.10+, uv, Node and zsh (the latter two run offline
browser/export tests). Start with the [quickstart](docs/en/quickstart.md).

```sh
git clone https://github.com/bmdy6/job-agent-mcp.git
cd job-agent-mcp
export JOB_AGENT_HOME=$(mktemp -d) JOB_AGENT_TESTING=1
export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"
uv sync --project mcp --frozen
# Focused example; replace with the affected test module.
uv run --project mcp --frozen python -m unittest discover -s mcp/tests -p test_public_recovery.py
JOB_AGENT_DEPLOY_REHEARSE=1 python3 scripts/ci-checks.py
python3 .github/scripts/check_public_hygiene.py
```

Public clones may skip private-history rehearsals; public synthetic recovery
fixtures always run. See [CI evidence](docs/ci.md#public-ci-evidence).
Use [synthetic platform fixtures](mcp/tests/fixtures/platforms), FakeBrowser,
FakeAdapter and temporary SQLite for a minimal regression. Never use a real send,
login, notification or paid request as a test. Preserve uncertain receipts.

Report bugs with the issue templates: product version/full commit, OS/Python,
synthetic reproduction, expected/actual result and stable reason codes. A safe
diagnostic bundle is a manually reviewed summary of those fields plus counts;
do not attach raw logs, CVs, databases, account IDs, cookies or config files.
The automated support-package feature is tracked in
[the public follow-up](https://github.com/bmdy6/job-agent-mcp/issues/62); it is not on main. Report vulnerabilities via [SECURITY](SECURITY.md).

Send a small PR with its regression and test results; follow [REVIEW](REVIEW.md)
and the existing PR template. Maintainer `bmdy6` owns review, public merges,
release tags and registry publishing. Public PRs are accepted here. If a private
source mirror is used, the maintainer must backport the public commit, record its
mapping in the PR, and compare the next export against public main before sync.
Never overwrite an accepted public contribution with an older private snapshot;
resolve divergence through a reviewed PR. Contributors need no private access.
[Release procedure](docs/releasing.md) is separate from production deployment.
