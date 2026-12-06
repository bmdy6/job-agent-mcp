# job-agent

防封控 macOS 求职 MCP 与脱敏看板：0 LLM 投递与 40 工具。

[English](README.md) · [快速上手](docs/quickstart.md) · [86 行配置](config.example.yaml) · [工具参考](docs/usage.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/readme/dashboard-dark.zh-CN.png">
  <img src="docs/readme/dashboard-light.zh-CN.png" alt="job-agent dashboard --redact 生成的合成数据脱敏离线看板" width="520">
</picture>

由真实 `job-agent dashboard --redact` 基于合成数据渲染的离线看板，无真实投递或模型调用。[图片来源](docs/images/SOURCES.md)。

## 快速开始

面向 **macOS + [Ego Lite](https://lite.ego.app/) + Codex / Claude Code**，需要 Python 3.10+、Git 和 uv；以下命令仅做本地初始化与自检。

```sh
git clone https://github.com/bmdy6/job-agent-mcp.git
cd job-agent-mcp
uv sync --project mcp --frozen
export JOB_AGENT_HOME="$(mktemp -d)"
uv run --project mcp --frozen job-agent init && uv run --project mcp --frozen job-agent doctor --pretty
```

将 `$JOB_AGENT_HOME/mcp-clients.json` 注册到 Codex 或 Claude Code，并登录 [Ego Lite](https://lite.ego.app/) 即可按同一套方式运行；详见[快速上手](docs/quickstart.md)。请勿将私有目录提交到 Git。

无浏览器离线体验：`uv run --project mcp --frozen python examples/offline-demo.py`。演示仅使用合成数据，不启动浏览器、不调用付费 API、不发通知。

## 核心特点：防封控与低维护

- **核心采集与投递 0 LLM。** 抓取、规则筛选、拟人投递与回执校验均由确定性 Python 引擎执行，不让大模型在页面上盲点；LLM 仅按需用于深度评分与回复草稿。
- **拟人节拍、Fail-Closed 回执与批内熔断。** 按平台独立控速与长休（51job 独立低频限速）；结果不明标 `unverified` 绝不自动重投；单平台连败自动熔断且不阻塞其他平台。
- **低维护无人值守运维。** 三层配置将城市码内置，[config.example.yaml](config.example.yaml) 仅 86 行；支持 `weekend_daily_limit: 0`、30 分钟登录探活与合并防刷屏的 Telegram 意图卡片。

## 为什么用 MCP？内置 40 个工具一览

后台定时采集、拟人投递和回复监听完全不依赖大模型；**MCP Server 是暴露给 Claude Code / Codex 的本地控制面**。你在对话里用自然语言查岗位、看漏斗、调配置、审批次，AI 负责分析决策，但所有读写与发送都必须走确定性引擎和你的显式确认，绝不越权碰网页。

| 工具分组 | 代表工具（共 40 个，完整清单见[工具参考](docs/usage.md)） | 作用 |
| --- | --- | --- |
| 岗位与 JD 查询 | `search_jobs`、`get_job`、`jd_requirements`、`greeting_targets` | 检索本地岗位库、完整 JD 与高频要求 |
| 审核与拟人投递 | `preview_greetings`、`send_greetings`、`delivery_status`、`stop_delivery`、`resume_delivery_status` | 预览批次与回执；发送必须经本人明确确认 |
| 采集、评分与监听 | `check_collection`、`start_collection`、`preview_scoring`、`start_scoring`、`start_reply_monitor`、`reply_monitor_status` | 按平台启停采集或只读监听；按需预览并运行 LLM 评分 |
| 漏斗、面试与看板 | `briefing`、`funnel_stats`、`greeting_stats`、`interview_schedule`、`dashboard` | 查看全量漏斗、回复率、面试邀约并生成离线看板 |
| 运行模式与配置 | `command`（`status/today/pause/resume/only_reply`）、`setup_check`、`get_settings`、`update_settings` | 对话里一键暂停/恢复/只听回复，或预览并修改配置 |
| 个人资料与上下文 | `profile`、`resume_import`、`experience_*`、`company_get` / `company_save`、`log_event` | 本地管理简历文本、经历库、公司调研与投递事件 |

## 平台能力矩阵

| Platform | Collect | Apply | Reply Monitor | Status |
| --- | --- | --- | --- | --- |
| BOSS (`boss`) | Yes | Communication receipt | Yes | verified |
| Zhilian (`zhilian`) | Yes | Application; message/attachment tracked separately | Yes | verified |
| 51job (`51job`) | Yes | Application + specified attachment; no greeting | Yes | verified |
| Nowcoder (`nowcoder`) | Yes | Default online resume; formal receipt, no greeting | Yes | verified |
| Liepin (`liepin`) | Yes | Blocked: formal resume flow unverified | Yes | blocked |

> Status 指投递成熟度，并非平台官方认可。脉脉（`maimai`）支持实验性公开目录采集与可选只读 Web 聊天监听（默认关闭；投递由 App 承接）。

## 架构一览

```mermaid
flowchart LR
    A[Codex / Claude Code] --> B[本地 MCP 服务 · 40 工具]
    B --> C[SQLite 岗位库与回执账本]
    B --> D[批次预览 + 本人确认]
    D --> E[确定性 Python 引擎 + Ego Lite 拟人节拍]
    E --> F[原站回执 Fail-Closed 校验]
    F --> C
    C --> G[Telegram 意图卡片 / 脱敏离线看板]
```

导出公开脱敏快照：`job-agent dashboard --redact --out demo.html`（自动隐藏公司、岗位、消息与链接）。完整分层见[架构说明](docs/architecture.md)。

## 常用文档

| 需要做什么 | 入口 |
| --- | --- |
| 安装、Ego Lite 与 MCP 注册 | [快速上手](docs/quickstart.md)、[最小配置](examples/mac-starter.yaml) |
| 配置、40 个工具与技能 | [86 行配置](config.example.yaml)、[工具参考](docs/usage.md)、[技能说明](skills/README.md) |
| 架构、每日巡航与监听 | [架构说明](docs/architecture.md)、[每日任务](docs/daily/README.md)、[回复监听](docs/monitor-live/README.md) |
| 部署回滚与隐私恢复 | [部署文档](docs/deploy.md)、[配置管理](docs/settings.md)、[隐私诊断与三账本恢复](docs/privacy.md) |

## 常见问题

**为什么只面向 macOS + Ego Lite？** 本项目优先把单套真实环境做到不封号、低维护，不做为了兼容而牺牲稳定性的抽象层。真实网页操作与 `launchd` 仅支持 macOS + Ego Lite；Linux 仅用于本地 MCP 查询与[离线演示](docs/offline.md) CI，不支持原生 Windows（依赖 POSIX 锁）。

**不调大模型也能自动采集和投递吗？** 可以。核心采集、过滤、拟人投递、原站回执校验和基础分类均 0 LLM；模型 API 仅在按需深度评分或生成建议回复时调用。

**支持推送到哪些渠道？** 内置 Telegram（意图分级、薪资/双休提取、同 HR 连发合并）与 Webhook（含企业微信）；个人微信需外部网关。

## 贡献、安全与许可证

详见 [CONTRIBUTING.md](CONTRIBUTING.md)、[SECURITY.md](SECURITY.md) 与 [MIT License](LICENSE)。提交前请使用隔离目录运行[离线测试](docs/usage.md#测试)，切勿提交简历、密钥、私聊或数据库。
