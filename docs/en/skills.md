[简体中文](../../skills/README.md)

# Skills

| Skill | What it does |
| --- | --- |
| [jd-digest](../../skills/jd-digest/SKILL.md) | Roll several JDs up into the requirements they share, and attach the original sentence to each item |
| [resume-expand](../../skills/resume-expand/SKILL.md) | Expand the main resume from the JD summary, using only experience that is already on record |
| [platform-sync](../../skills/platform-sync/SKILL.md) | Write the main resume into the four platforms and read it back |
| [greetings](../../skills/greetings/SKILL.md) | For the top N companies, add only one sentence grounded in the JD. Send only after the user confirms the preview |
| [learning-plan](../../skills/learning-plan/SKILL.md) | Extract skills from the JD, compare them with the resume and the knowledge base, and produce a learning plan that can be checked |
| [company-brief](../../skills/company-brief/SKILL.md) | Manually trigger a one-page company brief. It uses research-mcp and web search, cites each item, and caches the result |

Install by copying or linking the skill directory into the agent's skills directory, for example `~/.claude/skills/` or `~/.codex/skills/`.

Skills that touch the resume are maintained only here. The old `skill-resume-platform-sync` and the local `job-jd-learning` have been merged in. The latter is learning-plan. They are no longer updated.

## View and change job-agent configuration

When the change touches a platform switch, frequency, a daily or weekday cap, filters, keywords or cities, greeting text, an attachment name, or the daily switch, call `get_settings(section)` first and read the current values and today's quota. Then use `update_settings(changes)` to show the values before and after. Pass `confirm:true` only after the user has explicitly agreed. Do not rewrite the whole YAML file by hand. The tools use a Pydantic field allowlist. Credentials and local paths can only be inspected for whether they are configured. They cannot be read out or changed. A connection URL cannot contain credentials or a query string. While daily holds the lock, wait until the run has finished, then preview and confirm. Do not delete the lock file or stop the task to get around the lock.

For example, read `get_settings("engine")` first, then preview `update_settings({"engine.day_limits.sat":2,"engine.day_limits.sun":2})`. The CLI equivalent is `job-agent config show/set`. The full return shape, the time zones, and the compatibility rules are in [Daily tasks](daily-pacing.md#shared-mcp-settings-tool-and-cli). A configuration change does not stand in for delivery confirmation. After a greeting changes, preview the batch again, and keep the authorization flow the greetings skill already has.
