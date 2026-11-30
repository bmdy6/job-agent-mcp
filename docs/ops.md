# 本机自治运维

`job-agent ops check` 用确定性代码检查业务状态，不调用模型，也不打开招聘网站。
它复用 schema v7 的 `runs`、`events`、`notifications`，没有数据库迁移。运维手册以
`skills/job-agent-ops/SKILL.md` 为准；自动修复任务发现手册缺失会停止并报告。

## Telegram 主题与本机报错

`notify.telegram_topics` 是 Telegram 的主题白名单，省略时默认包含全部主题，保持旧行为；
空列表 `[]` 表示所有 Telegram 消息只留本机。其他 webhook 渠道不受这个白名单影响。
渠道开关、`notify.enabled` 和既有 HR 分类开关仍然生效；显式 MCP `notify_test` 渠道测试不受主题过滤。

| 主题 | 内容 |
| --- | --- |
| `reply` | monitor 的 HR 回复及既有申请状态通知 |
| `reply_reminder` | `ops replies` 的「待你回复」表格 |
| `delivery_summary` | 「📮 每日投递」及投递汇总；21:30 起的漏斗单独推送，不夹带运维自检错误 |
| `user_action` | `ops.rules.user_required` 的本人事项（登录、风控、异常跳转、账号类型），短信/扫码/验证码；同一指纹自动修复失败两次的「自动修不好」 |
| `alert` | 运行告警、心跳告警/恢复、平台/浏览器检查、模型预算告警 |
| `ops` | 运维自检表、开 Issue、修复、合并、部署等自动运维进度 |
| `daily_other` | 采集结果、跟进预览和跟进结果等其他每日推送 |

只看 HR 回复、投递数与必须本人处理的事项时，建议：

```sh
job-agent settings show notify
job-agent settings set notify.telegram_topics '["reply","reply_reminder","delivery_summary","user_action"]'
# 在已有配置修改授权、备份并确认 daily 空闲后执行：
job-agent settings set notify.telegram_topics '["reply","reply_reminder","delivery_summary","user_action"]' --confirm --reason 'keep Telegram focused on HR replies and delivery counts'
job-agent settings show notify.telegram_topics
job-agent settings history
```

被过滤的消息照常进入 `notifications`，主题保存在 `receipt.topic`；状态为 `sent`（表示本地处理完毕，
不代表实际发到 Telegram），不会留下 pending/failed 重试，也不会计入 ops check 的「未送达」。
队列重试时重新检查白名单；过滤后重新开启主题不会补发已完成的本机记录。

报错由自动运维处理，在本机用 `job-agent ops check` 查看完整自检，结合 dashboard、
`notifications` 表与 `$JOB_AGENT_HOME/logs/daily.log`（默认 `~/.job-agent/logs/daily.log`）排查；
其他 worker 日志在同目录。`ops check` 会写自检记录并可能推进已启用的运维闭环，
`--no-push` 只关闭此次推送，不是只读模式。生产 SQL 使用只读连接：

```sh
sqlite3 "file:${JOB_AGENT_HOME:-$HOME/.job-agent}/jobs.sqlite3?mode=ro" \
  "SELECT id,kind,json_extract(receipt,'$.topic') AS topic,status,error,created_at FROM notifications ORDER BY id DESC LIMIT 30;"
```

## 检查、提醒和配置

默认 13:00、21:30 检查，09:00、18:00 提醒本人回复。LaunchAgent 还每 300 秒执行
`ops poll`，处理队列、PR 和部署后验证；不会等到下一个日报才继续闭环。
时区来自 `engine.timezone`。休眠错过时段时，同日唤醒后补做，每个时段只记一次。

```sh
job-agent ops check             # 写 runs(kind=ops_check)，推 TG；启用自动化时推进闭环
job-agent ops check --no-push   # 不推 TG，仍写自检记录；并非生产只读命令
job-agent ops replies           # 本地查看并推送待本人回复；绝不发给 HR
job-agent ops status            # 查看指纹、队列和修复阶段
job-agent ops poll              # LaunchAgent 的短周期入口
```

检查包括 daily 状态、最后业务进展、心跳完成时间、monitor 连续失败，各平台当日
成功/不明/失败/尝试数，新告警水位、所有未送达通知数、数据库 quick_check、磁盘余量、
最近部署结果。21:30 日报包含当日首次成功投递岗位数、新回复分类、待回复、面试邀约，
以及近七个自然日首次成功投递岗位的回复率（每个岗位一次，仅计投递后完整原站入站消息）。
分平台投递流水会保留多次记录，因此与去重漏斗口径不同。

