# Security policy

Security fixes target the latest public main and latest published version only;
older versions require upgrade. Python requires 3.10+; CI covers Linux 3.10/3.14
and macOS 3.13. Native Windows is unsupported; WSL is unverified. See
[CI](docs/ci.md) for limits. Source uses `mcp/uv.lock`; installed packages resolve
the dependency ranges in `mcp/pyproject.toml`. Maintainers review dependency
advisories and land fixes through the same tests and REVIEW rules as other PRs.
MIT is a license, not a security guarantee or a promise of platform compatibility.

Use [GitHub private vulnerability reporting](https://github.com/bmdy6/job-agent-mcp/security/advisories/new).
It must be enabled by the maintainer before release (disabled at the 2026-12-01
check). If the private form is unavailable, open an issue saying only “Please
enable private vulnerability reporting”; wait for the private form before sharing
technical details. Do not post exploits or personal data publicly. Include affected
version, impact and a synthetic reproduction privately, without live credentials.
The maintainer aims to acknowledge within 7 days and provide a triage/update within
14 days; these are targets, not an emergency-response SLA. Coordinate disclosure
and the fix/advisory date privately; absence of a response is not evidence of safety.

For accidentally exposed secrets or personal data, the maintainer owns immediate
access restriction/removal, coordinating with GitHub Support for cached/history
copies, notifying the reporter privately and documenting a sanitized resolution.
Credential owners must revoke/rotate exposed credentials; deleting a comment or
rewriting history alone does not revoke them. Never quote sensitive text into a
new issue, PR, test fixture or diagnostic artifact.
