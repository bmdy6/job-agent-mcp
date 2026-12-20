# 自研 HR 回复监听（第 1 轮）

监听通过 Ego Lite 按名字复用 `job-agent 监听`，与投递、采集空间分离。只读取已有会话，不发 HR 消息、简历或申请。统一配置 `engine.monitor`：

```yaml
engine:
  monitor:
    task_space_name: job-agent 监听
    allowed_hours: ['09:00', '21:00']
    interval_minutes: 5
    interval_schedule: []
    # 例如 [{allowed_hours: ['21:00', '08:00'], interval_minutes: 15}]
    notify: {interview: true, resume_request: true, reply: true, rejection: true}
    platform_overrides: {}
    # 例如 {liepin: {backfill_hours: 24, notify: {rejection: false}}}
    backfill_hours: 48
    failure_threshold: 3
    platforms: [boss, zhilian, liepin, "51job"]
```

默认首次通知时补推最近 48 小时。`monitor-policy.json` 保存首次激活时间与固定 cutoff；重启、断网重试仍用同一个窗口，不因重启丢失未成功推送的回复。更早或时间不明的回复仍留在库中，不推。修改 `backfill_hours` 会以同一激活时间重新计算该平台通知窗口，不删除已有回执；扩大窗口仅能补推已存储或原站当前加载的消息，不承诺全历史。

### 独立监听策略

`allowed_hours` 仅管监听，默认仍是 09:00–21:00，支持跨午夜，结束时间可写 `24:00`；投递与采集策略不变。时段沿用平台 `rate.timezone`，分时轮询规则使用 `engine.timezone`。`platforms` 是监听白名单，`platform_overrides.<平台>.enabled: false` 可单独关闭平台；其余覆盖字段为 `allowed_hours`、`interval_minutes`、`interval_schedule`、`failure_threshold`、`backfill_hours`、`notify`。未配置字段继承全局，`notify` 按类型合并，分时规则列表整体替换；分时规则首个匹配生效，否则使用 `interval_minutes`。

后台每分钟检查一次各平台的到期时间，平台上次尝试时间写入既有状态文件，重启沿用。`monitor --once` 是显式手动抓取，跳过轮询间隔检查，仍遵守平台锁、暂停和原有频率策略。所有设置均可通过通用设置入口修改，预览不写入，`--confirm` / `confirm=true` 才备份、写入并回读。后台进程启动时加载配置，修改后需由运维重启监听进程生效。

```sh
job-agent settings show engine.monitor
job-agent settings set engine.monitor.allowed_hours '["08:00","24:00"]'
job-agent settings set engine.monitor.platform_overrides.liepin.notify.rejection false --confirm
# 原有 job-agent config 命令保持可用。
```

MCP：`update_settings(changes={"engine.monitor.platform_overrides.liepin.interval_minutes": 15}, confirm=false)` 先预览，同一参数加 `confirm=true` 才应用。四类通知开关分别为 `interview`（面试）、`resume_request`（要简历）、`reply`（普通回复，包括问题）、`rejection`（不合适）。关闭类型只暂停该类型推送，回复仍入库，重新开启时受回填窗口与去重回执控制。51job 的“邀面试”和“不合适/不匹配”状态也使用对应开关；失败和恢复告警不受回复类型开关影响。

### 会话增量读取

每个平台第一次只把当前已加载列表的会话摘要记入 SQLite（schema v5），即使有未读也不逐个点开。之后只打开未读数大于 0、最后消息 ID/摘要指纹变化，或基线后新增的会话。列表重排不触发读取；读取失败保留旧摘要，回复与成功摘要在同一事务提交，重启仍继续使用原游标。新增会话和未读会话读取已加载消息，源的固定回溯 cutoff 沿用首次建基线时的 `backfill_hours`，通知继续受既有 policy 和回执控制。

BOSS 使用 `uniqueId / lastMsgId / unreadCount / lastTS`。智联列表没有消息 ID，使用 `sessionId` 和发送时间、预览文本、消息类型、发送方类型的 SHA-256 指纹；库中只保存指纹，不保存列表预览正文。猎聘按联系人 ID、最后消息 ID、未读数和最后时间提供摘要；字段不明时停止该平台，不能回退到逐个打开。猎聘学生版当前账号的摘要字段已在独立调试空间核验；生产暂停状态不由本次调试改变。

51job 保留申请状态读取，不新增聊天入口：按岗位、申请日期和状态集合比较，首次仅建基线，之后只返回变化状态；仍需读取完整状态列表来发现变化。`monitor-runtime.json` 的逐平台结果增加 `sessions / selected / baseline`，没有变化时 fetched 为 0。

只有本库已投（delivery.status=sent）的 incoming 回复会推送；输出保留原文、平台、公司、岗位和聊天/岗位链接。共用 `notified.jsonl` 按平台消息 ID、渠道、分段去重，失败下轮从库重试。Telegram 不支持幂等键，传输成功后、回执落盘前进程崩溃仍有很小的重复窗口。

## 安装与控制

从干净的已提交代码运行（分支可临时验收，合并后必须从 main 重装）：

```sh
./scripts/install-monitor.sh --backup-dir /absolute/task/backup
```