`ops.rules` 控制频次和阈值：

| 配置 | 默认 | 含义 |
| --- | --- | --- |
| zero_success_after | 21:30 | 工作日此时起检查零投递尝试及零成功 |
| zero_success_workdays | 2 | 连续工作日零成功（跨过周末，不含法定节假日规则） |
| reason_daily_count | 3 | 当天同平台、原因码、位置的记录次数 |
| heartbeat_stale_minutes | 15 | heartbeat 最近一次写入超时或缺失 |
| daily_stale_minutes | 120 | daily 未启动或无业务进展 |
| monitor_failures | 3 | 已记录连续失败；时段外正常 idle 不增加次数 |
| disk_free_mb | 1024 | 磁盘余量下限 |

原因码类别在 `ops.rules.expected/actionable/user_required`；支持 `browser_*` 这类 glob。
预期跳过不派修；登录/风控等本人事项只提醒，未知 monitor 原因码也留待本人核查。
新增原因码必须按手册审查后更新配置。计数是诊断记录频次，不宣称是独立故障数。
日志只扫描最近 30 个日志文件各末尾 1MB，缺失时间或被截断的记录不算已知当日故障。

已开启的投递平台按配置检查。猎聘、脉脉未开启时分别显示验证失败、网页无投递入口，
不自动启用。岗位方向过滤复用 `engine.title_exclude`，AI 应用方向可考虑
`["Android","机床","医疗器械算法","讲师","培训","测试"]`，包含匹配、忽略英文大小写。
“测试”范围较广，应本人确认；评分提示词同时要求核心领域不匹配且无证据时给低分。

待回复来自尚无后续已观测出站消息的 `question/resume_request/interview`，排除摘要、
合成状态、系统消息和已拒绝会话。后续简单确认语不抹掉前面尚未回答的问题。
monitor 新增保存已读到的出站消息；旧版本没保存的历史出站不能推断为未回复。
建议回复复用 draft_reply 与 qa.yaml，明确禁止模型调用；没有标准答案就提示本人按真实情况填写。
仅私有 TG 可含 HR 问题、建议和聊天链接，公开 Issue/日志只保留结构化诊断。

## 开单、修复和排队

`ops.enabled`、`ops.replies`、`ops.auto_fix`、`ops.auto_merge`、`ops.deploy` 默认全部关闭。
定时回复提醒由 `ops.replies` 单独控制；手动 `ops replies` 仍按明确命令执行。
必须配置 `ops.repository` 和 Mac 主仓库 `ops.repo_path` 才能开启后两项。

上线时注意：

- `ops.repo_path` 以 `_path` 结尾，`job-agent settings set` 会拒绝修改（路径和凭据字段都受保护）。先备份 `config.yaml`，再直接写这一项。
- launchd 的 PATH 里通常找不到 `codex`，`ops.fixer.command` 和 `ops.reviewer.command` 要写完整路径。
- 先跑一次 `job-agent ops check` 看表格，确认没有误报再开 `ops.auto_fix`：开了以后，已存下的自检结果会直接排队开 Issue。
发现问题按平台 + 原因码 + 稳定 Python 路径生成 SHA256 指纹，行号变化不另开单。
用 `auto-ops` 标签和正文标记查找已有打开 Issue，避免重复。
Issue 仅含原因码、计数、run_id、代码位置及同样的字段白名单摘录，不复制自由文本日志。

任务位于 `$JOB_AGENT_HOME/ops/tasks/<issue>/<attempt>/task.md`，模板随 wheel 安装。
`ops.fixer.command` 为 argv 数组，默认 `["codex","exec","--full-auto"]`；任务书作为一个
参数追加，不通过 shell 解释。stdin 为 `/dev/null`，独立会话后台运行；监督器负责超时终止，
子进程自由文本 stdout/stderr 丢弃，任务日志只留退出元数据，避免复制 HR 内容或密钥。
进程配置和最终退出记录都在 v7 数据库，不新增 JSON 状态文件。

默认同时最多一个（包含等待 PR、合并、部署、观察窗口），每天最多启动三次。
超过的保留 queued，次日恢复。失败次数跨天、跨进程重启保留；同一指纹两次失败后 halted，
TG 发“这个问题自动修不好”并附 Issue。部署验证失败、明确修复进程失败、成功退出却一小时
没有唯一 PR 均记失败。启动结果不明占用容量，不能靠重试制造第二个后台进程。

## 合并和部署

本地检查和审查可处理可信同仓库、main、非 draft 的 `auto-ops` PR；自动合并仍只处理
能关联到本控制器 Issue 的 PR。要求无冲突、完整文件列表、变更行数不超过 300。
保护路径和过大 PR 仍需人工处理，不因本地检查通过而自动合并。

