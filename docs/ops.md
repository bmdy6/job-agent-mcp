# 本机自治运维

`job-agent ops check` 用确定性代码检查业务状态，不调用模型，也不打开招聘网站。
它复用 schema v7 的 `runs`、`events`、`notifications`，没有数据库迁移。运维手册以
`skills/job-agent-ops/SKILL.md` 为准；自动修复任务发现手册缺失会停止并报告。

## 历史投递诊断的窄范围对账

正常 `ops poll` 会在启动修复队列前核验旧的排队诊断：只有从未启动修复、没有 PR、
不明 worker 或外部动作记录，且平台、apply 位置、原因码、指纹及每个累计日期窗口的
计数和最后观察时间都能由保留的历史投递审计行完整证明时，才将其标记为 resolved。
适用来源仅限已知 reconciliation bookkeeping 和效果前的持久暂停快照；同码的真实
历史失败、日志混入、未知来源或证据缺失均保持原样。此路径不恢复平台、不改投递回执、
不重试申请，也不撤销运维深度处理作出的暂停决定。

本地退役先持久化，Issue 关闭继续使用既有仓库、作者和指纹标记校验。GitHub 不可用或
归属无法确认时保留未关闭回执，后续正常轮询核对；不会因此重新启动已退役的诊断。
`ops reconcile-uncertain` 仍只核对不明远端效果，不执行此类退役或关闭操作。
队列对已有暂停使用共享 `pause_status` 投影；monitor 保留兼容的 `*_paused` 状态，
另在 `pause_reason` 返回有限的安全原因投影，不把运维暂停冒充新风控事件。

## Telegram 主题与本机报错

`notify.telegram_topics` 是 Telegram 的主题白名单，省略时默认包含全部主题，保持旧行为；
空列表 `[]` 表示所有 Telegram 消息只留本机。其他 webhook 渠道不受这个白名单影响。
渠道开关、`notify.enabled` 和既有 HR 分类开关仍然生效；显式 MCP `notify_test` 渠道测试不受主题过滤。

| 主题 | 内容 |
| --- | --- |
| `reply` | monitor 的 HR 回复及既有申请状态通知 |
| `reply_reminder` | `ops replies` 的「待你回复」表格 |
| `delivery_summary` | 「📮 每日投递」及投递汇总；21:30 起的漏斗单独推送，不夹带运维自检错误 |
| `user_action` | `ops.rules.user_required` 的本人事项（登录、风控、异常跳转、账号类型），短信/扫码/验证码；同一指纹 Codex 深度处理失败两次的「系统自己修不好」 |
| `alert` | 运行告警、心跳告警/恢复、平台/浏览器检查、模型预算告警 |
| `ops` | 运维自检表；开单、修复、合并和部署进度只留台账 |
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
预期跳过不派修；登录/风控等本人事项只提醒，未知原因码交给 codex-deep 核查。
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
- launchd 的 PATH 里通常找不到 `codex`，`ops.fixer.command` 和 `ops.reviewers` 中的 command 要写完整路径。
- 先跑一次 `job-agent ops check` 看表格，确认没有误报再开 `ops.auto_fix`：开了以后，已存下的自检结果会直接排队开 Issue。
发现问题按平台 + 原因码 + 稳定 Python 路径生成 SHA256 指纹，行号变化不另开单。
用 `auto-ops` 标签和正文标记查找已有打开 Issue，避免重复。
Issue 仅含原因码、计数、run_id、代码位置及同样的字段白名单摘录，不复制自由文本日志。

任务位于 `$JOB_AGENT_HOME/ops/tasks/<issue>/<attempt>/task.md`，模板随 wheel 安装。
`ops.fixer.command` 为 argv 数组，默认 `["codex","exec","--full-auto"]`；任务书作为一个
参数追加，不通过 shell 解释。stdin 为 `/dev/null`，独立会话后台运行；监督器负责超时终止，
子进程自由文本 stdout/stderr 丢弃，任务日志只留退出元数据，避免复制 HR 内容或密钥。
进程配置和最终退出记录都在 v7 数据库，不新增 JSON 状态文件。

普通队列默认同时一个、每天最多三次；codex-deep 单独每天最多一个，最多同时一个，且不与已知正在写入的普通 worker 并行。
超过的保留 queued，次日恢复。失败次数跨天、跨进程重启保留；同一指纹普通修复失败两次后转 codex-deep，不推 TG；深度处理另有两次失败预算。部署验证失败、明确修复进程失败、成功退出却一小时
没有唯一 PR 均记失败。启动结果不明占用容量，不能靠重试制造第二个后台进程。

