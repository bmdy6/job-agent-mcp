# 统一部署

[English](en/deploy.md)

新用户先完成 [Mac 安装教程](mac-quickstart.md)，本人登录、授权监听并验证单次读取后再部署。原生后台安装目前要求默认 `$HOME/.job-agent`；自定义 `JOB_AGENT_HOME` 仅用于手动运行与注入控制器的隔离演练。首次部署也会启动监听，不是只安装文件；保留 `daily.enabled: false`，每日投递需另行授权。

`scripts/deploy.py` 从指定的已提交版本构建 `~/.job-agent/runtime/<12位提交>/`，包含独立 `.venv`。默认使用本地 `origin/main`，不自动 fetch、pull 或切换主仓库。每日任务和监听共用 `runtime/current`，用原子 rename 切换软链接。需要 Python 3.10+、Git、uv；原生服务控制需要 macOS 用户 launchd。

部署每日任务与监听时，两者必须使用同一套已审查的运行时。本说明描述部署机制；执行部署仍需先审查目标提交与停止其他写入者。

## 生产操作顺序

先停止 MCP/CLI 的写入活动，包括采集、评分和手动投递；部署期间不要重启 job-agent MCP，也不要先 pull 作为 MCP 入口的主仓库。脚本会拒绝活动的 own-tasks，检查 daily、collect、monitor 的运行锁。任意手写 SQLite 脚本或另一份 MCP 不受这些锁约束，须由操作者提前停用。

在审查通过的部署代码目录运行：

```sh
export PATH="$HOME/.local/bin:$PATH"
git fetch origin
uv run --project mcp python scripts/deploy.py --inventory
uv run --project mcp python scripts/deploy.py                       # 默认 origin/main
# 或固定一个已审查提交：uv run --project mcp python scripts/deploy.py --revision <full-commit>
```

一次部署依序：

1. 校验现有 plist 的 Label 和 JOB_AGENT_HOME，备份两份 plist、加载状态、config.yaml、daily.yaml 和旧 current 指向。
2. 停监听并等待原 PID 退出，卸载每日 calendar 防止迁移期间触发。
3. 使用 SQLite backup API 备份 jobs.sqlite3（包含 WAL 中已提交记录），备份权限为 0600。
4. 用 git archive 和 `uv sync --frozen --no-editable` 按已提交的 `mcp/uv.lock` 构建新 runtime（环境放在 runtime/.venv，Python 要求由 pyproject 声明）；完整构建后写入 deployment.json，已有不完整目录拒绝复用，留给人工检查。
5. 通过新 runtime 校验现有配置，并用临时数据库、FakeBrowser 和真实轮询器做冒烟，不访问网页、不发通知或投递。
6. 用新 runtime 的 Store 自动迁移实际部署目标的数据库。schema v4 引入自有评分表，v5 引入监听基线与会话摘要表。
7. 原子切换 current，并分别原子写入两份 plist。两项服务停用期间完成切换，失败时恢复整组状态。
8. 重装每日 plist（保留 calendar，增加 RunAtLoad 和 1800 秒周期触发），再启动监听。每日不设置 KeepAlive，也不 kickstart；启动时先检查当日完成标记和活跃时段，部署持有 daily.lock 时不会投递。监听需由新 PID 完成一次新轮询且无失败，默认等待上限 600 秒（可用 `--health-timeout` 修改）。

确认输出 `status: deployed` 和新轮询记录后，Mac 主仓库才可 pull 已部署提交，再恢复 MCP。后台升级和 MCP 重连分别核验：

- `setup_check.deployment`、MCP `status.deployment` 保留安装目标 `commit/schema_version/runtime` 和查询客户端的 `executing_commit`。工作树没有部署清单时 `executing_commit` 为 null，表示无法凭清单确认客户端版本。
- `reply_monitor_status.deployment`（也见 `status.monitor.deployment`）来自后台启动时保存的实际运行记录；查询不会用安装目标覆盖它。没有后台记录时保留原字段并返回 null、`verified: false`。
- `reply_monitor_status.installation_deployment` 是当前安装目标；`client_deployment.executing_commit` 是本次查询客户端的版本线索。两者都不能代替后台实际记录。确认后台 PID 正在运行、`last_poll_at` 在本次部署后更新，并核对后台 `deployment.executing_commit` 与目标提交一致；停用后的历史记录也会保留，不代表仍在运行。

只重连 MCP 不会升级后台，只部署后台也不会让已运行的 MCP 自动重载代码。分别完成上述核对，不用一次工具能调用成功替代版本核验。

源码方式注册的 MCP 没有部署清单时，按以下步骤核验查询客户端：