### local 模式（默认）

`ops.gate.mode: local` 不依赖 GitHub Actions 的检查或模型审查评论。
默认选择本地，是因为私有仓库的 Actions 可能因账号付款失败或额度限制完全不启动，
且不应为了每个 PR 的审查另付模型 API 费用。commit status 写入本身不产生 Actions job。
Codex CLI 使用本机既有登录与额度，不配置或调用模型付费 API；CLI 额度不足也算审查失败。

开启 checks（`ops.enabled`）且配置 `ops.repository`、`ops.repo_path` 后，轮询发现新 head，
在临时 detached worktree 检出精确 head，临时 `JOB_AGENT_HOME`、`JOB_AGENT_TESTING=1`、
`JOB_AGENT_DEPLOY_REHEARSE=1` 下执行 `scripts/ci-checks.py`。
该脚本是本地与 `.github/workflows/ci.yml` 共用的命令定义：冻结依赖、示例配置、全量单测、
`.github/tests`、文档链接、公开文件卫生、offline-demo、wheel/sdist、脱离源码的安装 smoke，
以及固定版本 ruff correctness 检查。Actions 保留 Linux/Python 3.10、macOS/Python 3.13 矩阵；
本地只证明本机 OS/Python 的结果，不冒充跨平台矩阵验收。
临时 worktree 和数据在结束/超时后清理，主仓库工作区保持不动。
本地执行的是可信维护者的 PR 代码，临时数据目录不等于操作系统安全沙箱。

CI 经 `gh api` 写 `job-agent/local-ci` commit status：pending → success/failure。
local gate 只认当前 head 的这个 context 的最新状态，发布者必须与 `ops.reviewer.login` 一致；
其他 Actions/check-runs 或其他 context 的失败不参与 local gate。
`ops.reviewer.login` 默认空，运行时解析为本机 `gh api user` 的登录名；可显式固定身份，
若固定值与实际发布身份不同会保持阻塞。更换 gh 账户前应核对这一配置。

`ops.reviewer.command` 默认是当前找到的 Codex 路径加 `exec --sandbox read-only`。
参数用 argv 传递，stdin 是 `/dev/null`，不通过 shell。读取可信主仓库的
`.github/review-prompt.md` 和 `.github/scripts/review_contract.py`，首次提交 merge-base 到 head 的
完整文本 diff（后续增量和独立安全/Gemini 审查见七层对照表）；二进制或超过 120000 字节的 diff 不截断审查，转人工。
输出必须是严格 findings JSON，经契约校验后按既有安全格式发布 PR 评论，绑定当前 head/base。
本地审查不检出或导入 PR 代码，工作目录是私有任务目录。base 前进后重新审查；
缺失、过期、非法 JSON、非可信作者、超时、important 意见均不放行（旧格式 P1/P2 兼容为 important），人工 CHANGES_REQUESTED 也阻塞。
审查默认 15 分钟、CI 默认 30 分钟超时，分别用 `ops.reviewer.timeout_minutes`、
`ops.gate.timeout_minutes` 配置；超时终止整个进程组。审查与修复共用 `ops.fixer.max_concurrent`。

本地 CI 失败且 `ops.auto_fix` 开启时，调用同一个 fixer，在隔离 worktree 修改、提交并推回
原 PR 分支，不创建第二个 PR。不明回执不重发；相同 PR 的修复总计最多 3 轮，跨 head/重启保留，
并计入现有每日修复预算；第四次失败检查转 halted、推 TG。修复退出后等待新 head，
一小时仍没有新 head 就停下提醒。审查失败不会自动反复调用 Codex。
任务和日志位于 `$JOB_AGENT_HOME/ops/tasks/pr-<number>/<head>-<base>/`：`ci.log`、
`review.log`（只记录 SHA/意见数或失败类型）、`pr-<number>-repair-<round>/task.md` 与修复退出元数据。
修复 checkout 保留在任务目录供人工复核，不自动删除未提交工作。
CI 原文日志只留私有目录，不上传、不写入 PR 评论；fixer stdout/stderr 继续丢弃。
持久化预约或进程结果不明时保留并发槽位并提醒人工核对，不自动重启不明任务。

### github 模式

设置 `ops.gate.mode: github` 恢复现有逻辑，不启动本地 CI/审查/CI 修复。
所有当前 head 的 check 都必须 success，包含 `ops.required_checks`（默认 `CI gate`），
提交状态不能失败或缺页。审查只接受 `ops.review_bot`（默认 GitHub Actions bot）发布的
既有 `job-agent-review-result` 完整结果，绑定当前 head 和 main base；important 阻塞（旧格式 P1/P2 兼容为 important）。
使用此模式需要可用的 Actions 与模型审查工作流；停跑的 job、缺失或过期结果不算通过。

