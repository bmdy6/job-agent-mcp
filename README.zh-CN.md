# job-agent

防封控 macOS 求职自动化引擎与 MCP 控制面：0 LLM 确定性投递、积木式一页简历定制、40 个本地工具与脱敏看板。

[English](README.md) · [快速上手](docs/quickstart.md) · [完整配置示例](config.example.yaml) · [积木简历模板](truth-blocks.example.yaml) · [工具参考](docs/usage.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/readme/dashboard-dark.zh-CN.png">
  <img src="docs/readme/dashboard-light.zh-CN.png" alt="job-agent dashboard --redact 生成的合成数据脱敏离线看板" width="520">
</picture>

由真实 `job-agent dashboard --redact` 基于合成数据渲染的离线看板，无真实投递或模型调用。[图片来源](docs/images/SOURCES.md)。

## 5 分钟快速开始

面向 **macOS + [Ego Lite](https://lite.ego.app/) + Codex / Claude Code**，需要 Python 3.10+、Git 和 uv；以下命令仅做本地初始化与自检。

```sh
git clone https://github.com/bmdy6/job-agent-mcp.git
cd job-agent-mcp
uv sync --project mcp --frozen
export JOB_AGENT_HOME="$(mktemp -d)"
uv run --project mcp --frozen job-agent init && uv run --project mcp --frozen job-agent doctor --pretty
```

无浏览器离线体验：`uv run --project mcp --frozen python examples/offline-demo.py`。演示仅使用合成数据，不启动浏览器、不调用付费 API、不发通知。

**变成你自己每天可用的求职系统，只需 4 步：**
1. **准备持久化私有目录**（如 `export JOB_AGENT_HOME="$HOME/.job-agent"`），执行 `job-agent init`，参照 [examples/mac-starter.yaml](examples/mac-starter.yaml) 或 [config.example.yaml](config.example.yaml) 填入你的目标城市、岗位关键词与每日限额（切勿将私有目录提交到 Git）。
2. **放好简历与积木母库**：放入 Markdown 主简历；如需一页通用/定向简历自动组装，复制 [truth-blocks.example.yaml](truth-blocks.example.yaml) 到 `$JOB_AGENT_HOME/truth-blocks.yaml` 填入真实经历，即可运行 `job-agent tailor build --preset general --out-dir "$JOB_AGENT_HOME/out"` 生成严格 1 页 PDF 与高清预览图。
3. **注册 MCP 到 Codex / Claude Code**：将 `$JOB_AGENT_HOME/mcp-clients.json` 中的对应片段写入客户端配置，详见[快速上手](docs/quickstart.md)。
4. **逐平台登录验证再开启**：在 [Ego Lite](https://lite.ego.app/) 登录目标招聘平台，用 `job-agent doctor --live-probe --platform boss` 确认登录态后，再按需打开采集、投递或只读回复监听。

## 核心特点：防封控、积木式定制与低维护

- **核心采集、筛选与投递 0 LLM。** 抓取、双端规则门禁（城市白名单、标题/薪资/黑名单）、拟人投递与原站回执校验全部由确定性 Python 引擎执行，不让大模型在网页上盲点；LLM 仅按需用于深度评分、高优定制与回复草稿。
- **拟人节拍、Fail-Closed 回执与风控熔断。** 按平台独立黄金时段窗口、控速与长休（51job 独立低频）；动作前先落 `unverified` 账本，结果不明绝不自动重投；风控或异常跳转自动半开指数退避（`2h → 4h → 8h → 24h`）且不阻塞其他平台。
- **积木式一页简历与防幻觉审批。** 通过 [truth-blocks.example.yaml](truth-blocks.example.yaml) 维护唯一真实经历与技能积木母库：通用版自动隔离垂直技能（如语音工程），遇匹配 JD 自动换入重排、按配置规则切换区域到岗文案；导出时由 `pypdf` 强制单页校验、同步产出 `target-preview.png` 预览图并做 SHA-256 防篡改核验。
- **低维护无人值守运维。** 三层配置内置城市码（[config.example.yaml](config.example.yaml)），支持 `weekend_daily_limit: 0`、每日 21:00 Telegram 晚报、合并防刷屏的 HR 意图卡片（带聊天直达链接）与不可变快照原子部署/回滚。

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
    T[truth-blocks.yaml] --> M[积木式一页 PDF + PNG 预览]
    M --> D
    C --> G[Telegram 意图卡片 / 21:00 晚报 / 脱敏离线看板]
```

导出公开脱敏快照：`job-agent dashboard --redact --out demo.html`（自动隐藏公司、岗位、消息与链接）。完整分层见[架构说明](docs/architecture.md)。

## 常用文档

| 需要做什么 | 入口 |
| --- | --- |
| 安装、Ego Lite 与 MCP 注册 | [快速上手](docs/quickstart.md)、[最小配置](examples/mac-starter.yaml) |
| 配置、积木母库、40 工具与技能 | [完整配置示例](config.example.yaml)、[积木简历模板](truth-blocks.example.yaml)、[工具参考](docs/usage.md)、[技能说明](skills/README.md) |
| 架构、分层定制、每日巡航与监听 | [架构说明](docs/architecture.md)、[分层与简历定制](docs/tailor.md)、[每日任务](docs/daily/README.md)、[回复监听](docs/monitor-live/README.md) |
| 部署回滚与隐私恢复 | [部署文档](docs/deploy.md)、[配置管理](docs/settings.md)、[隐私诊断与三账本恢复](docs/privacy.md) |

## 常见问题

**为什么只面向 macOS + Ego Lite？** 本项目优先把单套真实环境做到不封号、低维护，不做为了兼容而牺牲稳定性的抽象层。真实网页操作与 `launchd` 仅支持 macOS + Ego Lite；Linux 仅用于本地 MCP 查询与[离线演示](docs/offline.md) CI，不支持原生 Windows（依赖 POSIX 锁）。

**不调大模型也能自动采集和投递吗？** 可以。核心采集、过滤、拟人投递、原站回执校验和基础分类均 0 LLM；模型 API 仅在按需深度评分、高优定制或生成建议回复时调用。

**支持推送到哪些渠道？** 内置 Telegram（意图分级、薪资/双休提取、同 HR 连发合并、直达聊天链接与 21:00 每日晚报）与 Webhook（含企业微信）；个人微信需外部网关。

## 贡献、安全与许可证

详见 [CONTRIBUTING.md](CONTRIBUTING.md)、[SECURITY.md](SECURITY.md) 与 [MIT License](LICENSE)。提交前请使用隔离目录运行[离线与属性测试](docs/usage.md#测试)，切勿提交简历、密钥、私聊或数据库。
