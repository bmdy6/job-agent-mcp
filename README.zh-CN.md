# job-agent

防封控、低维护的本地求职 MCP（macOS + Ego Lite）：确定性采集与拟人投递、原站回执核验、六平台回复推 Telegram。

[English](README.md) · [快速上手](docs/quickstart.md) · [86 行精简配置](config.example.yaml) · [工具参考](docs/usage.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/readme/dashboard-dark.png">
  <img src="docs/readme/dashboard-light.png" alt="job-agent dashboard --redact 离线脱敏看板（合成演示数据）" width="840">
</picture>

由真实渲染器 `job-agent dashboard --redact` 基于合成演示数据生成的离线看板快照，无真实投递或模型调用。[图片来源与说明](docs/images/SOURCES.md)。

## 快速开始

面向 **macOS + [Ego Lite](https://lite.ego.app/) + Codex / Claude Code** 工作流。只需 Python 3.10+、Git 和 uv；以下命令仅做本地初始化与自检，不启动后台服务，不访问外部站点。

```sh
# 1. 安装
git clone https://github.com/bmdy6/job-agent-mcp.git
cd job-agent-mcp
uv sync --project mcp --frozen

# 2. 初始化独立数据目录并做本地自检
export JOB_AGENT_HOME="$(mktemp -d)"
uv run --project mcp --frozen job-agent init
uv run --project mcp --frozen job-agent doctor --pretty

# 3. 查看今日战报（供脚本解析加 --json）
uv run --project mcp --frozen job-agent status
```

将 `$JOB_AGENT_HOME/mcp-clients.json` 中生成的配置注册到 Codex 或 Claude Code，然后下载并登录 [Ego Lite](https://lite.ego.app/) 即可按同一套方式运行，详见[快速上手](docs/quickstart.md)。请勿将私有目录或配置提交到 Git。

无浏览器离线体验：`uv run --project mcp --frozen python examples/offline-demo.py`。
演示仅使用合成数据，不启动浏览器、不调用付费 API、不发通知。

## 为什么这套方案不容易封号，也更好维护

- **核心采集与投递 0 LLM、纯确定性执行。** 职位抓取、规则初筛、拟人投递与回执校验全部由确定性 Python 引擎执行，不让大模型直接在页面上盲点；LLM 仅按需用于评分与生成建议回复。
- **按平台独立拟人节拍 + Fail-Closed 回执 + 批内熔断。** 模拟阅读停留、随机间隔与分段长休（51job 独立低频限速）；原站回执结果不明时标记 `unverified` 绝不自动重投；单平台批内连续失败自动熔断，保留其余队列且不阻塞其他平台。
- **低维护无人值守运维。** 三层配置架构把静态城市码内置在代码层，[config.example.yaml](config.example.yaml) 仅需 86 行；支持 `weekend_daily_limit: 0`（周末只囤岗不打招呼）、`login_paused` 每 30 分钟按营业时段自动探活恢复、以及同 HR 连发合并防刷屏的 Telegram 意图卡片。

**安全边界：** 默认发送前先完整展示待确认批次；登录、验证码与原站风控交还本人处理，绝不绕过平台保护。

## 平台能力矩阵

| Platform | Collect | Apply | Reply Monitor | Status |
| --- | --- | --- | --- | --- |
| BOSS (`boss`) | Yes | Communication receipt | Yes | verified |
| Zhilian (`zhilian`) | Yes | Application; message/attachment tracked separately | Yes | verified |
| 51job (`51job`) | Yes | Application + specified attachment; no greeting | Yes | verified |
| Nowcoder (`nowcoder`) | Yes | Default online resume; formal receipt, no greeting | Yes | verified |
| Liepin (`liepin`) | Yes | Blocked: formal resume flow unverified | Yes | blocked |

> Status 指投递成熟度，并非平台官方认可。脉脉（`maimai`）支持实验性公开目录采集与**可选只读 Web 聊天监听**（默认不启用；投递由脉脉 App 承接）。

## 架构一览

```mermaid
flowchart LR
    A[Codex / Claude Code] --> B[本地 MCP 服务]
    B --> C[SQLite 岗位库与回执账本]
    B --> D[批次预览 + 本人确认]
    D --> E[确定性 Python 引擎 + Ego Lite 拟人节拍]
    E --> F[原站回执 Fail-Closed 校验]
    F --> C
    C --> G[Telegram 意图卡片 / 脱敏离线看板]
```

Agent 负责决策与交互，确定性 Python Worker 负责采集、投递和监听，Ego Lite 负责真实浏览器执行，详见[架构说明](docs/architecture.md)。

导出脱敏演示看板：`job-agent dashboard --redact --out demo.html`（自动隐藏公司名、岗位标题、消息内容和外链；默认导出仍为本地私有快照）。

## 常用文档与参考

| 需要做什么 | 文档入口 |
| --- | --- |
| 首次安装、Ego Lite 与 MCP 注册 | [快速上手](docs/quickstart.md)、[最小配置](examples/mac-starter.yaml) |
| 精简配置、工具参数与 Agent 技能 | [86 行完整配置示例](config.example.yaml)、[工具参考](docs/usage.md)、[技能说明](skills/README.md) |
| 架构分层、回执与风控设计 | [架构说明](docs/architecture.md)、[架构图](docs/images/architecture.zh-CN.svg) |
| 每日巡航、回复监听与运维指令 | [每日任务](docs/daily/README.md)、[回复监听](docs/monitor-live/README.md)、[常用指令](docs/job-commands.md) |
| 版本化部署、升级回滚与隐私恢复 | [部署与回滚](docs/deploy.md)、[配置管理](docs/settings.md)、[隐私诊断与三账本恢复](docs/privacy.md) |

## 常见问题与运行边界

**为什么只推荐 macOS + Ego Lite？** 本项目优先把单套真实环境做到不封号、低维护，不为抽象兼容牺牲稳定性。真实网页操作与 `launchd` 定时任务针对 macOS + Ego Lite 验证；Linux 仅用于本地 MCP 查询、评分与[离线演示](docs/offline.md) CI，不支持原生 Windows（依赖 POSIX 锁）。

**不调大模型也能自动采集和投递吗？** 可以。核心采集、规则过滤、拟人投递、原站回执校验和基础回复分类都不消耗 LLM Token；模型 API 仅在启用深度评分或 Telegram 建议回复草稿时按需调用。

**需要把 `doctor` 全跑绿才能用吗？** 不需要。默认 `job-agent doctor --pretty` 只检查本地配置与数据库，按能力分项显示就绪状态和下一步；原站登录检查需显式指定平台探活。

**支持推送到哪些通知渠道？** 内置 Telegram（支持按意图分级、提取薪资与双休、合并同 HR 连发）与 Webhook（含企业微信）；个人微信需通过外部网关单独接入。

## 参与贡献与安全

详见 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [SECURITY.md](SECURITY.md)。开发与提交前请使用隔离目录运行离线测试（[测试说明](docs/usage.md#测试)），切勿提交简历、密钥、私聊记录或数据库文件。

## 许可证

本项目基于 [MIT License](LICENSE) 开源。