两种模式均在合并前重新获取完整证据，用 head SHA 约束 GitHub merge PUT。
仓库分支规则需与所选模式一致：local 使用 `job-agent/local-ci`，不要保留无法启动的
Actions 必需检查；github 使用 `CI gate`。本次代码不修改远端分支规则，也不绕过规则。
main 在最终检查与合并之间仍可能前进，应保留严格分支更新要求；GitHub 拒绝合并时转人工核对。

`ops.protected_paths` 默认保护部署脚本、数据库模块、配置、安全/风控/浏览器/平台模块、
运维控制器自身、skills 和 `.github/`；同时检查 rename 的旧路径。
保护路径或过大 PR 转 held，并推 TG 请 Claude 审查。不得为了自动合并删掉保护。

`ops.deploy` 是独立开关，关闭时合并后停在 merged 并提醒负责人。
开启后，合并确认只在配置的干净主仓库 main 执行 fetch、ff-only 同步，并核对远端仓库身份、
main 精确匹配合并 SHA，再执行：

```sh
export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"
python scripts/deploy.py --revision <merge-sha> --health-timeout 900
```

main 已前进、主仓库有脏改动、健康失败均停止并提醒。部署失败由现有 deploy.py 事务恢复
数据库、runtime、plist；不额外运行一次 `--rollback`，避免回滚上一次正常版本。
控制器在部署前关闭数据库连接，完成后重新打开，以适应失败恢复替换数据库文件。
外部请求/部署结果不明时进入人工核对状态，不盲目重复有副作用的动作。

部署实际完成后至少等 600 秒，执行 `ops check` 的相同检查并保存新记录，原因频率临时
按一次检查且仅查部署后的日志/流水。原因仍在即失败；没有新成功证据时继续观察，
有新成功且对应平台原因码未再出现才 resolved。历史同日旧记录不触发重复修复。

## 安装与验证

先完成手册、CI 和模型审查的人工审查，再部署此版本；确认 gh/codex 的本机授权可用。
使用受保护的 `settings set ... --confirm` 开启配置和 TG，首次建议只开自检推送，
审查结果后依次开 replies、auto_fix、auto_merge + deploy。安装器读取配置并用 `deploy.label_prefix + .job-agent-ops`：

```sh
export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"
"$JOB_AGENT_HOME/runtime/current/.venv/bin/python" scripts/install-ops.py --dry-run
"$JOB_AGENT_HOME/runtime/current/.venv/bin/python" scripts/install-ops.py
```

安装器只装独立 ops 标签，不修改 daily、monitor、heartbeat。

```sh
export JOB_AGENT_HOME=$(mktemp -d)
export PATH=$HOME/.local/bin:/opt/homebrew/bin:$PATH
uv run --project mcp python -m unittest discover -s mcp/tests
JOB_AGENT_DEPLOY_REHEARSE=1 uv run --project mcp python -m unittest discover -s mcp/tests
```

测试使用假 gh、假 fixer 和隔离 deploy 事务，不提交真实 Issue、不合并真实 PR、不碰真实 launchd。
本机运行状态在 `ops status` 可审查；held/held_running 需要人工核对外部实际结果后处理，
本版不提供自动清空预算或解除停机的命令。

## 七层防线与风险分级

| 文章防线 | 当前实现 | 边界 / 未做部分 |
| --- | --- | --- |
| 第一关：提交前自证与无记忆复查 | fixer 临时目录全量自测、部署演练；新会话只读 Codex 审查；可选 Gemini 交叉审查 | Gemini 默认关闭，开启后单独绑定凭据；未开时没有第二模型 |
| 第二关：AI 审查、分级与收敛 | important / nit / pre_existing，只有 important 阻塞；增量 diff、显式解决旧发现、正文去重；CI 修复最多三轮后 user_action | 未实现多 Agent 投票过滤；base / 历史 / 策略改变时完整重审 |
| 第三关：独立安全审查 | 通用 Codex 后独立执行 security-review-prompt.md，安全凭据绑定 head/base/策略；失败关闭合并 | 覆盖隐私、凭据、越权、风控/限速、替用户发消息、不明重投 |
| 第四关：确定性 CI | ci-checks.py 共用冻结依赖、全量单测、部署演练、工作流测试、文档/隐私检查、构建/安装 smoke、ruff | 本地只验证本机平台，Actions 保留矩阵；不把本机结果冒充跨平台通过 |
| 第五关：风险分级审批 | 保护路径 / 超行数 held + TG 等 Claude；可信同仓库低风险全绿才自动合并 | 单用户方案，未实现文章的中风险一人 / 高风险两人人工审批制 |
| 第六关：合并队列、开关与灰度 | 合并前刷新 head/base、SHA 约束合并；落后 main 自动更新后重跑；危险能力默认关闭 | 未接 GitHub Merge Queue；单用户以配置开关替代流量灰度，未实现内部试用分组放量 |
| 第七关：发现、回滚与事故沉淀 | deploy.py 事务回滚、部署后十分钟复查、失败自动熔断；代码改动必须带 mcp/tests 新增/修改，否则 missing_regression_test；同指纹两次失败停机 | 文件级门禁不能证明测试语义；未建历史事故 PR 的每日 Review Agent Eval 集 |