## 合并和部署

本地检查和审查可处理可信同仓库、main、非 draft 的 `auto-ops` PR；自动合并仍只处理
能关联到本控制器 Issue 的 PR。要求无冲突、完整文件列表、变更行数不超过 300。
保护路径和过大 PR 升级 codex-deep；保护路径必须通过严格门禁，过大 PR 需拆小后重新检查。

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
local gate 只认当前 head 的这个 context 的最新状态，发布者必须与 `ops.review_login` 一致；
其他 Actions/check-runs 或其他 context 的失败不参与 local gate。
`ops.review_login` 默认空，运行时解析为本机 `gh api user` 的登录名；可显式固定身份，
若固定值与实际发布身份不同会保持阻塞。更换 gh 账户前应核对这一配置。

默认审查器的 `command`是当前找到的 Codex 路径加 `exec --sandbox read-only`。
参数用 argv 传递，stdin 是 `/dev/null`，不通过 shell。读取可信主仓库的
`.github/review-prompt.md` 和 `.github/scripts/review_contract.py`，首次提交 merge-base 到 head 的
完整文本 diff（后续增量和独立安全/Gemini 审查见七层对照表）；二进制或超过 120000 字节的 diff 不截断审查，交 codex-deep 重新拆分方案。
输出必须是严格 findings JSON，经契约校验后按既有安全格式发布 PR 评论，绑定当前 head/base。
本地审查不检出或导入 PR 代码，工作目录是私有任务目录。base 前进后重新审查；
缺失、过期、非法 JSON、非可信作者、超时、important 意见均不放行（旧格式 P1/P2 兼容为 important），人工 CHANGES_REQUESTED 也阻塞。
审查默认 15 分钟、CI 默认 30 分钟超时，分别用各审查器的 `timeout_minutes`、
`ops.gate.timeout_minutes` 配置；超时终止整个进程组。审查与修复共用并发约束，深度处理另限一个。

本地 CI 失败且 `ops.auto_fix` 开启时，在隔离 worktree 修改并推回原 PR 分支；相同 PR 最多普通修复两轮，跨 head/重启保留并计入每日普通预算，之后升级 codex-deep。不明回执不重发。修复退出后等待新 head，
一小时仍没有新 head 就升级 codex-deep。审查失败写入 review_failed 台账，由独立 codex-deep 会话重新考虑方案。
任务和日志位于 `$JOB_AGENT_HOME/ops/tasks/pr-<number>/<head>-<base>/`：`ci.log`、
`review.log`（只记录 SHA/意见数或失败类型）、`pr-<number>-repair-<round>/task.md` 与修复退出元数据。
修复 checkout 保留在任务目录供人工复核，不自动删除未提交工作。
CI 原文日志只留私有目录，不上传、不写入 PR 评论；fixer stdout/stderr 继续丢弃。
持久化预约或进程结果不明时保留并发槽位并交 codex-deep 核对，不自动重启不明任务。

### github 模式

设置 `ops.gate.mode: github` 恢复现有逻辑，不启动本地 CI/审查/CI 修复。
所有当前 head 的 check 都必须 success，包含 `ops.required_checks`（默认 `CI gate`），
提交状态不能失败或缺页。审查只接受 `ops.review_bot`（默认 GitHub Actions bot）发布的
既有 `job-agent-review-result` 完整结果，绑定当前 head 和 main base；important 阻塞（旧格式 P1/P2 兼容为 important）。
使用此模式需要可用的 Actions 与模型审查工作流；停跑的 job、缺失或过期结果不算通过。

两种模式均在合并前重新获取完整证据，用 head SHA 约束 GitHub merge PUT。
仓库分支规则需与所选模式一致：local 使用 `job-agent/local-ci`，不要保留无法启动的
Actions 必需检查；github 使用 `CI gate`。本次代码不修改远端分支规则，也不绕过规则。
main 在最终检查与合并之间仍可能前进，应保留严格分支更新要求；GitHub 拒绝合并时交 codex-deep 核对。