安装器先把旧 watch plist、watch.sh、现有 monitor plist 与 config.yaml 备份到带时间戳的私有目录，建立新的不可变 runtime 并验证配置，然后卸载旧 watch、替换配置与 plist、启动新服务。服务名 `com.bmdy6.job-agent-monitor`，开机启动，失败/崩溃后至少 60 秒节流重启。需要本机 `uv`、Python 3 与已登录的 Ego Lite。

凭据默认从已配置的 `bot_token_env` 环境变量读取。可选的本地密钥文件通过 `JOB_AGENT_LOCAL_KEYS_FILE` 显式指定；文件使用嵌套对象、键名对应 `bot_token_env`、值为 `{"value": "..."}` 的格式。环境变量优先；通知关闭时无需文件。密钥只进入子进程环境，不写进仓库/plist/日志。TG chat_id 使用你自己的配置。

```sh
launchctl list | rg 'com.bmdy6.job-agent-(watch|monitor)'
tail -f ~/.job-agent/monitor.log
launchctl kickstart -k gui/$(id -u)/com.bmdy6.job-agent-monitor
# 完全停用（下次开机不启动，直到再次 bootstrap）
launchctl bootout gui/$(id -u)/com.bmdy6.job-agent-monitor
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.bmdy6.job-agent-monitor.plist
```

MCP `start_reply_monitor(confirm=true)` / `stop_reply_monitor()` 控制同一个 launchd 服务，与投递 backend 无关。`reply_monitor_status()`、`briefing`、`status` 的 monitor 字段显示 launchd PID/在线、最后完成抓取时间、逐平台 fetched/added/status。briefing/status 的其他部分读取同一自研服务。

进程锁阻止多个 monitor 实例。登录失效立即告警并暂停该平台，其他平台继续；重新登录后显式重启。连续抓取失败达到阈值后每渠道只告警一次，成功恢复后重置。空间失去控制立即告警、正常退出；`KeepAlive.SuccessfulExit=false` 仅重启错误或崩溃，不会自动抢占用户空间。修复后显式 start/kickstart 恢复。

逐平台结果写 monitor.log，运行状态写 monitor-runtime.json，不记录 HR 正文或凭据。源适配器当前读取已加载消息，不承诺导出完整聊天历史。51job 使用只读申请状态兜底：核对“全部 / 已查阅 / 感兴趣 / 邀面试”，并读取申请行内明确的“不匹配 / 不合适”状态。成功读取且没有 HR 状态时记 `ok`、`detail=无数据`；登录、风控、结构或分页不明仍报错。TG 标注“51job 状态变化，没有正文”，时间是首次观测时间，原站发生时间未知，首次抓取可能是已有状态；不把申请日期当消息时间。按岗位、申请日期、状态去重，同一申请的同一状态仅通知一次，仅关联本库已投岗位。没有接入微信或小程序。

BOSS 读取保留列表明确给出的 `lastMsgId=0`：这是已经建立但没有消息的会话，直接跳过；缺失 ID 仍报结构错误。列表职位名使用当前 `source.title`（兼容 `jobName`），视口外的已加载会话按稳定 ID 滚动后重新定位，不靠数字行号选择。职位已关闭不影响读取已有聊天，也不会因为消息正文提到“职位已关闭”而停止监听。

BOSS 失败日志包含 `stage`、`selector`、`row`、`code` 与错误类型，最新气泡不可用时记录对应跳过原因，正常结束记录 `sessions/empty/missing/fetched`；不记录消息正文、姓名或业务 ID。采集范围仍是本次已加载会话及消息，没有新增全历史或全列表分页。读取继续由 poller 统一预留 `monitor` scope 的频率额度。

### 验证记录（2026-11-26，待完成）

466 项离线测试通过，sdist/wheel 构建通过。工作区 CLI 的真实 BOSS 读取连续两轮均为 `status=ok / fetched=73 / missing=0 / sent=0`，每轮 40 个已加载会话、1 个已知空会话；第二轮新增 0，去重正常。验收使用隔离数据库快照并关闭通知，没有发送 HR 或 TG 消息，也没有部署。

第三轮在登录预检查阶段因采集空间已归用户控制而保护性停止，未访问聊天；尚未满足连续 10 次成功。当前 monitor 的共享登录预检查仍使用采集空间，需用户允许恢复后重新验收。Claude 只读审查请求返回认证 401，未产生审查结论。两项均是 draft PR 的待办，不能按已通过处理；实际 TG 发送也未测试，只通过模拟渠道验证解析、入库、通知与去重。

## Telegram 精简模式

将 `notify.telegram_topics` 设为恰好 `[reply, user_action]` 即可启用。面试、索要简历、问题只发当前需要处理的消息，附时间、公司、岗位和聊天入口，正文最多 120 字。登录与风控等需要本人处理的提示保留。其他主题（含旧运维待办、投递日报和岗位推荐）静默。

BOSS 每个本地自然日首次成功扫描时展开列表，按最新发送方和消息编号核对历史。跨天消息只进一条摘要，最多列 30 条并标出余量，点击有链接的公司行直接打开对应会话，不逐条重放。已回复或发简历后，下一次扫描看到我方为最后发送者就跳过。无法核对、分类未完成或未加载的记录不能据此断定已处理。TG 回执按日期和渠道去重，不代表用户已读。
