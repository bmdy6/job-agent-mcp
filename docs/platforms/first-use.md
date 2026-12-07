# 六个平台的首次使用流程

先完成 [Mac 安装与 MCP 接入](../mac-quickstart.md)，然后一次只验收一个平台。下面的能力按公开版运行时声明及已有 Ego Lite 原站检查记录说明；列表、预检、申请、消息、附件是不同结果，不能互相代替。

## 先选平台

| 平台 | 当前可用流程 | 首次使用的停止点 |
| --- | --- | --- |
| BOSS | 登录、岗位采集、完整 JD、未沟通检查、招呼语流程 | 发送前审阅完整文案。成功只证明沟通，不代表 PDF 附件已送达。 |
| 智联 | 登录、采集、JD、申请状态、账号默认招呼语流程 | 核对站内默认文案与预览一致，再申请；申请回执和消息回执分别核验。 |
| 51job | 登录、采集、JD、申请状态、申请后附件流程 | 先核对已上传附件的准确名称。申请成功、指定附件成功分别核验。 |
| 猎聘 | 登录、采集、完整 JD、已投状态识别 | 正式投递仍受 `resume_flow_unverified` 限制。当前抽查的未投详情仅有“聊一聊”；不能把它当“投简历”。 |
| 牛客 | 校招第一页搜索、按城市/关键词过滤、详情与申请预检；投递适配器属实验能力，实时批次保持 hold | 先核对毕业届数、是否官网跳转及默认在线简历；实验投递不能仅靠 enabled 解锁。 |
| 脉脉 | 不登录 App 也可读取公开城市岗位目录和可用详情 | 网页未发现投递/沟通按钮，只提供 App 引导。正式投递受能力限制，不能靠启用配置解除。 |

本轮只读检查实际读到了 BOSS、智联、51job、猎聘、牛客、脉脉的列表。脉脉目录中同时出现过 404 岗位和可正常读取的完整详情，所以目录有卡片不保证每条详情仍可用。单个账号、单页成功也不代表全站或所有账号已验收。

## 采集：每个平台单独开始

在已有 YAML 的 `collect.platforms.<平台>.enabled` 启用所选平台，保留 `engine.platforms.<平台>.enabled: false` 和每日自动化关闭。平台标识分别是 `boss`、`zhilian`、`51job`、`liepin`、`nowcoder`、`maimai`。不要重复添加顶层 `collect:` 或 `engine:`。

1. 登录前五个平台时，按本机 `ego-browser skill` 在既有配置空间中让本人完成登录。脉脉公开目录不要求 App 登录；这个例外只适用于公开采集，不适用于 App 私信或招聘投递。
2. 调 `check_collection(platforms=[所选平台])`。`requested_platforms` 是请求名单，`platforms` 是启用名单，`disabled_platforms` 会列出被省略的平台。`paused_platforms` 才是当前有效暂停；`errors` 标明 `errors_scope: last_collection_attempt`，是历史最近采集错误，不能直接当当前风控。
3. 经本人授权后调 `start_collection(platforms=[所选平台], confirm=true)`，只做一页、小批量测试。`daily_page_limit` 限制列表操作数（牛客一页计两次），列表和详情还共享 `rate` 的每日及每小时操作预算；未单独设置 `rate.daily_limit` 时，它使用 `daily_page_limit`。`details_per_page` 是每页通过筛选、去重后最多访问的详情数，`0` 禁止详情访问；而且同一平台本轮新任务与历史积压共用 `daily_page_limit × details_per_page` 的详情总上限。详情上限不会增加每日/每小时操作额度或跳过访问间隔。
4. 等任务退出后用 `search_jobs(platforms=[所选平台])` 获取精简列表，核对城市、标题与链接；用所选本地 ID 调 `get_job(job_id=实际ID)` 读取完整 JD。若返回的 `jd` 为空，说明本地尚无详情，应先查看采集状态和 `collect.log`，缺 JD 的岗位暂不评分或投递。某些平台会推荐异地、其他毕业届数或不相关职位；不得只看标题包含 AI 就申请。
5. `risk_control` / `unexpected_redirect` 时停止访问，先检查原站。当前暂停仍存在、原站问题已解决且本人授权恢复时，使用项目的 `job-agent resume-platform <平台>` 复核并解除；不删除数据库暂停记录。历史错误但没有有效暂停时，不需要解除。

牛客首次采集用一个关键词、一个城市，保留 `fetch_jd: true`、`details_per_page: 1`。新版 [mac-starter.yaml](../../examples/mac-starter.yaml) 已提供默认关闭的牛客配置：`daily_page_limit: 3`、`rate.hourly_limit: 3`、`rate.interval_seconds: [120, 240]`，可在无既往用量且处于允许时段时完成两次搜索操作和最多一次详情访问。通用源码仍保留每日/每小时各 2 次的保守默认，这是项目配置，不是牛客平台硬限；只写 `nowcoder: {enabled: true}` 会在详情前耗尽额度。已有配置需本人明确选择上述小批量预算，并核对显式 `rate.daily_limit` 等限制，不覆盖原额度，也不靠重复启动补齐详情。