`ops.protected_paths` 默认保护部署脚本、数据库模块、配置、安全/风控/浏览器/平台模块、
运维控制器自身、skills 和 `.github/`；同时检查 rename 的旧路径。
保护路径或过大 PR 转 codex-deep，不推 TG。保护路径需 local 模式、当前 head 全量 CI、部署演练、Codex 通用与安全审查、Gemini 交叉审查和回归测试全部通过；不得删掉保护绕行。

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
外部请求/部署结果不明时交 codex-deep 核对，不盲目重复有副作用的动作。

部署实际完成后至少等 600 秒，执行 `ops check` 的相同检查并保存新记录，原因频率临时
按一次检查且仅查部署后的日志/流水。原因仍在即失败；没有新成功证据时继续观察，
有新成功且对应平台原因码未再出现才 resolved。历史同日旧记录不触发重复修复。

## 安装与验证

先完成手册、CI 和模型审查，再部署此版本；确认 gh/codex 的本机授权可用。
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
本机运行状态在 `ops status` 可审查；held/held_running 由 codex-deep 核对外部实际结果后处理，
不提供自动清空预算的命令；不明进程须先核对外部事实，不能清状态抢占。

`job-agent ops reconcile-uncertain` 在控制器锁内仅执行 GitHub GET 和本机台账对账，
不启动 worker、发送通知、合并或部署。它要求可信 Issue、仓库和固定 head/base 的合并意图；
旧 held 记录还须有历史不明操作标记与匹配的检查回执。只有明确的已合并结果和 base 祖先证据
才能确认合并。当前 main 已前进时，旧 SHA 不会重新排入部署；若当前不可变运行时、
部署成功及健康回执、可信仓库的提交祖先关系均匹配，则采用已成功部署的后继版本进入观察，
不明部署也只凭该正向证据对账，不重试部署。缺证据保持 held。
返回值包含 advanced、held、failed 和有界错误阶段；partial/held 或控制器锁忙返回退出码 75。
`ops status` 展示最近一轮远程诊断、已确认合并及采用的发布 SHA；下一轮健康读取清除旧的瞬时错误。

## 七层防线与风险分级

| 文章防线 | 当前实现 | 边界 / 未做部分 |
| --- | --- | --- |
| 第一关：提交前自证与无记忆复查 | fixer 临时目录全量自测、部署演练；新会话只读 Codex 审查；可选 Gemini 交叉审查 | Gemini 默认关闭，开启后单独绑定凭据；未开时没有第二模型 |
| 第二关：AI 审查、分级与收敛 | important / nit / pre_existing，只有 important 阻塞；增量 diff、显式解决旧发现、正文去重；CI 普通修复最多两轮后 codex-deep | 未实现多 Agent 投票过滤；base / 历史 / 策略改变时完整重审 |
| 第三关：独立安全审查 | 通用 Codex 后独立执行 security-review-prompt.md，安全凭据绑定 head/base/策略；失败关闭合并 | 覆盖隐私、凭据、越权、风控/限速、替用户发消息、不明重投 |
| 第四关：确定性 CI | ci-checks.py 共用冻结依赖、全量单测、部署演练、工作流测试、文档/隐私检查、构建/安装 smoke、ruff | 本地只验证本机平台，Actions 保留矩阵；不把本机结果冒充跨平台通过 |
| 第五关：风险分级审批 | 保护路径 / 超行数升级 codex-deep；保护路径通过更严门禁后可自动合并 | 单用户方案，未实现文章的中风险一人 / 高风险两人人工审批制 |
| 第六关：合并队列、开关与灰度 | 合并前刷新 head/base、SHA 约束合并；落后 main 自动更新后重跑；危险能力默认关闭 | 未接 GitHub Merge Queue；单用户以配置开关替代流量灰度，未实现内部试用分组放量 |
| 第七关：发现、回滚与事故沉淀 | deploy.py 事务回滚、部署后十分钟复查、失败自动熔断；代码改动必须带 mcp/tests 新增/修改，否则 missing_regression_test；普通失败两次升级，深度失败两次仅停相关范围 | 文件级门禁不能证明测试语义；未建历史事故 PR 的每日 Review Agent Eval 集 |


表中按用户文章的原始七关顺序对照；Gemini 是附加交叉审查，不替换第四关 CI。默认关闭能力不等于已启用。

