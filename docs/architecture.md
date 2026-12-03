# 架构总览

基线：`main` / `0be2d0f`。源码根目录为 `mcp/job_agent/`。
[English reference](en/architecture.md) · [配置示例](../config.example.yaml) · [工具参考](usage.md)

## 核心设计原则（第一性原理）

- **确定性执行**：采集、硬过滤、排序、投递和回复监听由 Python 状态机执行。
  后台跑批无需 AI、模型 API Key 或交互 Agent 常驻；真实网页仍需登录与授权。
  付费评分、生成和分类是可选能力，不是基础流水线的必要依赖。
- **标准接口**：`server.py` 暴露 stdio MCP，任意兼容 Agent 可复用同一服务；CLI 与每日任务也复用它。
  MCP 是工具入口，不是另一套自主 Agent，也不维护第二份业务状态。
- **单一代码真源**：实现位于 `job_agent` 包；部署安装已提交、锁定依赖的非 editable 快照。
  正式启动入口统一指向 `~/.job-agent/runtime/current`，升级和回滚切换运行时，避免多份脚本漂移。
- **单一状态真源**：业务状态统一落 SQLite；配置、日志、锁文件仍可独立存在。
- **平台隔离**：独立 `platform_lock`、按平台计量的限速器、`platform_pauses` 与本轮 `blocked` 集合。
  单平台登录、风控或适配异常只暂停该平台，其余平台继续。
  临时 `risk_control` / `unexpected_redirect` 暂停使用半开自动恢复熔断器，首次冷却 2 小时。
  daily 在采集前仅对已启用且到期的平台加锁，在临时空间执行一次只读会话探测。
  健康时以 CAS 恢复；失败按 4 小时 → 8 小时 → 24 小时退避，之后封顶 24 小时。
  冷却期不操作浏览器，绝不绕过 CAPTCHA 或 WAF；退避复用现有状态表，无需迁移。
  共享任务空间不可用、全局停止等基础设施故障仍可结束整轮，不能误归为单平台故障。

## 五层职责图

以下为职责分层；SQLite 是横向共享状态，并非浏览器的下游。

```text
Agent / CLI / launchd
          |
+-----------------------------------------------------------------+
| service/                                                        |
| daily.py 编排 | delivery_report.py 摘要 | MCP 工具服务             |
+-----------------------------------------------------------------+
          |
+-----------------------------------------------------------------+
| engine/ + collect/ + monitor/                                    |
| 队列状态机 | 有界分页与详情采集 | 回复增量监听 | 限速与风控暂停     |
+-----------------------------------------------------------------+
          |
+-----------------------------------------------------------------+
| browser/ + platforms/                                           |
| Ego Lite CLI | humanize.js 贝塞尔拟人轨迹 | 各站薄适配器         |
+-----------------------------------------------------------------+

上述服务与执行模块共享：
+-----------------------------------------------------------------+
| domain/：纯函数业务规则                                          |
| eligibility.py：正向门禁、薪资解析、城市优先级                    |
+-----------------------------------------------------------------+
+-----------------------------------------------------------------+
| store/：SQLite 唯一业务状态真源                                  |
| jobs / delivery_queue / deliveries / runs                        |
| platform_pauses / collection_cursors                            |
+-----------------------------------------------------------------+
```

- `server.py` 注册工具，`service/` 处理预览、确认、依赖构造和汇总。
- `engine/` 负责执行顺序、回执决策、冷却与重试；不包含站点选择器。
- `collect/` 按关键词、城市、页数和日额度采集，保存游标；不强制 AI 打分。
- `monitor/` 拉取增量、去重并发通知；回复发送另受授权控制。
- `platforms/<name>/` 放申请、采集、回复适配，`pages.py` 放选择器和解析。
- `browser/ego.py` 调用 Ego Lite 的 `ego-browser nodejs`，不直连普通 CDP 地址；
  `humanize.js` 提供贝塞尔输入轨迹，不绕过验证码。
- `domain/` 不做浏览器或数据库 I/O；`store/` 集中 SQL、事务与迁移。

## 状态与执行路径

| 表 | 契约 |
| --- | --- |
| `jobs` | 岗位身份与 JD，按 `(platform, platform_job_id)` 去重 |
| `delivery_queue` | 岗位当前状态、原因和所属批次 |
| `deliveries` | 追加式尝试、申请与副效应证据，保留不明结果 |
| `runs` | daily、monitor、worker 的运行快照与进度 |
| `platform_pauses` | 平台风控暂停，跨进程、重启后仍生效 |
| `collection_cursors` | 采集续跑分页位置，避免每轮无界重扫 |

