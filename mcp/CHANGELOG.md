# Changelog

## 0.2.0 — 2026-11-30

- Use one product version for distribution metadata, CLI and MCP initialize.
- Add `job-agent --version` with separate SDK, verified source and process identity.
- Add the checkout-independent `job-agent-mcp` stdio entry; keep existing CLI,
  module entry and 40 MCP tool schemas.
- Include the MIT license in wheel and source distributions and add project URLs.

This is a source/build version, not a claim of a PyPI upload or production release.

## 0.1.0

Initial core packaging; historical builds shared this version and MCP reported
its SDK version. Use a full commit ID to distinguish those source snapshots.

## Unreleased

- Add public contribution/security reporting guidance and privacy-safe issue templates.
- Add an explicit tag/version/hash verification and manually gated registry workflow.
- Release readiness still requires private reporting, protected environments,
  Trusted Publishers and a retained independent offline rehearsal; no upload yet.
