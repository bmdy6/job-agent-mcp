# 投前预检与副作用说明

## 智联默认招呼语同步

`sync_default_greeting(platform="zhilian", confirm=false)` 只读比较原站设置与完整配置文案，不写设置、不发消息。在原有 `current`、`desired`、`different`、`changed`、`verified` 字段之外，返回：

| plan | executable | 含义 |
| --- | --- | --- |
| unchanged | true | 当前默认已是同一完整文案，无需写入 |
| reuse | true | 列表中唯一命中，确认后仅切换默认项 |
| create | true | 未命中，文案符合当前已观察的新建编辑器长度限制 |
| blocked | false | 空文案、重复命中，或新建文案超过200 UTF-16单位；查看 `reason` |

`reason` 分别为 `empty_greeting`、`ambiguous_match`、`editor_length_exceeded`；可执行时为空。200单位限制仅针对已观察的新建编辑器，emoji可能占两个单位；已有长文案可以唯一复用，不会截断或改写。`verified` 保留原意，仅表示当前默认文案相等，不代表未来写入一定成功；即使当前默认相等，重复命中仍不可执行。确认时会重新读取并判断，原站敏感内容拒绝、登录/风控和保存结果未知仍会停止，不自动重试。

## 51job申请与指定附件

底层投递预览返回 `delivery_notices["51job"]`，MCP `preview_greetings` 在相应 item 中返回同一 `delivery_notice`，包含本次准确配置的附件名称。应将说明和完整预览一起展示，再等待本人明确确认发送。

当前流程首个申请点击可能已提交在线简历申请，之后才尝试选择并发送指定附件。因此即使在线申请已确认，指定附件仍可能没有成功回执；仅取得指定附件成功回执才计完整成功。申请与附件分别报告，结果未知不重投。无附件配置时仍由原有 `resume_attachment_required` 保护阻止正式投递。

本次说明不新增仅在线简历投递模式，不降低指定附件要求，也不解决原站缺少附件弹窗的未知原因。离线测试覆盖说明和既有部分回执分支；原站新岗位完整流程仍需本人另行确认后验收。