1. 在正在使用的客户端所属环境查看注册项；以下只读取配置，不重启服务（选择对应客户端）：

   ```sh
   codex mcp get job-agent
   # Claude Code 用户改用：claude mcp get job-agent
   ```

   核对命令、参数中的 `--project` 绝对路径、启动包装器路径和 `JOB_AGENT_HOME`。必须是该客户端实际生效的注册项；不要用另一个客户端的注册项替代。若通过包装器启动，继续核对包装器实际导入的项目。只在本机查看配置，不把其中的环境变量值贴进公开日志。
2. 将下面路径替换为注册项中的实际 `--project` 路径，确认所属仓库和完整提交与已审查目标一致。若路径不符，先按 [Mac 安装教程](mac-quickstart.md) 修正该客户端注册项；不要只更新另一份检出目录。

   ```sh
   git -C "/absolute/path/to/job-agent/mcp" rev-parse --show-toplevel
   git -C "/absolute/path/to/job-agent/mcp" rev-parse HEAD
   git -C "/absolute/path/to/job-agent/mcp" status --short
   ```

   未提交源码改动也会影响执行内容；`HEAD` 相同但工作树有改动时，不能声称运行的是原样已审查提交。
3. 使用当前客户端的 MCP 重连/重启入口；若没有该入口，结束并重新启动当前 CLI 会话。在新连接中调用 `setup_check()` 和 `status()`。只处理自己的当前客户端会话，不使用全局 `pkill` 或停止其他客户端、后台监听来“刷新 MCP”。
4. 从该客户端的启动日志或进程信息确认这是重连后的新 MCP 子进程，关联实际启动命令、项目路径、PID 和启动时间。macOS 可对已确认属于当前客户端的 MCP PID 做只读检查：

   ```sh
   ps -p "<MCP_PID>" -o pid=,ppid=,lstart=,command=
   ```

   `reply_monitor_status.pid` 属于后台监听，不是 MCP PID。源码模式的 `executing_commit` 仍可能为 null；没有新进程及其启动路径证据时，只能确认磁盘源码和重连操作，不能仅凭 Git HEAD、工具可调用、安装目标 `commit`（有的界面称 installed commit）声称客户端已加载目标版本。保留这一未核实项，后台版本仍按前述后台记录单独核对。

`service.deployment.status()` 提供共享部署状态接口；TG 指令入口应复用它。TG 指令的真实收发仍需在自己的通知环境中独立验收。

部署事务在备份和停服务前获取 daily 锁，并一直持有至事务完成。daily 运行中时，CLI 返回退出码 75 和原因 `daily_busy`；运维控制器保留已合并的 SHA，在后续轮询重试。

## 每日任务与凭据

不改 config.yaml、daily.yaml、daily.enabled、投递额度或任何密钥文件。已有 calendar、环境变量及每日任务临时 cap 参数会保留；首次安装才从合并配置读 hour/minute。不会因为重新部署开启每日任务。calendar 到达既定时间后仍按原有授权配置执行。

监听启动器 `monitor-launch.py` 默认读取已配置的 token 环境变量；可通过 `JOB_AGENT_LOCAL_KEYS_FILE` 显式指定可选的本地密钥文件，环境变量优先。每日任务可使用 `daily-launch.py` 的私有 `daily.env.json`。部署本身不读取 vault 或输出凭据。启动器、Ego Lite 页面、平台登录和 TG 凭据须在自己的部署环境独立验收。

监听和心跳启动器也复用通知模块的私有 `daily.env.json` 解析：进程环境 → 权限为 0600 的私有文件 → 可选旧密钥文件。私有文件存在但格式或权限错误时停止，不以 vault 回退掩盖配置错误。只把已配置 Telegram 通道需要的 token 传给监听子进程，不加载文件里的其他凭据。每日启动器会加载该文件的全部环境值，评分由启动后的进程环境取得 key。

旧 install-daily.py/install-monitor.py 的可执行安装入口已停用，会提示改用 deploy.py；仅保留被既有测试使用的 plist/bootstrap 辅助函数。旧 watch 仍安装时，统一脚本会在停服务前拒绝执行，需要明确退役旧服务。

## 回滚

```sh
uv run --project mcp python scripts/deploy.py --rollback
```

恢复上一次部署前的 current、两份 plist、加载状态。schema 相同则保留部署后新增的数据库记录。可以连续回滚，撤销后的部署从活动历史移除；回滚本身也保留安全备份。脚本不删除任何运行快照。

v4 → v3（或第一次安装 → 无数据库）需要显式恢复数据库：

```sh
uv run --project mcp python scripts/deploy.py --rollback --restore-database
```

