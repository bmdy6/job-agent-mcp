# 在自己的 Mac 上从零开始使用

适合能在终端执行命令，或让 Codex / Claude Code 协助操作的用户。每个人独立安装，使用自己的简历、招聘账号、模型凭据和 Telegram Bot。当前没有多人网站、账号注册或手机独立运行入口。

公开安装仓库是 [bmdy6/job-agent-mcp](https://github.com/bmdy6/job-agent-mcp)。维护者另有私有开发仓库，通过脱敏导出同步公开版；新用户只需要公开版，不需要私有仓库或维护者的配置。公开版与私有版不能用 Git 提交号直接比较功能版本，公开同步提交会注明来源版本。

全流程分为：安装并离线验证 → 准备简历与模型 → 登录并采集一个平台 → 审核一个岗位 → 本人确认发送 → 可选 Telegram 和后台任务。每一步都有独立的成功标准。配置开关、预览 token 都不代替本人发送授权。

## 1. 安装依赖与代码

需要 macOS、Git、Python 3.10+、uv，以及 Codex 或 Claude Code。真实网站操作还需要已启动的 [Ego Lite](https://lite.ego.app/)。模型评分会使用你自己的 API 配额；没有模型凭据时可先完成离线试用。

从 [uv 安装页](https://docs.astral.sh/uv/getting-started/installation/) 安装 uv；已有 Homebrew 时可以执行 `brew install uv`。Git 首次提示安装 Command Line Tools 时，先完成 macOS 安装提示。运行：

```sh
git --version
uv --version
git clone https://github.com/bmdy6/job-agent-mcp.git
cd job-agent-mcp
uv sync --project mcp --frozen
uv run --project mcp python --version
```

成功标准：依赖安装成功，Python 版本不低于 3.10。后续命令都在这个仓库根目录执行。若 Python 缺失或版本不足，先运行 `uv python install 3.12`，再重新执行同步命令。

安装 Ego Lite 并完成引导，保持程序打开。执行 `ego-browser --help`、`ego-browser skill`。如果命令不存在，按其 [macOS 安装说明](https://github.com/citrolabs/ego-lite/blob/HEAD/skills/ego-browser/references/install-macos.md)补齐 CLI。普通 Chrome 和 `9222` 端口不能替代它。支持边界及接口版本见[浏览器说明](browser.md)。

## 2. 建立长期数据目录

日常安装使用默认目录 `$HOME/.job-agent`，后台部署器目前要求这个目录。自定义 `JOB_AGENT_HOME` 适合手动运行和隔离试用，不能直接用于原生后台部署。不要把 README 的 `mktemp` 临时演示目录当作长期目录。

```sh
export JOB_AGENT_HOME="$HOME/.job-agent"
umask 077
mkdir -p "$JOB_AGENT_HOME"
if [ -e "$JOB_AGENT_HOME/config.yaml" ] || [ -e "$JOB_AGENT_HOME/jobs.sqlite3" ]; then
  echo '已有安装：保留数据，停止初始化，按升级说明处理。'
else
  cp -n examples/mac-starter.yaml "$JOB_AGENT_HOME/config.yaml"
  uv run --project mcp python - <<'PY'
from job_agent.config import load_config
from job_agent.store import Store
load_config()
with Store():
    pass
print('配置有效，空岗位库已创建；未开启采集、投递或通知。')
PY
fi
```

成功标准：出现“配置有效，空岗位库已创建”。初始化只用于全新目录；已有数据库升级走[部署与回滚](deploy.md)。所有个人资料放在数据目录，不能提交到代码仓库。

## 3. 先验证离线功能

在独立临时目录执行[离线演示](offline.md#用临时数据试一遍)。只让那组演示命令使用临时 `JOB_AGENT_HOME`，建议在子 shell 中执行：

```sh
(
  export JOB_AGENT_HOME="$(mktemp -d)"
  # 在这里执行离线演示中的两组命令；括号外仍使用长期目录。
)
```

成功标准：合成岗位能被搜索，漏斗显示零投递、零回复，`dashboard.html` 能打开。合成数据不是招聘网站采集结果，dry-run 的模拟成功不算真实申请。

## 4. 准备自己的简历、经历与模型

用文本编辑器打开 `$JOB_AGENT_HOME/config.yaml`，把关键词、城市、`profile` 和 `scoring.model` 改成自己的。模型名必须是自己 API 账号可用的名称；`base_url` 使用该服务的 HTTPS API 地址。starter 不发送 `service_tier`，需要时再配置。完整字段见[配置参考](../config.example.yaml)。

主简历是 UTF-8 Markdown / 文本，默认放在 `$JOB_AGENT_HOME/resume.md`。PDF、Word 附件不能直接填作评分文本路径。可让 AI 调用 `resume_import(path=本地文件绝对路径)` 提取文本，核对排版、日期、数字和经历归因后，再保存为 `resume.md`；该工具只提取，不自动保存或上传。扫描版 PDF 需要另做 OCR。

平台实际发送的附件与评分文本是两份材料：在招聘网站本人账号里上传正确的 PDF / Word，并在需要附件的平台配置准确文件名。不要把本地 `resume.md` 当作已经上传的附件。

`experience/` 是可选的详细经历补充。需要时让 AI 使用 `experience_add(title=标题, md=已核实正文)` 保存；没有补充经历也可只用主简历评分，不必为通过检查重复添加简历。

凭据不写进 YAML 或聊天。下面命令在本机终端隐藏输入，创建私有 `daily.env.json`，已有文件会保留原键，仅更新本次输入的非空值。输入直接写入文件，不回显值：

```sh
uv run --project mcp python - <<'PY'
import getpass, json, os, tempfile
from pathlib import Path
from job_agent.config import job_agent_home
path = job_agent_home() / 'daily.env.json'
if path.exists() and path.stat().st_mode & 0o077:
    raise SystemExit('先将已有 daily.env.json 权限修正为 600，再继续。')
values = json.loads(path.read_text()) if path.exists() else {}
if not isinstance(values, dict) or any(not isinstance(v, str) for v in values.values()):
    raise SystemExit('已有凭据文件格式异常，保留原件并人工检查。')
for name in ('OPENAI_API_KEY', 'JOB_AGENT_TG_BOT_TOKEN'):
    value = getpass.getpass(name + '（暂不设置则直接回车）: ').strip()
    if value:
        values[name] = value
fd, temp = tempfile.mkstemp(dir=path.parent, prefix='.credentials-')
try:
    with os.fdopen(fd, 'w') as out:
        json.dump(values, out)
    os.replace(temp, path)
finally:
    Path(temp).unlink(missing_ok=True)
print('私有凭据文件已保存，未显示内容。')
PY
```

评分客户端本身只读进程环境（或显式 vault），因此注册 MCP 时使用下一节的启动包装器，把这个私有文件加载到进程环境。手动运行付费评分的 CLI 也需相同环境；不要假定 GUI 或 launchd 继承终端里的 `export`。通知发送器、daily、monitor、heartbeat 均支持这个私有文件；进程中已有同名变量优先。ai-vault 只为已有用户保留兼容，新用户不需要安装。

## 5. 接入 Codex 或 Claude Code

先在自己的数据目录创建启动包装器，确认没有同名文件后执行：

```sh
if [ -e "$JOB_AGENT_HOME/mcp-launch.py" ]; then
  echo '已有包装器，保留原件；先检查内容再决定是否更新。'
else
  cat > "$JOB_AGENT_HOME/mcp-launch.py" <<'PY'
import json, os
from pathlib import Path
home = Path(os.environ['JOB_AGENT_HOME']).expanduser()
keys = home / 'daily.env.json'
if keys.exists():
    if keys.stat().st_mode & 0o077:
        raise ValueError('daily.env.json must be private (chmod 600)')
    values = json.loads(keys.read_text())
    if not isinstance(values, dict) or any(not isinstance(v, str) for v in values.values()):
        raise ValueError('daily.env.json must map environment names to strings')
    for name, value in values.items():
        os.environ.setdefault(name, value)
from job_agent.server import mcp
mcp.run(transport='stdio')
PY
fi
```

选择使用的客户端注册。下面会固定数据目录和项目绝对路径；只需选择一条注册命令：

```sh
codex mcp add job-agent \
  --env "JOB_AGENT_HOME=$JOB_AGENT_HOME" --env JOB_AGENT_CALLER=codex \
  -- uv run --project "$PWD/mcp" python "$JOB_AGENT_HOME/mcp-launch.py"
```

```sh
claude mcp add job-agent --transport stdio --scope user \
  --env "JOB_AGENT_HOME=$JOB_AGENT_HOME" --env JOB_AGENT_CALLER=claude-code \
  -- uv run --project "$PWD/mcp" python "$JOB_AGENT_HOME/mcp-launch.py"
```

若客户端找不到 `uv`，先在终端 `command -v uv`，将注册命令中的 `-- uv` 换为输出的绝对可执行路径。别把 API key 放进注册参数。重新打开客户端会话，让 AI 调用 `setup_check()`、`search_jobs()`、`funnel_stats()`。

成功标准：客户端能列出 job-agent 工具，岗位库查询返回空列表而不是数据库错误。在提供 `required/status` 字段的诊断版本中，`setup_check.ok` 只汇总 `required: true` 的必需项，可选项未通过或 `not_checked` 不会单独让总结果失败。较旧版本可能把可选项也计入总结果，应逐项查看，不能把总结果当作完整在线状态：

| 项目 | 首次安装时怎么理解 |
| --- | --- |
| `config`、`database` | 应通过；缺库回到第 2 步。旧库版本不匹配走部署迁移。 |
| `resume`、`scoring_credentials` | 准备评分时应通过。缺主简历不代表采集和监听服务离线。 |
| `experience` | 可选补充；没有额外经历可暂留缺项，不影响必需项的总体结果。 |
| `ego_spaces` | 新诊断中是可选项，`not_checked` 表示本次未检查空间；旧版可能仅返回未验证。两者都不证明空间缺失或服务离线，应按实际配置和浏览器状态核对，不据此反复建空间。 |
| `platform_sessions` | starter 未选平台时未验证正常；选定平台并本人登录后再检查。 |
| `daily_last_run`、`monitor_diagnostics` | 最后记录，不等于当前完整运行状态；结合 `status()` / `reply_monitor_status()`、时间戳和原因码。 |

## 6. 本人登录，先采集一个平台

六个平台分别怎么登录、采集、准备文案和核验回执，见[平台首次使用流程](platforms/first-use.md)。先确认自己选择的平台覆盖到哪一步，再做真实测试。

先用 BOSS 做一次小规模采集。编辑现有 YAML 中 `collect.platforms.boss.enabled: true`，保留投递平台关闭和 `daily.enabled: false`。用 AI 执行：

> 检查 BOSS 采集配置，准备配置指定的“job-agent 采集”空间，把登录页交给我。只做登录准备，不开始采集、不投递，也不创建其他同名空间。

AI 应按本机 `ego-browser skill` 找到或创建配置的 Agent 采集空间，遇用户所有或重名空间时先停下说明。本人扫码或收验证码登录，再交还控制。不要在普通 Chrome 登录后就认为 Ego 会话也已登录。

调用 `setup_check()` 核对 BOSS 的 `platform_sessions`，再 `check_collection(platforms=["boss"])`。前者会开临时页面检查登录；后者只检查采集配置和本地状态。

确认只读采集后，调用 `start_collection(platforms=["boss"], confirm=true)`。再次用 `check_collection(platforms=["boss"])` 查看运行锁、分页进度和错误，再 `search_jobs(platforms=["boss"])` 获取精简岗位列表，检查城市与链接；对选中 ID 调 `get_job(job_id=实际ID)` 读取完整 JD。starter 的 `details_per_page: 1` 限制每页最多补一个详情（`0` 表示不访问详情），新任务与积压的本轮上限见[平台首次使用流程](platforms/first-use.md)。列表和详情共享三次日操作预算，额度耗尽、限频、非活跃时段可能让结果很少；不承诺固定耗时或条数。

首次选择牛客时，starter 已提供默认关闭的 `collect.platforms.nowcoder`，一个关键词、一个城市配合每日/每小时各 3 次操作及 120–240 秒间隔，支持两次搜索操作和最多一次详情。已有配置不要覆盖，合并字段前核对自己的额度；源码通用默认仍为各 2 次，详见[平台首次使用流程](platforms/first-use.md)。

成功标准：读到真实岗位，并能打开对应原站链接；通过 `get_job` 核对所选岗位的完整 JD。评分需要 JD；缺 JD 的岗位不要直接送评分。采集超时/额度耗尽需看 `collect.log` 和原因码，不能靠提高额度或重复提交解决。

## 7. 先评一个，再审核一个

把选中岗位的本地 ID 交给 AI：

> 先对这个岗位调用 preview_scoring，告诉我模型和预计请求数，等我确认费用后只评分这一条，不投递。

本人确认付费后，AI 才调用 `start_scoring(job_ids=[实际ID], confirm=true)`；用 `scoring_runs()` 查看结果。starter 的 `scoring.max_jobs: 1` 只限制每批一个岗位；`scoring.daily_budget_calls` 和 `scoring.daily_cost` 默认均未设置，因而没有这两项评分日预算上限，多次批次仍会累计调用和费用。需要每日上限时，可在已有 `scoring` 节点设置 `daily_budget_calls: 1`，将评分限制为每个配置时区自然日一次模型调用；金额限制还需配置模型价格，按已返回的 usage 判断，单次调用可能跨过上限。统一和分用途配置详见[模型用量与费用预算](settings.md)，评分前请核对预览结果。超时、余额不足或模型不支持时保留原记录，不循环重试。分数只辅助筛选，还要核对原始 JD。

准备 BOSS 文案时，保持 `greetings.generate.enabled: false`，让 AI 根据真实简历起草并由本人审阅，先使用固定招呼语。修改同一个 YAML 节点，不能在文件末尾再复制一个 `engine:`：

```yaml
engine:
  dry_run: true
  live_send_enabled: false
  platforms:
    boss:
      enabled: true
      greeting: "这里替换为本人已审核的完整招呼语"
      greeting_mode: send_message
      greeting_max_length: 200
      daily_limit: 1
      attachment_name: ""
```

这是**合并到现有配置的字段片段**，保留原来的其余节点。`200` 是本次短文案的本地限制，使用前核对自己的原站编辑器支持该长度；不代表当前所有账号的上限。不要直接发送示例句。BOSS 成功表示招呼语沟通回执，不能写成简历附件已送达。

调用 `preview_greetings(job_ids=[实际ID])` 查看岗位、公司、URL、完整文案、附件、动作和 `delivery_hold`。目前仍关闭真实发送，`delivery_enabled` 应为 false。如果文案不对、附件不对或有 hold，先解决再重新预览。

准备真实操作时，本人明确授权启用 `engine.dry_run: false` 和 `engine.live_send_enabled: true`，保留每日自动化关闭。**改配置后旧预览失效，必须重新预览。** AI 展示完整新批次，本人回复“确认发送这个岗位”之后，才允许 `send_greetings(confirm_token=新token)`。token 不是授权，过期、已使用或批次变化都要重做预览。

成功标准：`delivery_status()` 给出准确岗位的正面原站回执。`unverified` 表示结果不明：先只读核验，不自动重投。首次启用只做一个本人真正愿意申请的岗位。

其他平台按自己的实际流程单独设置，不直接照抄 BOSS：

| 平台 | 当前能力与必须检查的材料 |
| --- | --- |
| 智联 | 使用账号默认招呼语 `platform_default`；与逐岗位草稿不同。先本人核对原站默认文案，申请回执与消息回执分别核验。 |
| 51job | `greeting_mode: none`、`greeting: ""`，不发送招呼语；指定已上传附件的准确名称。启用还要求正整数 `greeting_max_length`，空文案可设为 1（配置哨兵，不是平台字数上限）。 |
| 猎聘 | 当前正式简历流程仍有 `resume_flow_unverified` 能力限制；可以检查和采集，不承诺开启配置即可正式投递，不通过改状态绕过。 |
| 牛客、脉脉 | 实验能力，保持默认关闭。 |

## 8. 可选：Telegram 通知

只用本人新建的 Bot 和本人私聊。打开 Telegram 的官方 `@BotFather`，用 `/newbot` 创建 Bot，拿到 Token 后用第 4 步的隐藏输入保存到 `daily.env.json`。不要复制维护者的 chat ID 或 Bot Token。

在自己的 Bot 对话中点击 Start，再发一句消息。新 Bot 尚未接任何网关时，可用下面的只读命令查看会话 ID，URL 和 Token 不回显：

```sh
uv run --project mcp python - <<'PY'
from job_agent.notify import secret
from urllib.request import urlopen
import json
token = secret('JOB_AGENT_TG_BOT_TOKEN')
try:
    with urlopen('https://api.telegram.org/bot' + token + '/getUpdates', timeout=15) as response:
        result = json.load(response)
    if not result.get('ok'):
        raise ValueError('Telegram rejected request')
    chats = {str(r['message']['chat']['id']) for r in result.get('result', [])
             if r.get('message', {}).get('chat', {}).get('type') == 'private'}
    print('私聊 chat_id:', ', '.join(sorted(chats)) or '暂无；先给自己的 Bot 发消息')
except Exception:
    raise SystemExit('未取到 chat_id。检查网络、Token 和 Bot 会话；不打印带 Token 的异常。') from None
PY
```

**已有 Hermes、Webhook 或其他程序消费这个 Bot 的消息时，跳过 getUpdates**，从现有集成取得本人 chat ID，避免抢占其更新。一个 Bot 不要交给两个消息消费者。

在现有配置中设置 `notify.enabled: true`、`notify.channels.telegram.enabled: true`，填写自己的字符串 `chat_id`。本人授权发一条测试通知后，调用 `notify_test(channel="telegram")`；成功标准是工具成功且本人实际收到测试消息。它不会向 HR 发消息。未收到时检查 Token、chat ID、Start、网络和开关；不要展示凭据。

## 9. 可选：回复监听与后台任务

先将 `engine.monitor.platforms` 改为自己已经登录并授权读取的平台，例如 `[boss]`。手动运行一轮：

```sh
uv run --project mcp job-agent monitor --once
```

这会真实读取原站消息并可能发送已启用的本人通知，执行前需授权；不会自动回复 HR。保持 Ego Lite 打开。成功标准是明确的新一轮轮询记录及对应平台结果；无新回复时零条正常，`outside_hours`、`not_due` 不能冒充已读原站。

需要后台监听时，按[部署说明](deploy.md)检查目标提交、停止所有写入者并部署。先保持 `daily.enabled: false`，这样首次安装不会顺带授权每日投递：

```sh
git fetch origin
uv run --project mcp python scripts/deploy.py --inventory
# 审阅目标版本并确认后台安装后执行；会真实安装并启动监听：
uv run --project mcp python scripts/deploy.py --revision origin/main
```

成功标准：`status: deployed`，`reply_monitor_status()` 中 installed/running 为 true，`deployment.commit` 对应目标提交，`last_poll_at` 持续更新且指定平台轮询成功。部署会构建独立运行快照；只修改开发目录或 `git pull` 不会升级已运行的服务。安装失败先读错误和备份，不反复安装。

`start_reply_monitor(confirm=true)` 只能启动已经安装的监听服务；它不是首次安装命令。停止监听调用 `stop_reply_monitor()`。要停止每日自动申请，设置 `daily.enabled: false` 或 `daily.deliver_enabled: false`；`command(action="pause")` 是暂停业务模式，与卸载监听服务不同。

每日自动化是额外授权。先完成真实单岗位验收、通知和附件核验，再按需开启 `daily.enabled`、`collect_enabled`、`deliver_enabled`，设置时间、刷新与额度；只需每日采集时保持 `deliver_enabled: false`。默认每日计划与详细行为见[配置参考](../config.example.yaml)和[使用说明](usage.md)。macOS 睡眠、关机、退出登录、断网或 Ego 退出时不能保证执行，不是云端常驻服务。launchd 是用户服务，登录后运行，漏跑与恢复看实际状态记录。

升级先审阅、备份，再用同一部署器切换；回滚用 `--rollback`。跨数据库版本回滚可能需要显式 `--restore-database`，会撤销备份之后的投递去重记录，先读[回滚边界](deploy.md#回滚)，不要盲目恢复。

## 常见卡点

| 现象 | 下一步 |
| --- | --- |
| MCP 工具没有出现 | 查客户端注册、uv 绝对路径和 MCP 错误，重开会话；不要改招聘平台配置。 |
| 找不到主简历，但旧投递还在运行 | 查 `scoring.resume_path` 指向的文本文件；已存文案、平台附件和评分材料各自独立。 |
| 采集成功但不能评分 | 看是否有 JD、主简历、模型名称及 MCP 进程凭据。 |
| 模型无 rate-limit header，第二条评分被拦 | 默认保护策略；先单条验证，仅在确认服务行为后设置 `scoring.require_ratelimit_header: false`。 |
| Preview needs enabled jobs | 检查投递平台开关、本地 ID、岗位链接和既有尝试历史。 |
| Greeting exceeds platform limit | 先核对文案和真实编辑器限制；不截断、不随意提高上限。 |
| Telegram 手动可用，后台缺 key | 检查私有 `daily.env.json` 权限和后台运行版本；旧版本监听不读取该文件，需升级到包含这项修复的版本。 |
| 平台暂停、验证码或会话不明 | 本人先处理原站问题；不自动解封。恢复方式见[使用说明](usage.md)。 |
| unverified / timeout | 查原站回执和本地尝试，使用只读核验；不要重发同一个岗位。 |

支持时提供版本、步骤、原因码和脱敏日志即可。不要公开简历、招聘消息、数据库、TG 凭据、完整配置或个人看板。

## 教程验证范围

2026-11-29，本次教程与启动器变更在 macOS、Python 3.14.3、uv 0.12.13 下完成隔离演练。从脱敏公开快照重新安装依赖，执行本页初始化、凭据保存代码（使用合成凭据）、MCP 包装器和离线示例；实际 stdio 连接发现 40 个工具，配置检查、岗位查询、漏斗、单条评分预览、固定文案预览及默认禁止真实发送均通过。重复初始化保留原配置。

私有源工作区全量测试 1001 项通过；公开快照测试 999 项通过、其中 5 项因无私有历史等条件跳过。wheel 和 sdist 构建通过，公开导出的相对链接与私密内容扫描通过。部署演练使用临时目录、注入的服务控制器和假浏览器，没有操作真实 launchd。

这不是另一位用户账号的真实全流程验收。新账号扫码、实际模型计费、原站单岗位申请、Telegram 收件及真实后台安装仍需本人按步骤确认与操作；原站界面变化可能影响适配器。教程明确写出这些步骤的成功标准，没有用离线结果代替原站回执。