| 风险 | 判定 | 自动行为 |
| --- | --- | --- |
| 高风险 | 命中 `ops.protected_paths`，含 rename 旧路径 | 升级 codex-deep，严格门禁全部通过后自动合并 |
| 超出自动额度 | 非保护路径，变更行数 > `ops.max_changed_lines` | 升级 codex-deep，拆小后重跑门禁 |
| 低风险 | 非保护路径，≤ `ops.max_changed_lines` | CI、通用审查、安全审查、已启用的 Gemini、回归文件门禁全部通过且 head/base 当前，才可自动合并 |

### 审查配置与历史兼容

新增 findings 的可选 `category` 不改变既有 JSON 外层；旧结果 P1/P2 视为 important、P3 视为 nit。
local 模式使用 version=3 的独立命名审查器凭据（lane 为 general/security/cross），绑定 head、base、提示词、command/model；
旧 local 评论不能冒充安全或 Gemini 审查。github 模式继续读取既有 version=1 评论并理解 category。
后续 head 沿已审 head 前进且 base/策略未变时，审查新 diff；未修改路径的已有问题继续阻塞，
改动路径的旧问题交同一轮审查复核。输出可增加 `resolved` ID 列表，只有明确指出新 diff 修复的旧问题才移除；仅省略旧问题不能清除阻塞。正文只展示新问题，机器凭据仍保存未解决问题。
PR 强推改写、base 更新或策略变化会回到完整 diff，不能继承陈旧通过凭据。

`ops.reviewers` 是按名称区分的列表，默认有 `general`、`security` 两个必需的只读 Codex
审查器，以及关闭的 `cross` 占位项。名称唯一；多个审查器可以共用 `cross` lane。
保护路径仍要求 general/security/cross 三类均至少有一个已启用的 required 审查器，不能靠可选 cross 的跳过放行。
每项字段：`name`、`lane`（general/security/cross）、`command`（argv）、`model`、
`model_arg`、`prompt_mode`（arg/dir_arg）、`timeout_minutes`（默认 15）、
`required`（默认 true）、`enabled`（默认 true）。`lane` 选择提示词，`name` 区分回执和日志。

`model` 为空时不追加模型参数或覆盖继承的模型环境变量，使用工具默认。
`model_arg: ["-m", "{model}"]` 把模型参数追加到 command；
`model_arg: env:AGY_ASK_MODEL` 或 `env:GROK_ASK_MODEL` 只给子进程设置该变量。
`prompt_mode: arg` 在最后追加提示词；`dir_arg` 先追加私有任务目录再追加提示词。
`command` 首项支持 `~`，其余参数按原样传递，不经过 shell。控制器超时负责终止进程组。
模型必须能输出严格 findings JSON；换模型前自行核对当前账号的可用模型。

`required: false` 的调用失败、超时或非法输出会发布带当前 head/base/策略哈希的
`skipped` 回执，记录异常类型并保留同策略的未解决 important 发现，不自动反复重试。
`required: true` 失败始终阻塞；任何审查器的 important 发现都阻塞，包括可选审查器。
可选跳过的发布结果不明仍阻塞。修改模型、command、参数方式、提示词或配置会失效旧回执，
下一轮重新审查；旧 version=2 local 回执也会重新生成。

换模型只需 `job-agent settings set ops.reviewers ...`，不改命令或源码。
此命令替换整个列表，先 `settings show ops.reviewers` 并保留其余条目。例如以下列表保留
默认两个 Codex 审查器，并把 Gemini 从 `gemini-3.8-flash-high` 换为账号已确认可用的 `other-model`：

```sh
job-agent settings show ops.reviewers
job-agent settings set ops.reviewers '[{"name":"general","lane":"general","command":["codex","exec","--skip-git-repo-check","--sandbox","read-only"],"required":true},{"name":"security","lane":"security","command":["codex","exec","--skip-git-repo-check","--sandbox","read-only"],"required":true},{"name":"gemini","lane":"cross","command":["~/.local/bin/agy-ask"],"model":"other-model","model_arg":"env:AGY_ASK_MODEL","prompt_mode":"dir_arg","timeout_minutes":15,"required":true,"enabled":true}]'
# 上一条仅预览；确认后重用相同 JSON，加 --confirm --reason 'change cross-review model'
job-agent settings show ops.reviewers
```

