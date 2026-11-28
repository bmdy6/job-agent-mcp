# Backend migration

The owned backend is the only supported backend. Set `engine.backend: own`; an explicit legacy backend is rejected. Obsolete top-level configuration is ignored with a warning and is never used to connect to an old service. Other unknown configuration fields remain errors.

Existing imported jobs, legacy statuses/scores and application history are retained. No re-import is needed. Removed HTTP/import commands and external evaluation tools are replaced by the owned MCP tools: `preview_scoring`, authorized `start_scoring`, `scoring_runs`, and immutable preview/confirmation batches for delivery.

A missing database can be initialized at the current schema by `Store()`. Read-only tools do not create a database. Existing production databases require the deployment migration context; back up and stop other writers before upgrading on macOS. See [deployment and rollback](deploy.md). Test processes must always use an isolated `JOB_AGENT_HOME`.
