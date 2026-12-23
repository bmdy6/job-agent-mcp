# 分层评分与定制定稿审批

默认 `tiering.enabled=false`、`tailor.enabled=false`，原投递流程保持原行为。配置示例见 [config.example.yaml](../config.example.yaml)。开启定制可能调用配置的模型；测试必须注入 FakeLLM，不需要浏览器。

```sh
job-agent settings set tiering.enabled true tiering.city_bonuses '{"苏州":25,"上海":10}' --confirm
job-agent settings set tailor.truth_sources.master_resume_path '"$JOB_AGENT_HOME/master.md"' --confirm
job-agent settings set tailor.truth_sources.knowledge_profile_paths '["$JOB_AGENT_HOME/profile.md"]' --confirm
job-agent settings set tailor.enabled true --confirm
job-agent tailor run --job-id 123
job-agent tailor build --preset general --out-dir "$JOB_AGENT_HOME/resumes/out" --name resume
job-agent tailor list
job-agent tailor approve RUN_ID
job-agent tailor deliver --id RUN_ID --database /absolute/path/to/jobs.sqlite3
job-agent tailor deliver --confirm TOKEN --database /absolute/path/to/jobs.sqlite3
job-agent tailor reject RUN_ID --feedback '暂不投递'
```

`settings set` 支持两节的所有字段，仍需沿用命令的预览/`--confirm` 规则。真源和产物路径可配置，但在设置查询、变更预览和审计中隐藏具体值；其他凭据/路径写入限制不变。路径支持 `~` 和 `$JOB_AGENT_HOME`。主简历必填，支持 UTF-8 Markdown/text；知识档案和招呼事实也支持 YAML 的字符串值。没有隐式搜索个人目录、没有默认私人路径。

`load_truth_sources → analyze_jd → tailor_artifacts → critic_grounding → human_review_gate → END`。

Critic 失败返回生成节点，初稿之后最多重写 `max_revisions` 次，仍失败记为 `blocked`；失败产物不能批准。模型通过 `llm.draft_reply` 的命名模型、回退和共享预算调用，不使用 LangChain 链或 agent。LangGraph 本身传递依赖 `langchain-core`；未安装 `langchain` / `langchain-community`。

分层总分等于已有原生 JD 分数（没有则用历史分数）加城市、薪资、外企、双休和 HR 活跃度权重。城市和活跃度多规则命中时各取最高权重，不重复累加；外企仅匹配配置的公司名称/属性关键词，不从 JD 的客户名称推断。薪资完整区间必须落入甜蜜点才能评为 S，面议、日薪、跨越边界、过高/过低均保留 A。`match_points` 给出规则和证据，`score_breakdown` 可直接求和。

daily 在计算投递名额前移出 S 级，定制关闭、缺少真源或模型失败时也不会退回普通直投。A 级在原来的旧/新批次内按 `tier_score` 降序排列，复用原限额、安全检查、平台并发配置与确定性引擎，不强制改变并发数。暂存的 S 级记录在 daily 的 `tailor` 字段，定制完整状态见 CLI。HR 要简历事件由 monitor 在分类后触发，不依赖通知是否开启；`trigger_on_resume_request=false` 可关闭挂钩。只处理回溯窗口内的 inbound 简历请求；同岗位、内容、真源和策略复用已有线程，避免重复调用。

模型只可选择/重排真源事实 ID，不能写入自由发挥的经历、技能或指标。简历包含选定事实的 Markdown 与可打印 HTML，招呼语使用统一称呼策略及平台 UTF-16 字数限制（未知时只做 200 字预览）。隐私筛选会跳过联系方式和凭据等事实行，HTML 转义所有内容。此保守模式可能保留原档案句式，需要人工阅读判断适配程度。

独立的 `$JOB_AGENT_HOME/tailor-state/state.sqlite3` 存储 LangGraph checkpoint 和本地线程索引；`jobs.sqlite3` 保持 schema v7。状态目录、数据库及产物使用私有权限，继承的 LangSmith tracing 显式关闭。流程中断后再次 `run --job-id` 会恢复；等待审批时不重复生成。相同输入的驳回/阻断保持终态，更新真源、岗位或策略后再运行会生成新线程。

审批节点使用持久化 `interrupt()`；`require_human_approval=false` 仍不能绕过本工作流的人工门禁。批准前再次核对真源、策略及产物哈希，产物被修改时需重新生成审核。`approve` 仅将该线程标为 `approved/deliverable`，不会上传简历、写入普通投递队列或自动发送任何消息。驳回持久化反馈且不可批准。已授权的 HR 简历请求通知可附带本地待审摘要；不会添加新的通知渠道。

任意分层（含手动运行及 HR 简历请求触发）的定制批准后用 `tailor deliver --id RUN_ID` 预览，可重复 `--id` 组成独立批次。预览与确认均重新核对策略、真源、产物和 `target.pdf` 哈希，并检查岗位、历史回执、公司冷却及平台能力。PDF 缺失或被修改时拒绝投递。智联须配置 `greeting_mode: send_message` 才可发送定制正文；`none` 平台保持空招呼语。默认 dry-run 必须显式传入独立 `--database`。

预览返回完整正文、PDF 路径及 sha256、不可变 `batch_token` 和精确确认命令；`--confirm TOKEN` 复用标准投递引擎全部安全检查。`--notify` 仅支持真实确认且需通知配置启用。`target.pdf` 始终标为 `manual_upload_required`：此流程不上传定制 PDF，也不把平台申请/沟通回执当作该 PDF 送达。51job 保留原配置附件名，其他支持平台须保持空附件名。

独立状态库的 `tailor_summaries` 保存只读看板投影，`tailor_deliveries` 记录批次、数据库路径和投递状态；关联及原批次均为 pending 时可重新预览并替换关联，旧 token 不再可用；已确认、已尝试和已投递线程不能重复预览。`tailor list` 可检查关联。普通 daily 排除 S 级及已有定制批次绑定的岗位。跨库中断时保守保留关联，不自动重试；未知结果须先人工核验原站。