表中按用户文章的原始七关顺序对照；Gemini 是附加交叉审查，不替换第四关 CI。默认关闭能力不等于已启用。

| 风险 | 判定 | 自动行为 |
| --- | --- | --- |
| 高风险 | 命中 `ops.protected_paths`，含 rename 旧路径 | 只开 Issue/PR，held + TG 等 Claude；不自动合并 |
| 超出自动额度 | 非保护路径，变更行数 > `ops.max_changed_lines` | held + TG 等 Claude |
| 低风险 | 非保护路径，≤ `ops.max_changed_lines` | CI、通用审查、安全审查、已启用的 Gemini、回归文件门禁全部通过且 head/base 当前，才可自动合并 |

### 审查配置与历史兼容

新增 findings 的可选 `category` 不改变既有 JSON 外层；旧结果 P1/P2 视为 important、P3 视为 nit。
local 模式使用 version=2 的独立 `general/security/cross` 凭据，绑定 head、base、提示词、command/model；
旧 local 评论不能冒充安全或 Gemini 审查。github 模式继续读取既有 version=1 评论并理解 category。
后续 head 沿已审 head 前进且 base/策略未变时，审查新 diff；未修改路径的已有问题继续阻塞，
改动路径的旧问题交同一轮审查复核。输出可增加 `resolved` ID 列表，只有明确指出新 diff 修复的旧问题才移除；仅省略旧问题不能清除阻塞。正文只展示新问题，机器凭据仍保存未解决问题。
PR 强推改写、base 更新或策略变化会回到完整 diff，不能继承陈旧通过凭据。

`ops.cross_reviewer` 默认 `{enabled: false, command: [], model: '', timeout_minutes: 15}`。
启用前在运行 LaunchAgent 的桌面登录会话执行 `agy models` 核对账号可用模型，选最高档；例如确认可用后选
`gemini-3.8-flash-high`。command 使用现有只读 `agy-ask` 绝对路径；控制器按其接口追加任务目录、提示词，
通过 `AGY_ASK_MODEL` / `AGY_ASK_TIMEOUT` 传递配置，绝不写死模型。此 PR 不安装或改动 agy/登录/launchd。

### 自动熔断

控制器持久保存自动合并的 SHA、PR、时间及部署/复查失败。最近 7×24 小时内任意一个自动合并 PR
部署失败（包括无法确认健康的保守失败）或部署后仍出现对应原因码，就调用与 `settings set` 相同的
受保护写入与配置历史备份，将 `ops.auto_merge` 置 false，并推 `user_action` 告知原因和 PR。
保留 `auto_fix`，所以后续继续开 Issue/PR，等 Claude 审查后手动重新打开合并开关。
写配置遇到 daily 锁或异常时，当前轮也不合并，持久 pending 并在后续轮重试；已触发的 pending 不受七天窗口到期影响。升级前正在验证的部署记录也纳入跟踪。
已处理的失败不会因重启或手动重新启用而重复熔断。超过 7 天的旧失败不触发；同指纹两次失败预算仍保留。

### 数据看板与发布

每次 `ops poll` 结束（包括 disabled 或轮询异常）尝试原子刷新 `$JOB_AGENT_HOME/dashboard.html`；
生成/SSH 失败不会中断原控制循环或覆盖最后成功快照。主内容为求职数据，运维摘要位于页面最下方，
只读既有 ops check/state。可选 `dashboard.publish` 默认关闭，启用后通过 SSH 原子推送单个 HTML。
只提供服务器 HTTPS + basic auth + noindex 的 nginx 片段，不安装本地静态服务，不配置 Tailscale/Funnel。
服务器访问控制与私有目标配置由 Claude 审查后执行，详见 [看板说明](dashboard.md)。
