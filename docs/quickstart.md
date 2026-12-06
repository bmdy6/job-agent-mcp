[English](en/quickstart.md)

# 快速上手：本地岗位库与 MCP

Linux 支持本地 CLI/MCP 和离线数据；WSL 尚未验证，原生 Windows 不支持（依赖
POSIX 锁）。真实采集、投递和原站监听需要 macOS 与已启动的 [Ego Lite](https://lite.ego.app/)。
本教程停在这一步之前。核心安装不会启动后台服务；macOS 后台部署需要完整 Git
仓库及单独审查的[部署流程](deploy.md)。

## 1. 选择能力与平台

先跑本地查询，不需要简历、登录、模型密钥或通知渠道。评分需要单独授权付费；
采集、投递、监听和通知分别配置、分别授权。

| 平台 ID | 投递等级 | 成功回执的含义 |
| --- | --- | --- |
| `boss` | verified | 沟通回执，不证明简历送达 |
| `zhilian` | verified | 申请与消息、附件的证据分别核验 |
| `51job` | verified | 申请后指定附件回执已确认，未发招呼语 |
| `liepin` | blocked | 正式简历流程未验证，开启配置不能绕过阻断 |
| `nowcoder` | verified | 默认在线简历申请，须确认正式投递回执；无招呼语 |
| `maimai` | experimental | 仅公开采集，网页投递转交 App |

这是项目能力等级，不是平台官方认可或实时可用保证。结果不明就保留不明，不自动重投。

## 2. 安装与合成演示

前置依赖：Git、Python 3.10+ 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。
第 4 步另需安装 Codex 或 Claude Code 中的一个；演示不需要客户端。

```sh
git clone https://github.com/bmdy6/job-agent-mcp.git
cd job-agent-mcp
uv sync --project mcp --frozen
```

后续命令均在仓库根目录、同一个 shell 执行。

<!-- ci-quickstart -->
```sh
uv run --project mcp --frozen python examples/offline-demo.py
```

预期：`saved_jobs: 1`、`Local dashboard ready: true`。脚本总会新建独立临时目录，
即使已设置 JOB_AGENT_HOME 也不使用它。输出的 HTML 路径有可查询的合成数据，不是真实申请。

## 3. 初始化独立数据目录

<!-- ci-quickstart -->
```sh
export JOB_AGENT_HOME="$(mktemp -d)"
uv run --project mcp --frozen job-agent init
uv run --project mcp --frozen job-agent doctor
```

本轮保留这个目录供客户端使用。这是可丢弃的空安装；以后手动长期使用时，改选新的空持久目录，
不用 `mktemp`。已有非空目录只检查，不修复或覆盖。初始化生成私有配置、空 `jobs.sqlite3`、
启动器和客户端配置。`capabilities.local_query.ready` 应为 true，其他能力可阻塞；
旧汇总字段 `ok: false` 不表示本地安装失败。

## 4. 注册一个客户端

<!-- ci-quickstart -->
```sh
uv run --project mcp --frozen python - <<'PYCLIENT'
import json, os
from pathlib import Path
home = Path(os.environ['JOB_AGENT_HOME'])
print((home / 'CLIENTS.md').read_text())
print(json.dumps(json.loads((home / 'mcp-clients.json').read_text()), indent=2))
PYCLIENT
```

只选一个生成对象。Codex：把它的 `command`、`args` 放进 Codex `config.toml` 的
`[mcp_servers.job-agent]`。Claude Code：把 Claude 对象放进项目 `.mcp.json` 的
`mcpServers.job-agent`，提示时批准这个本地服务器。保留原有其他服务器。重启客户端，
确认工具列表出现 job-agent。不要提交这些绝对私有路径。生成的解释器和启动器绑定本次
安装，移动或升级后需重新检查。客户端参数里不放 API 密钥。

## 5. 按能力检查，然后停下

在客户端调用 `setup_check()`、`search_jobs(query="Agent")`、`funnel_stats()`。
预期：本地查询就绪，岗位为零、投递和回复均为零。演示岗位在另一目录。
默认诊断只查本地，不登录或打开平台页面。看每项能力的 `missing` 和 `next_step`，
不要求所有可选检查都变绿。

可选的离线采集演练：

<!-- ci-quickstart -->
```sh
uv run --project mcp --frozen job-agent collect --once --dry-run --platform boss
```

它使用 FakeBrowser/FakeSource，写入 `collect-dry-run.sqlite3`。初始化的
`jobs.sqlite3` 仍为空，可通过 MCP 查询确认。因此三种结果都正常：演示目录有一条
合成岗位，初始化目录无岗位，dry-run 用专库。它们都不证明真实申请或登录成功。

**在真实采集前停下。** 下一步由本人安装并打开 Ego，在私有配置设置采集关键词、城市，
明确开启一个采集平台。保持投递、daily 和通知关闭。获得授权并等待该平台自动化空闲后，
用 `job-agent doctor --live-probe --platform boss`（或
`setup_check(live_probe=true, platforms=["boss"])`）检查临时原站页面。
登录、扫码/短信、验证码、风控及账号切换交本人，不绕过或自动重试。预检通过不等于发送授权。

## 导航

- 上手：本页、[更多离线示例](offline.md)。
- 概念：[架构与安全边界](architecture.md)。
- 参考：[工具与评分](usage.md)、[完整配置](../config.example.yaml)、
  [初始化细节（英文）](local-init.md)。
- 运维：[监听](monitor-live/README.md)、[部署与回滚](deploy.md)。
- 历史排障：[51job 调查](51job-apply-button-diagnosis.md) 是当时的案例，
  不是安装前置步骤或当前支持承诺。
