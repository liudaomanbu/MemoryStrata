# 多宿主交接 CI：分别看协议与宿主证据

| 检查 | 能证明 | 不能证明 |
| --- | --- | --- |
| [多宿主配置与 stdio MCP 交接契约](../.github/workflows/multi-harness-contract.yml) | 在 Linux、Windows 上由本工作流独立构建并运行；macOS 15 同款构建与 `accept_cross_harness.py` 交接检查并入 [Local ledger CI](../.github/workflows/ci.yml) 的单一 `macos-15-intel` 作业复用同一标准 `memorystrata.pyz` 执行（保持非纯文档变更三平台完整实跑，并将单 PR macOS 并发占用从 3 压至 1）。用 Claude Code、Antigravity 两种生成配置分别启动独立 MCP 服务进程，在一份临时合成账本上实际读写、交接与重验。 | 没有启动 Claude Code、Antigravity 或 Codex 产品，也不调用模型。通过不代表任一 GUI 已信任/加载配置、真实用户项目已接入，或宿主压缩后一定会主动重验。 |
| [原有 Real Codex host trial](../.github/workflows/codex-host.yml) | 在 Linux、Windows 上保留独立 Codex 宿主程序的原有试验、触发条件与证据；macOS 15 同款 `npm ci` + `accept_codex_host.py` 试验同样并入 `Local ledger CI` 的单一 `macos-15-intel` 作业串行执行。 | Codex 的结果不能替代另两个产品的真机验收；两个协议进程也不替代 Codex 的检查。 |

**如何读回执**：合成报告应为 `result: passed`、`synthetic: true`、`real_harnesses: []`、`model_calls: 0`。先读 A、B 两个进程能否独立核验，再看五字段工作记忆交接、旧版本不可覆盖、变更未核时旧值不可用、撤销后旧会话不可复活，以及任务结束后保留持久历史。报告中的人工决策是测试夹具操作，不是用户对业务事实的确认。某一平台取消或未运行不能记作该平台通过。

## 本地复核

需要 Python 3.11+、Git 和可信的源码检出；不需要外部宿主、账号、网络或模型。两个入口都新建合成工作区，退出即清理，不接收业务工作区目录。CI 准备执行环境时仍需正常拉取固定版本 Actions 和 Python。

```sh
# 默认：在临时目录自建标准包，验证完即清理。
python3 -I tools/accept_cross_harness.py

# 复用准备好的可信本地包（不要执行来源不明的包）。
# 构建器不覆盖已有文件；已有本次构建的包就直接执行最后一行。
python3 -I tools/build_zipapp.py dist/memorystrata.pyz
python3 -I tools/accept_cross_harness.py --program dist/memorystrata.pyz
```

两套宿主工作流矩阵使用 `ubuntu-latest` 和 `windows-latest` 独立运行并保留固定 `required / ...` 门禁，macOS 侧的两项宿主验收统一收敛在 `Local ledger CI` 的唯一 `macos-15-intel` 作业中同机串行执行（PR 下同步核对合并预览与非文档三点 topic 差异防漏跑；仅单改 `docs/harness-ci.md` / `docs/harness-adapters.md` 纯 Markdown 文档时跑 Linux/Windows `handoff`，不额外启动 macOS `smoke`）。之所以统一固定为 `macos-15-intel` 而非 `macos-15` / `macos-26`，是基于本仓历史运行中避免 ARM64 长时间排队空等取消的保守工程经验（`tools/host-ci` 锁定的 `@openai/codex` 虽同时包含 `darwin-x64` 与 `darwin-arm64` 发行包，但包锁存在不替代 `macos-arm64` 实跑覆盖；按 GitHub 官方公告 `actions/runner-images#15456`，macOS 15 的 Intel 与 ARM64 镜像均定于 2027-08-02 弃用 / 2027-11-29 退役，官方亦提供 `macos-26-intel` 等后续待实测迁移候选，详见 [协作与巡检协议](collaboration.md) 第 4 步 (b)）。PR 与推送到 main 使用相同的路径过滤；单独手动 `workflow_dispatch` 触发两套宿主工作流时仅执行 Linux/Windows，如需手动运行 macOS 两项宿主验收须对目标 ref 手动触发 `Local ledger CI`（同机串行前步失败将阻断后续步骤与 `required / local-ledger`，且分支手动运行不能顶替 PR 合并预览的正式门禁）。新增工作流采用 YAML 的 JSON 子集，让标准库单测能直接校验触发器、文件集、平台、运行命令、只读权限和 Actions 固定提交，无需为了读取工作流安装新依赖。配置生成与各宿主使用说明见[多外壳接入](harness-adapters.md)。