先停服务，保存回滚前最新数据库到输出的 safety_backup，再恢复部署前的备份及服务。**恢复数据库会撤销备份之后的记录，也会撤销相应的投递去重/暂停状态**；操作者需先核对新增投递与风险暂停记录，避免旧定时器恢复后重复处理。新版数据仍保存在安全备份，脚本不尝试把 v4 数据逆迁移回 v3，也不自动合并。

正常异常（构建、冒烟、迁移、plist、bootstrap、健康检查、Ctrl-C）会尝试停止新服务、归档失败时数据库并恢复部署前状态。恢复本身失败会报错并保留备份，不声称完成。SIGKILL、断电等不能执行 Python 恢复流程；需先停全部写入者和两项服务，检查 `deployments/<id>/before.json`、数据库备份、plist 与 current 后人工恢复，不能盲目重复部署。备份目录位于 JOB_AGENT_HOME/deployments/，不自动清理。

## 快照清理

```sh
uv run --project mcp python scripts/deploy.py --inventory
```

此命令只读，不调用 launchctl、不创建目录、不删除文件。输出每个目录、完整提交线索、所有 plist 引用、current、保留理由。保留最近三个版本、被引用快照、最近回滚所需快照以及身份不明目录。老快照只按目录名解析 Git 哈希，内容未逐文件核验。`candidate` 仅为人工清理候选，实际删除须另行确认。

旧快照的单次盘点文档已移除；重新运行 inventory 获取现状。

## 隔离演练与全量测试

```sh
cd mcp
PATH=$HOME/.local/bin:$PATH JOB_AGENT_DEPLOY_REHEARSE=1 \
  uv run python -m unittest discover -s tests -v
```

测试创建临时 JOB_AGENT_HOME 和 LaunchAgent 目录，把 LocalLaunchd 注入 Deployer。它不调用 launchctl：每日只注册内存状态，监听启动真实独立 Python 子进程、原有 monitor.runtime 循环和 FakeBrowser；采集源为空、通知关闭，不读取 vault。

演练实际归档/安装历史 v3 和当前 v4 提交，迁移、切换、观察不同 PID 的新轮询，拒绝无显式数据库恢复的跨 schema 回滚，再回滚并验证新轮询。没有设置 opt-in 时跳过这项较重测试，其余部署事务测试仍执行。可设置 `JOB_AGENT_REHEARSAL_DIR=/tmp/<new-directory>` 保留完整回执；`JOB_AGENT_DEPLOY_REVISION=<commit>` 固定 v4 演练版本。新建目录必须不存在，测试不会复用或覆盖已有演练。

Deployer 的 home、agents、launchd 可注入；自定义路径若没有注入控制器会被拒绝，以免临时 plist 意外操作生产服务标签。原生 launchd 的 bootout/PID 等待、bootstrap 重试和新鲜轮询条件另有合成测试；真实 macOS bootstrap 与真实网站轮询保留给生产部署验收。


## 临时脚本收口

生产目录中的四个临时脚本仅列为归档候选，由 Claude 审核后移动，不由本次代码执行：

| 原脚本 | 实际作用 | 替代方式 |
| --- | --- | --- |
| wk.sh | 拉取版本、停止 daily、部署、手工覆盖周末额度配置后再次启动 | fetch 后用 deploy.py；额度通过 settings set engine.weekend_daily_limit 修改 |
| dep.sh | 拉取版本、手工停止/启动 daily、执行 deploy.py | 直接使用统一部署事务；不再额外 kill/kickstart |
| night-deploy.sh | 轮询 daily 运行状态，部署并记录结果 | deploy.py --wait-idle 7200 --health-timeout 900；超时退出，不停止 daily |
| apply-smallco.sh | 覆盖整份暂存配置，手改 daily-last-run 状态，再启动 daily | 需要保留的业务字段使用 settings set；不提供手改状态标记的入口 |

```sh
# 由部署负责人审查目标提交后执行；本任务不执行
uv run --project mcp python scripts/deploy.py --revision origin/main --wait-idle 7200 --health-timeout 900
```

`--wait-idle` 是有上限的只读 daily.lock 等待，不创建锁、不发信号。它是部署前的辅助等待，随后仍按原事务获取全部必要锁；等待结束与正式取锁之间若出现新的任务，部署按原有行为拒绝并恢复服务状态。配置管理和目录盘点见 [settings.md](settings.md)。独立 heartbeat 安装器仅管理附加心跳服务，不构建或切换运行快照。

活跃时段外的定时进程会等待，不持有 daily.lock，也不覆盖上次业务运行记录，进入时段后恢复正常锁归属；部署后的正常性须结合内核 flock 与实际业务状态核验。
