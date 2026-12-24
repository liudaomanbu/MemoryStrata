# 多外壳接入：生成普通 stdio MCP 配置

核心仍是同一个本地工作区、Markdown + Git 账本和 MCP 工具；外壳适配只转换连接配置。先从受信的检出构建标准 `memorystrata.pyz`，并按[独立项目试用说明](project-trial.md)准备已审核的普通私有工作区。命令只向标准输出打印配置，不安装宿主、不自动更改任何宿主配置文件。

```sh
python3 -I memorystrata.pyz project connect --home "/path/to/trial-vault" --scope sample --format claude-code
```

| 目标 | `--format` | 输出及使用方式 |
| --- | --- | --- |
| 通用 stdio MCP | `json`（省略选项的默认值） | JSON `mcpServers.memorystrata`，含 `command`、`args`。 |
| Codex | `codex` | TOML `[mcp_servers.memorystrata]`，与原有格式相同。仅合并到本人选定、信任的配置；可选 `hooks` 仍单独使用 `--root`。 |
| Claude Code | `claude-code` | JSON `mcpServers.memorystrata`，含 `type: "stdio"`、`command`、`args`；可用于获准的 `.mcp.json`。参见 [Claude Code MCP](https://code.claude.com/docs/en/mcp)。 |
| Antigravity | `antigravity` | JSON `mcpServers.memorystrata`，含 `command`、`args`，可合并到宿主已选定的 MCP 配置。参见 [Antigravity MCP](https://antigravity.google/docs/mcp/)。 |
| T3 Code | `t3-code` | `mcpServers.memorystrata` 的命令和参数数组；见 [T3 Code 的 Tools 配置](https://github.com/pingdotgg/t3code/blob/main/docs/user/tools.md)。仅在本人批准的本地测试项目范围使用，不要覆盖整个环境设置。 |
| Orca（stablyai/orca） | `orca` | 在选定的本机上，Settings → MCP servers → Custom server 可粘贴 `mcpServers` 块；见 [Orca 官方说明](https://orca.dev/docs/agents/mcp-servers)。复核宿主、工作区和 agent 范围；不要复制到远端或跨工作区共享进程。 |

保留生成的 `command` 与参数数组，不要拼成 shell 字符串，也不要加入变量占位符。Claude Code、Antigravity、T3 Code 和 Orca 都拒绝可能被宿主当作变量展开的 `${` 字样。生成器沿用 `project connect` 的普通私有低风险准入、作用域、路径及可执行程序校验，不会生成 `admin`、`console` 等管理员命令或单独授予权限。「只生成配置」不是「普通 MCP 工具只读」：获准工具仍可发起候选与写入本任务交接，但候选不等于正式事实，不能绕过原有控制面。

## 独立验证什么

```sh
python3 -I tools/accept_cross_harness.py
```

验收自动在临时目录标准构建便携包，启动两个分别从 Claude Code 和 Antigravity 形状的配置取参的独立 [stdio MCP](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) 进程。它们使用同一合成 Git 账本，逐一检查人工采信、读回后用本会话 `memory_check` 核验、五字段交接与按版本接续、待核变更拒绝旧值、旧会话撤销后仍被拒绝，以及任务结束清理交接但保留持久历史。验收不输入外部目录、不读现用工作区，不连网络或调用模型。

新增的 `t3-code` 和 `orca` 在 `tests/test_harness_extensions.py` 分别从标准便携包实际生成，并按各自打印的参数启动独立 stdio 进程，核对普通工具集和合成读取。配置 JSON 的外形相同，不代表宿主的安装位置、导入 UI、对哪些 agent 生效或信任流程相同。这里不启用 OAuth、网络代理或远程工作区；对应宿主不会由生成器启动。

**这不是实际 T3 Code、Orca、Claude Code、Antigravity 或 Codex 宿主实测。** 宿主版本、放置配置的位置和信任提示、标准界面、压缩后重验及真实项目接续必须分别验证，不能用合成协议通过代替。接棒会话始终独立取证；此前的许可不能沿用。

## 统一任务交接和压缩后重新装载（普通低风险工作区）

这些短命入口复用既有 Client 协议；仍只在原获准作用域内使用。两个一次性命令仅支持单个普通密级（public 或 private）分区、普通 profile 的工作区。任意混合分区（包括 public + private）、受保护分区或高密 profile 均拒绝；新进程不能承接旧会话的污点，不可降级绕过有状态 broker。长期 JSONL/MCP 会话继续复用其本会话的 `memory_refresh`，不重新授权或转让句柄。所有配置格式一致拒绝变量占位符（如 `${...}`）。

```sh
python3 -I memorystrata.pyz project handoff --home "/path/to/trial-vault" --scope sample --level private --task sample-task
python3 -I memorystrata.pyz project revalidate --home "/path/to/trial-vault" --scope sample --day 2030-02-01 --task sample-task
```

- `handoff` 默认读取指定施工任务的断点。显式 `--write` 才从标准输入读取 JSON 五字段对象（`goal / next / ruled_out / constraints / pointers`）；首次写入无旧版本时可省略 `--previous`，替换须带上刚读回的旧版本。旧版本拒绝，未知或终结任务拒绝。工作记忆不是已确认事实，写入不自动推进或终结任务。
- `revalidate --day ... [--task ...]` 在新获准连接内加载获准导航，同一连接重新校验本次版本，成功返回 `reloaded` 并附本次切片；显式指定任务时只加载该任务的任务路标（五字段断点另用 handoff 读取），不退回别的任务。异常/待核只返状态。导航并非采信凭条，真正使用具体事实仍须按现有读/核接口处理。
- `revalidate --day ... --snapshot ...` 只尝试核验输入句柄，不静默换成重新装载；旧进程的句柄不属于新连接，返回待核或拒绝。新切片不会把可转让的 snapshot/pin 暴露给调用者。只支持通知的宿主压缩事件不能冒充可信生命周期或完成上下文注入。

标准便携包专项 `tests/test_project_cli_harness.py` 在独立合成目录运行，覆盖七种渲染、交接版本、原连接重验、旧句柄、混级及保护区拒绝和宿主配置无写入。仍不是外部宿主安装、真实回合或业务验收。
