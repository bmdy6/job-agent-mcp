# Core releases
Maintainer `bmdy6` owns publishing. Follow [REVIEW](../REVIEW.md); release gates
reuse it. Core package upgrade/rollback and macOS production deployment are
separate operations. This procedure never installs launchd or authorizes site use.
No registry upload or release tag has been performed by this change.
## Prepare and rehearse
1. Merge reviewed changes; choose a new `major.minor.patch` version in
   `mcp/job_agent/__init__.py`, update the lockfile and add its dated
   [CHANGELOG](../mcp/CHANGELOG.md) section. Move relevant Unreleased notes there.
   Never reuse a published version or move an existing release tag.
2. At the reviewed commit, run the isolated checks from
   [CONTRIBUTING](../CONTRIBUTING.md). Record commit, CI result and platform
   evidence date/limits from [package README](../mcp/README.md#release-evidence-2026-12-01).
3. After maintainer approval, create an annotated `v<version>` tag at that commit.
   In a clean checkout of the tag, prepare outside the checkout:
   ```sh
   export JOB_AGENT_HOME=$(mktemp -d) JOB_AGENT_TESTING=1
   python3 scripts/release-check.py --tag v0.2.0 --output "$(mktemp -d)/release"
   ```
   The example version must match the actual tag. This builds wheel/sdist, checks
   both metadata versions and installs each in fresh environments outside source.
   It runs I05's marked offline commands (Fake collection, synthetic search,
   scoring preview, zero funnel, dashboard), plus I13's installed module/resource,
   license, CLI and real stdio MCP query checks. No real sending or model calls.
   `release.json` binds tag/version/commit to SHA256SUMS. Plain wheels still report
   `source=unknown`; this manifest supplies the provenance, not a guessed SHA.
4. A person/agent other than the patch author repeats the public instructions and
   records version/commit, OS/Python, artifact hashes, commands, outcomes and
   remaining blockers. Keep this sanitized rehearsal with the version's release
   assets; CI alone must not be labeled a non-author rehearsal. Until it exists,
   `release.json` deliberately marks the independent rehearsal pending.
## Registry gates (maintainer setup required)
Before the first upload, enable GitHub private vulnerability reporting and create
`testpypi` and `pypi` environments with required maintainer reviewers, no approval
bypass and release-tag-only restrictions. Protect `v*` tag creation/update/deletion.
Configure separate [Trusted Publishers](https://docs.pypi.org/trusted-publishers/adding-a-publisher/)
for project `job-agent-mcp`, owner `bmdy6`, repository `job-agent-mcp`, workflow
`release.yml`, and the matching environment on TestPyPI/PyPI. Pending publishers
can create a new project. These account settings are prerequisites, not configured
by a YAML file. Do not approve uploads without verifying them and the rehearsal.

Run `Core release` manually **on the reviewed tag**, with upload=false first.
Download `core-release`; check commit/hash manifest and CI before confirming any
upload. For the first TestPyPI/PyPI upload obtain explicit maintainer confirmation;
then dispatch on the same tag with upload=true. The `testpypi` environment requires
approval. Only publishing jobs receive OIDC permission; PRs/forks have no publishing
trigger. [PyPA's publisher](https://docs.pypi.org/trusted-publishers/using-a-publisher/)
checks distribution metadata. TestPyPI artifacts are downloaded without dependencies,
compared to both original hashes, and the wheel is reinstalled for stdio smoke.
Dependencies come from PyPI separately; no mixed-index dependency fallback.

Only after that job succeeds, review the **same run's** artifact manifest and
TestPyPI evidence at the `pypi` approval gate. PyPI receives the same immutable
artifact, without rebuilding. Save manifest, hashes, rehearsal and workflow URL
with release assets; Actions artifacts expire after 90 days. Interrupted/partial
uploads need maintainer reconciliation: do not enable skip-existing, rebuild or
blindly redispatch. A failed verification never grants PyPI approval.

## Upgrade and rollback

Retain the old wheel/hash and back up private data before upgrade. Reinstall the
chosen fixed wheel, disconnect/restart MCP, compare product version and process
identity and run local doctor/query. Roll back with the saved wheel and reconnect;
never assume older code can read a newer schema. If a migration occurred, use the
matching reviewed data restore procedure. For macOS background services follow
[deployment](en/deploy.md) separately. A PyPI upload deploys no production service.

## Development rehearsal — 2026-12-01
Independent agent: Darwin 27 arm64, Python 3.14.7, uv 0.10.8; 56 auxiliary tests passed.
Fresh public-source copy, synthetic local `v0.2.0` at `dba3034cc54de3f69ec53fb352bbcfb2b37836c3`.
Both artifacts passed installed offline/MCP tasks; output contained only wheel/sdist; no upload or live use.
Wheel SHA256: `7a648dec589078a762808f67594a977c38990f3eeb397e5ba49b4198a5391721`.
Sdist SHA256: `8bb16754e0e9374711600aafe6c2467360b8f388a599b6dad315e4128c634f62`.
This development snapshot precedes this evidence note; repeat on the actual reviewed release tag and retain its assets.