`ops.fixer`、`ops.deep_fixer` 同样支持 `model` 和 `model_arg`，默认模型为空、参数模板
为 `["-m", "{model}"]`，模型不需要写进 command。现有自动修复调用使用 `ops.fixer`；
深度修复调用使用 `ops.deep_fixer`，保留既有 xhigh 推理参数、独立并发和每日预算，不改变升级条件。

旧 `ops.reviewer` 自动读取为 general + security，`login` 转为 `ops.review_login`；
旧 `ops.cross_reviewer` 转为 cross，沿用 dir_arg 与 env:AGY_ASK_MODEL。
`settings show ops` 只显示新格式；读取不改原 YAML。显式 `ops.reviewers` 优先于旧字段，
因此在仍有旧配置的文件上换模型不会被旧字段覆盖。


### 自动熔断

控制器持久保存自动合并的 SHA、PR、时间及部署/复查失败。最近 7×24 小时内任意一个自动合并 PR
部署失败（包括无法确认健康的保守失败）或部署后仍出现对应原因码，就调用与 `settings set` 相同的
受保护写入与配置历史备份，将 `ops.auto_merge` 置 false，写入台账交给 codex-deep，不推 TG。
保留 `auto_fix`，所以后续继续开 Issue/PR，由关联失败 SHA 的 codex-deep 修复执行一次受严格门禁约束的恢复合并；部署和新成功证据验证通过后，控制器经受保护设置流程恢复 auto_merge。恢复失败保持熔断。
写配置遇到 daily 锁或异常时，当前轮也不合并，持久 pending 并在后续轮重试；已触发的 pending 不受七天窗口到期影响。升级前正在验证的部署记录也纳入跟踪。
已处理的失败不会因重启或手动重新启用而重复熔断。超过 7 天的旧失败不触发；同指纹两次失败预算仍保留。

### 数据看板与发布

每次 `ops poll` 结束（包括 disabled 或轮询异常）尝试原子刷新 `$JOB_AGENT_HOME/dashboard.html`；
生成/SSH 失败不会中断原控制循环或覆盖最后成功快照。主内容为求职数据，运维摘要位于页面最下方，
只读既有 ops check/state。可选 `dashboard.publish` 默认关闭，启用后通过 SSH 原子推送单个 HTML。
只提供服务器 HTTPS + basic auth + noindex 的 nginx 片段，不安装本地静态服务，不配置 Tailscale/Funnel。
服务器访问控制与私有目标配置由 codex-deep 审查后执行，详见 [看板说明](dashboard.md)。


## 问题台账与 Codex 深度处理

Codex 每次处理运维问题先运行：

```sh
job-agent ops incidents --owner codex-deep --open
job-agent ops incidents --owner auto-ops --open
job-agent ops incidents --owner user --open
job-agent ops incidents
```

台账保存在既有 schema v7 `ops_state.items`，不需要迁移。每个稳定指纹只有一条，保存首次/最近时间、累计诊断记录数、样例 run_id、负责人、状态、Issue/PR 和全部处理历史。平台问题按平台、原因码、去掉行号的代码位置归并；运维自身问题按阶段和原因归并。计数表示诊断记录频次，可能来自多个来源，不代表独立事故数。自检按每日累计水位去重，重复轮询同一日志不加次数；真实新事件只更新计数和最近时间，不启动第二个处理者。已被最终结果覆盖的 interrupted 占位行不入账。

负责人只有 `auto-ops`、`codex-deep`、`user`。expected 进入 ignored，只计数不开 Issue；actionable 由 auto-ops 排队；未知原因先由 codex-deep 诊断；登录、验证码、风控归 user，首次推一次 user_action，之后只计数。正常过程为 new → assigned → fixing → pr_open → deployed → verifying → resolved，另有 ignored、needs_deep、needs_user；内部 phase 仍保留 worker 预约与不明结果保护。负责人、状态、关联 PR 和失败计数变化进入 history 和事件日志。resolved 后新事件重开原 Issue，保留失败预算；旧事件不重开。

普通修复失败两次、fixer_failed、worker 结果不明、review_failed、部署失败、门禁 ci_not_green / untrusted_or_stale_pr 连续超过一小时、保护路径 PR 均交 codex-deep。Issue 标签为 auto-ops + needs-deep，用户负责的问题使用 needs-user。Issue 标题固定为 `[auto-ops] 平台: 原因码`。修复派发使用本地台账和已有 GitHub Issue。

### 同步到一条已有的 Linear 任务