此外，`batches` 冻结预览，`approvals` 保存一次性令牌，`notifications` 保存通知意图与回执。
投递结果、队列更新和汇总通知意图同事务提交；网络通知在事务外发送。
通知远端收件与本地回执提交之间仍有崩溃重复窗口，不承诺端到端 exactly-once。

```text
collect -> 共享门禁 -> jobs -> daily 候选复核与排序
preview -> 本人确认 -> confirmed batch -> delivery_queue
        -> 平台预检 / 限速 / 新鲜度检查
        -> 先持久化不明标记 -> 原站动作 -> 回执 -> 最终状态
monitor -> 平台增量 -> replies 去重 -> notifications -> 渠道回执
```

## 关键架构契约（防回归）

### 双端正向门禁

采集的 `collect/filters.py` 与每日投递候选的 `store/daily.py` 共用 `domain/eligibility.py`。
已入库岗位也必须复核，不能因为旧数据绕过当前规则。

- `title_include` 正向匹配与 `title_exclude` 排除同时生效；空 include 表示不限制。
- Python 后端标题可结合 JD 中与已配置规则对应的 AI 证据匹配，不是任意 JD 命中即通过。
- `salary_min_k` 比较可解析月薪下界；面议或未知薪资放行，设置薪资门槛时排除日薪、时薪。
- `city_priority` 是排序偏好，不是城市硬过滤；匹配任一优先城市归入同一优先组。
- 配置均来自 `config.yaml`：采集用 `collect.filters`，投递用 `engine`；两端值需保持策略一致。
  城市排序由 `engine/job_ranking.py` 调用共享函数，再按活跃度、经验、已有分数等排序。

这里的投递复核发生在每日候选选择，并非所有显式确认批次都有额外的出队硬过滤。

### 主副效应解耦与有界重试

`engine/queue.py` 以主申请回执决定是否已完成申请，附件和招呼语保留独立证据。

- 主申请已确认：`application_confirmed_greeting_unknown` 或
  `application_confirmed_attachment_unknown` 均落终态 `sent`。
  不得退回 `unverified` 触发整个平台熔断，也不得为补副效应自动重申。
- 主申请本身不明：保持 `unverified`，禁止自动重投；停止范围受 `stop_on_unverified` 控制。
- `precheck_error`：两次持久化的动作前失败即耗尽，即首次加一次自动重试。
- `freshness_unknown`：同样两次记录封顶；未能读取旧岗位状态时不发送。
- `store/daily.py` 在候选选择和重新绑定时检查耗尽状态；daily 不再把耗尽项视作待续跑。
  计数来自 `deliveries`，进程重启不清零，避免毒丸导致无限 deferred。

### 统一招呼语单一真源

`engine.default_greeting` 为全文，`engine.short_greeting` 用于平台长度不足时的配置回退。
配置模型将默认文案解析到各平台；显式平台 `greeting` 可覆盖，`greeting_mode: none` 不发送。
`prepend_hr_name` 仅在 `send_message` 且有正文时调用 `apply_hr_salutation`，零 AI 动态加称呼。
平台换行和段落规则由 `platforms/greeting.py` 与能力声明统一处理，不能在各适配器复制模板。

### 监控卫生

`monitor/runtime.py` 用 `monitor-run.lock` 保证单 daemon；启动生成稳定的 `monitor:<uuid>`。
轮询只更新该 `run_id` 的快照，退出落停止时间，不能每轮插入一个未结束的 daemon 行。
轮询诊断编号与 daemon 编号分开，不能把两种生命周期混为一谈。
已全部 `sent` 的旧通知遇到历史分组或目标无法验证时跳过，不反复计为失败；
待发、失败分片仍需验证，不能借历史兼容放宽新通知证明。

## 多平台扩展与准入

以 `platforms/spec.py::SPECS` 为准；成熟度不等于当前登录、配额和附件已经就绪。

| 平台 | delivery_maturity | 投递边界 |
| --- | --- | --- |
| BOSS / 智联 / 51job / 牛客 | `verified` | 分别核对沟通、申请及适用的附件证据 |
| 猎聘 | `blocked` | 简历流程未验收，禁止绕过 |
| 脉脉 | `experimental` | 公开采集可用；正式简历投递仍受能力门禁限制 |

新增平台以 `platforms/<name>/` 薄适配器为主，实现 `JobSource`、申请和适用的 `ReplySource`。
同时在 `SPECS` 声明能力，由 `registry.py` 构造可信内置类；不是仅放目录即可动态加载插件。
复用共享门禁、限速、暂停、回执与存储，不为新站复制引擎或建第二套状态库。
先通过独立解析夹具、协议和注册表测试，再核验原站申请、附件、登录与风控边界；
证据齐全后才将成熟度升为 `verified`，不能靠 `enabled: true` 跳过验收。
