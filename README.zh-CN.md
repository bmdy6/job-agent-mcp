# job-agent

[English](README.md)

让 Claude Code / Codex 帮你求职的 MCP 系统：采集岗位、给已存 JD 评分、准备招呼语，在 BOSS、智联、猎聘和 51job 审核投递。回复监听可通知你自己的 Telegram。真实发送和每日自动化默认关闭；手动投递必须先预览、由你确认。只有拿到原站回执才算发送成功。

**第一次在自己的 Mac 上安装：从[完整安装与使用教程](docs/mac-quickstart.md)开始。** 包含长期数据目录、简历与模型凭据、MCP 接入、本人登录、单岗位审核、Telegram 和后台任务。公开分发仓库为 `bmdy6/job-agent-mcp`；每个人独立运行，不共用维护者的账号和资料。猎聘正式简历投递当前仍受能力限制，不能据已有适配器推断可发送。

<img src="docs/images/architecture.zh-CN.svg" alt="MCP 和 CLI 经 service、engine、platforms、browser 与 SQLite 编排" width="838">

[架构说明](docs/ARCHITECTURE.md) 介绍当前分层。图是结构示意，不是运行截图；虚线路由为计划功能。

## 快速开始：先离线试用

需要 Python 3.10+ 和 [uv](https://docs.astral.sh/uv/)。先设置独立的 `JOB_AGENT_HOME`；以下命令使用 POSIX shell（Windows 通过 WSL 运行；当前运行时使用 POSIX 文件锁）。使用合成数据，不启动浏览器、不调用付费 API、不发通知。最小离线配置不会检查已启用浏览器平台的会话。

```sh
export JOB_AGENT_HOME=$(mktemp -d)
git clone https://github.com/bmdy6/job-agent-mcp.git
cd job-agent-mcp
uv sync --project mcp
cat > "$JOB_AGENT_HOME/config.yaml" <<'YAML'
collect:
  keywords: [Agent]
  cities: [杭州]
scoring:
  key_source: env
  resume_path: $JOB_AGENT_HOME/resume.md
YAML
uv run --project mcp job-agent collect --once --dry-run --platform boss
uv run --project mcp python - <<'PYTHON'
import asyncio, json
from job_agent.store import Store
from job_agent.server import mcp
from job_agent.service.read_tools import search_jobs, funnel_stats
with Store() as store:
    store.upsert_job(platform='boss', platform_job_id='offline-demo',
        title='Agent developer (synthetic)', company='Demo company', city='杭州',
        jd='Requirements: Python and SQL', salary='10-20K')
async def check():
    result = await mcp.call_tool('setup_check', {})
    print(json.dumps(result[1], ensure_ascii=False))
asyncio.run(check())
print(json.dumps(search_jobs(query='Agent'), ensure_ascii=False))
print(json.dumps(funnel_stats(), ensure_ascii=False))
PYTHON
uv run --project mcp job-agent dashboard --out "$JOB_AGENT_HOME/dashboard.html"
```

采集 dry-run 写入 `collect-dry-run.sqlite3`；合成岗位另存 `jobs.sqlite3`。预期看到一个已存岗位、零投递/回复和一份本地 HTML 看板。只读工具不会初始化或迁移缺失的数据库，示例通过代码明确初始化空库。新库可以直接创建；已有生产库升级必须经过部署迁移上下文。参见[离线示例](docs/offline.md)和[后端迁移说明](docs/backend-migration.md)。

## 操作系统支持范围

| 能力 | Linux / Windows (WSL) | macOS |
| --- | --- | --- |
| MCP、已存岗位/JD、离线采集预览、评分、漏斗与看板 | 支持 | 支持 |
| 通过 Ego Lite 采集真实网站和投递 | 不支持 | 需要 Ego Lite 和自己的登录会话 |
| launchd 每日任务、回复监听、`deploy.py` | 不支持 | 显式配置后支持 |

Ego Lite（[ego(lite)](https://lite.ego.app/)）是带任务空间 CLI `ego-browser` 的独立免费 Chromium 浏览器，为引擎提供独立的采集、投递和监听空间。本仓库不附带它。macOS 与 Windows 安装包从 [lite.ego.app](https://lite.ego.app/) 下载；按[安装说明](https://github.com/citrolabs/ego-lite/blob/HEAD/skills/ego-browser/references/install.md)完成引导后，`ego-browser` 会出现在 PATH 上。然后运行 `ego-browser --help` 和 `ego-browser skill`。[macOS 步骤](https://github.com/citrolabs/ego-lite/blob/HEAD/skills/ego-browser/references/install-macos.md)，[Windows 步骤](https://github.com/citrolabs/ego-lite/blob/HEAD/skills/ego-browser/references/install-windows.md)。Linux 没有安装包。

本项目的真实采集、投递和监听只支持 macOS，文档依据的是 Ego Lite 0.6.3.17。安装后 `ego-browser skill` 打印的才是当前程序的接口；若与[浏览器说明](docs/browser.md)里的任务空间调用不一致，不要假定更新版本可以直接使用。没有匹配的 Ego Lite 时只能用离线功能；模型评分仍需自己的 API 凭据和授权。

## 接入 Codex / Claude Code

从仓库根目录注册 [stdio MCP](docs/usage.md#注册到-codex--claude-code)，重启客户端会话。在 MCP 服务环境中设置相同的 `JOB_AGENT_HOME`；客户端不一定继承终端环境。然后调用 `setup_check()`、`search_jobs()` 和 `funnel_stats()`。

首次 `setup_check()` 返回 `ok: false` 是正常的，`missing` 可能包含：

| 缺项 | 怎么补 |
| --- | --- |
| `ego` | 从 [lite.ego.app](https://lite.ego.app/) 安装 ego(lite) 并完成引导，让 `ego-browser` 出现在 PATH 上。离线使用可暂不补。 |
| `ego_spaces` | 授权真实使用后，由对应引擎预检解析配置的任务空间名称；引擎未启动前此项保持未验证。 |
| `platform_sessions` | 在配置的采集空间自行登录；只启用要用的平台，再检查。未选择会话是未验证，不代表安装失败。 |
| `scoring_credentials` | 设置 `scoring.api_key_env` 指定的环境变量（默认 `OPENAI_API_KEY`），使用 `key_source: env`。仍缺失时，`setup_check` 会写出未设置的变量名，或读不到的 vault 文件路径。 |
| `resume` | 在 `scoring.resume_path` 放 UTF-8 主简历，示例为 `$JOB_AGENT_HOME/resume.md`。路径已配置但文件缺失或为空时，`resume` 原因会写出解析后的路径。 |
| `experience` | 可选补充：在 `$JOB_AGENT_HOME/experience/` 添加自己的 Markdown 经历，或调用 `experience_add`；只有主简历也能评分。 |

已安装时 `ego` 可能通过。未初始化时的 `database`、自定义配置的平台上限警告等会另行列出。没有浏览器会话、简历或评分凭据，仍可使用本地搜索、离线预览和统计。

### 首次使用：哪些交给 AI，哪些要你本人做

安装配置可以交给 Codex 或 Claude Code，跟它说「按 Mac 完整教程安装，分阶段检查；登录、付费和发送等我确认」：

1. 安装 uv 和 Ego Lite，克隆仓库，注册 MCP。
2. 新建 `JOB_AGENT_HOME`，复制 `config.example.yaml`，按你的岗位方向和城市改好。
3. 放主简历、写经历、设置评分 key。
4. 跑 `setup_check()`，核对配置、数据库及所需功能的材料。`experience` 可选；`ego_spaces` 当前固定显示未验证，不能要求所有项全绿或据此判断后台离线。

最后一步只能你本人做：

5. 在 Ego Lite 的采集空间里，把要用的平台挨个登录一遍（扫码或收验证码，AI 替不了），再跑一次 `setup_check()` 确认。登录过期时，告警会告诉你去哪个空间补登。

## 配置与使用流程

新 Mac 长期安装先使用 [mac-starter.yaml](examples/mac-starter.yaml) 和[完整教程](docs/mac-quickstart.md)。[config.example.yaml](config.example.yaml) 是完整字段参考，包含浏览器监听设置，`setup_check()` 可能检查这些平台的会话。修改已有配置前先备份；纯离线试用保留快速开始中的最小配置。

示例默认从环境变量读密钥。ai-vault 可选，已有显式 vault 配置仍兼容；监听启动器可通过 `JOB_AGENT_LOCAL_KEYS_FILE` 显式指定可选的本地密钥文件，环境变量优先。没有评分段的旧配置保留历史默认值。模型名换成自己账号可用的模型；服务不支持该参数时，删除 `service_tier: priority`。

| 阶段 | 工具和行为 |
| --- | --- |
| 采集与筛选 | `check_collection(platforms=["boss"])`，再授权 `start_collection(platforms=["boss"], confirm=true)`；必须选平台。 |
| 评分与文案 | `preview_scoring`，再授权付费 `start_scoring`；结合 JD 和自己的经历准备招呼语。 |
| 审核与发送 | `preview_greetings`，展示完整批次，获得本人确认后 `send_greetings`。 |
| 回复与统计 | 单独授权 `start_reply_monitor`；用 `delivery_status` 和 `funnel_stats` 查看。 |

[工具和配置](docs/usage.md) · [Agent 技能](skills/README.md) · [每日任务](docs/daily/README.md) · [配置与回滚](docs/settings.md)。

四个主要平台已有适配器。可用性取决于原站当前界面与个人会话，已关闭平台和不明确的回执需核查。牛客/脉脉适配器仍属实验，默认关闭。引擎执行限频和登录/风控暂停。回执不明记 `unverified`，不会自动重试；是否停止该平台剩余批次由配置控制。常见问题建议和跟进名单仅发给本人，发送须另行授权。

个人信息保存在本地数据目录。招聘平台可能限制自动化，请使用本人账号，从 dry-run 开始。调用日志保留摘要，私有数据库可能含完整招呼语和回复。诊断包括评分 run_id、token 用量、运行状态和平台原因码，见[监听说明](docs/monitor-live/README.md)。

## macOS 部署

更改已安装运行时前，先看[部署与回滚](docs/deploy.md)。盘点也使用项目环境：

```sh
uv run --project mcp python scripts/deploy.py --inventory
# 审查目标版本并停止其他写入者后才能部署：
uv run --project mcp python scripts/deploy.py --revision <reviewed-commit>
```

离线试用无需部署。部署器在 macOS 控制 launchd 并迁移已有数据库。

## 测试

从仓库根目录执行：

```sh
export JOB_AGENT_HOME=$(mktemp -d)
JOB_AGENT_DEPLOY_REHEARSE=1 uv run --project mcp python -m unittest discover -s mcp/tests
```

测试使用临时数据和假浏览器；公开仓库或浅克隆缺少私有历史提交时，历史比较会跳过。公开发行版采用 [MIT License](https://github.com/bmdy6/job-agent-mcp/blob/main/LICENSE)。