Linear 评论同步默认关闭。用 Linear 命令菜单里的 **Copy model UUID** 获取已有任务的 UUID，在私人 `config.yaml` 的现有 `ops` 段中加入以下设置。

```yaml
ops:
  enabled: true
  linear:
    enabled: true
    issue_id: "<已有任务的 UUID>"
    mcp_server: linear-personal
```

运维进程使用同一台机器、同一系统用户下的 Codex CLI。先用 `codex mcp list` 确认 `mcp_server` 对应已登录的 Linear MCP。同步通过 Codex App Server 直接调用该连接中的 Linear 工具，凭据由 Codex 管理。它使用临时线程承载 MCP 请求，无需另外提供 API key，也不启动模型回合。Codex 版本需支持实验性 `mcpServer/tool/call`。

每个故障指纹在该任务下对应一条评论，轮询更新负责人、状态、次数、已确认归属的 GitHub Issue/PR 链接，以及部署和验证时间。同步只创建或更新评论。将处理讨论放在评论回复里，状态仍由本地运维流程决定。已经同步过的评论在恢复或复发时沿用原记录。一次最多处理三条，优先选择最久未尝试的故障。首次创建前记录预约并分页找同一指纹。创建结果不明时显示 `create_unconfirmed`，后续只查证该指纹，找到由当前账号发布的评论后继续更新原记录。GitHub 请求失败时，已登记的本地故障仍可同步。通过 `job-agent ops status` 检查 `linear_sync`，并在 Linear 上核对评论。当前配置授权向一条任务写入。切换目标会暂停原任务下已绑定故障的同步，状态变为 `target_mismatch`，恢复原目标后继续更新原评论。

`ops.deep_fixer.command` 是 argv 数组，默认 `codex exec --full-auto -c 'model_reasoning_effort="xhigh"'`，不复用旧会话。自定义命令也必须使用可用的最高推理档。每天最多启动一次、同时最多一个，预约在启动前持久化。任务书包含该指纹全部历史，要求先停下来重想方案、读取此前失败 PR 与审查意见，再决定换方案、改配置或停用对应范围；不得沿失败方向不断打补丁。子进程不合并、不部署、不改生产，仍用临时数据测试。

深度 worker 可以在私有任务目录写 `decision.json`：`{"action":"suspend"}` 只暂停该平台；运维自身故障只关自动修复/合并，不停止其他平台 daily。`{"action":"configure","changes":{...}}` 仅允许 ops.gate.timeout_minutes、ops.reviewer.timeout_minutes（兼容决策键，仅翻译为 general/security 审查器的 timeout_minutes）、ops.deep_fixer.timeout_minutes，经既有配置备份/锁/历史入口应用后复查；其他配置通过代码 PR 提案。不能改变求职方向、付费、绕过登录/风控或代用户发 HR 消息。深度处理失败两次后，暂停相关平台/功能，转 user，仅提醒一次“这个问题系统自己修不好”并附 Issue。结果不明时保留原 worker 预约，允许单个深度会话只读取证；未确认旧进程退出及外部结果前，不能改代码、清预约、终止/重启或重复效果。

保护路径必须有回归测试，并同时通过全量 GitHub CI、local CI（包含 JOB_AGENT_DEPLOY_REHEARSE=1）、当前 head/base 的 Codex 通用、安全与 Gemini 三份审查。Gemini 未配置或不可用时保持阻塞，由 codex-deep 决定修配置、拆分或停用。过大 PR 仍需拆小。部署失败沿用 deploy.py 事务回滚并关 auto_merge；只有关联失败 SHA 的深度修复可尝试一次恢复合并，部署及新成功证据复查通过才恢复开关，不因无新流量宣称修好。

`$JOB_AGENT_HOME/logs/incidents.jsonl` 每行是一个脱敏事件；UTC 按日归档为 incidents.YYYY-MM-DD.jsonl，保留含当天在内 30 天。只输出时间、指纹、原因码、平台、阶段、样例 run_id、代码相对位置与结构化处理摘要；不复制 HR 姓名、正文、完整 URL、密钥或子进程自由文本。数据库保留全部历史；日志是可重建投影，轮询/重启不重复追加同一事件。看板运维区按负责人展示未关闭条目。台账变更、升级和熔断不推 TG；21:30 起的投递漏斗摘要增加“待处理问题：Codex 深度 N 个 / 你 N 个”。
