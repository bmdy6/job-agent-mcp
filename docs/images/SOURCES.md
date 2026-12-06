# Image sources

`architecture.zh-CN.svg` is an original architecture illustration based on [the architecture guide](../architecture.md) and MCP / CLI / service / engine / browser / store source. It contains no user data. The guide documents the shared persistence and notification boundaries.

`docs/readme/dashboard-light.png` and `docs/readme/dashboard-dark.png` are screenshots of the genuine HTML output produced by `job-agent dashboard --redact` (`job_agent.service.dashboard.generate(..., redact=True)`) against an isolated temporary `JOB_AGENT_HOME` populated with synthetic multi-platform demo rows (no personal data, no live browser actions, no model calls, no external notifications). Both variants were rendered at `1280×585` (2× DPR, resized to `1280px` width) in headless Chromium using the built-in light and `@media (prefers-color-scheme: dark)` CSS variables in `mcp/job_agent/dashboard_html.py`.

Legacy `hero-light*.png` / `hero-dark*.png` assets in `docs/readme/` come from `docs/readme/art.json` and the unmodified offline capture `docs/readme/captures/offline-shortlist.json` (`uv run --quiet --project mcp python examples/offline-demo.py`).