BOSS、智联、51job、猎聘的默认城市映射覆盖苏州、上海、杭州、南京、无锡、合肥、深圳、北京、广州，标准编码与 `config/collect.py` 一致。六个平台的九城搜索 URL 参数均有离线测试，不代表逐城网站实测。其他城市先补充可靠映射，不把未知城市偷偷改成全国。牛客直接传城市名，目前仅覆盖已核验的校招第一页。脉脉直接传城市名，按城市目录分页并在本地过滤关键词，当前页没有命中但仍有下一页时会明确报未完成，不代表全站没有岗位。

## 投递：按平台准备材料

只改已有配置节点，并先保持 `dry_run: true`、`live_send_enabled: false` 检查预览。实际发送前再经本人授权启用真实流程，重新预览并确认整个批次。固定招呼语可关闭 `greetings.generate.enabled`，后续直接编辑自己的私有配置，不需要改公共源码。

- **BOSS：** `greeting_mode: send_message`，填写本人审核的完整招呼语，`attachment_name: ""`。先验证编辑器全文读回，超长不截断。`greeting_max_length` 是本地约束，不是所有账号通用的服务端承诺。
- **智联：** `greeting_mode: platform_default`，填写站内当前默认文案，`attachment_name: ""`。可先调 `sync_default_greeting(platform="zhilian", confirm=false)` 只读比较；只有本人授权修改账号默认文案时才允许 `confirm=true`。新建自定义文案的已验证编辑器上限为 200 UTF-16 单位；历史已保存的长文案不能反推当前编辑器也能创建。长版个人介绍需由本人审阅精简版，不能静默截断。
- **51job：** `greeting_mode: none`、`greeting: ""`，`attachment_name` 填本人原站已上传的唯一准确名称。启用时空文案的 `greeting_max_length` 可设为 1，作为配置哨兵。原站可能在首次申请后才给附件选择；如果申请已确认、附件未确认，保持不明状态并核查，不能再次申请。
- **猎聘：** 保持自动正式投递关闭。可用搜索与历史申请核对；“继续聊”本身不证明已申请。已投标记只有在详情的可见申请区域明确出现时才算正面预检，仍不证明本次发送了指定附件。解除风控暂停不会解除尚未实现的投递能力限制。
- **牛客：** 采集和离线适配器夹具仍可用；投递声明为 `experimental`，实时批次返回 `resume_flow_unverified`，即使 enabled 和 live_send_enabled 均开启也不会访问浏览器或预留投递。只有完成独立验收并更新代码中的能力声明后才能进入实时批次，不增加配置绕过入口。官网跳转、问卷、志愿填写仍不是可自动处理的申请。
- **脉脉：** 当前只用采集和原站链接查看。网页 App 二维码、社区私信、加好友都不是本项目已实现的招聘申请路径。预览会显示能力 hold；不要为了“跑通”而改掉 hold。

发送后用 `delivery_status()` 核对确切岗位；51job / 猎聘还可查 `resume_delivery_status()`。运行中短暂的 `unverified/interrupted` 可能是引擎在首个外部动作前写入的保护状态，应先看任务是否仍在运行。任务结束仍不明时查原站，不自动重投，也不把本地状态手工补成成功。

后台监听遇到共享访问冷却时会让出平台锁，保留上次实际轮询时间，下一轮再检查；不绕过访问间隔。智联默认文案同步会等待保存和设为默认的原站正面回执，再重新加载核对；原站明确拒绝敏感词时直接反馈，不继续刷新、重复保存或自动改稿。51job 申请已确认而指定附件未确认时，保持不明及禁重投，单独报告“原站申请已确认，附件未确认”。

## 声明与适配器契约

`mcp/job_agent/platforms/spec.py` 是内置平台 ID、标签、模块目录、工厂、会话投影和换行策略的声明入口。下表的投递等级由回归测试与声明逐项核对；采集能力独立于投递等级。

| ID | 投递等级 | 采集登录 | 换行 | 保留段落 |
| --- | --- | --- | --- | --- |
| boss | verified | required | shift_enter | yes |
| zhilian | verified | required | reject | yes |
| liepin | blocked | required | reject | no |
| 51job | verified | required | reject | no |
| nowcoder | verified | required | reject | no |
| maimai | experimental | optional | reject | no |

`verified` 只允许进入既有安全检查，不保证投递成功。blocked / experimental 在创建任务空间、平台锁、attempted_at 和发送之前返回能力 hold。dry-run 继续仅接受内置 FakeAdapter、FakePreflight、FakeTaskSpaces；实时组装继续检查注册的精确具体类型，结构化协议不授予发送权限。

`registry` 的旧工厂和三个映射委托声明；仅加载包内代码，不接受 YAML 提供模块路径。新增合成平台的测试修改点是一个 PlatformSpec 声明、一个 adapter/source 模块及其 fixtures；不需修改平台 Literal、中央会话 JS 或 greeting 名单。仅采集平台省略 adapter_class 并设 reply_source=false，不会进入投递工厂。

JobSource 保留 search/detail 基础接口；SearchPageCost 和 SteppedJobSource 表达可选的预算与分步访问契约。FakeSource 的合法缺省是一页一次操作，无额外 yield；多操作真实适配器必须自行声明成本。ReplySource 明确接收 ReplyCursor；DeliveryStore 覆盖引擎实际读取的方法，测试检查签名兼容并防止新增调用逃出协议。平台 pages.py 的历史换行常量暂作兼容出口，由一致性测试防止漂移。
