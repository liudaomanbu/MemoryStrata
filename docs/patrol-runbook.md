# MemoryStrata · 智能巡检七步作业与 CI 运维执行手册

> **定位与授权边界**：本手册承载 [docs/collaboration.md](collaboration.md) 第 3 节政策框架下的七步巡检作业清单、托管池实测统计、锚点字段格式与 L1 核验表模板（属 L0 普通工程文档，不列入 `tools/build_zipapp.py` 随包 `DOCS`）。可在受批政策范围内常规维护运维统计、锚点字段说明与步骤排版；**凡涉及角色权责、L0/L1/L2 判级准则、CI 合格与补跑硬条件、唯一协调派发、主干槽位预留、禁取消在途真实 CI、越权拒绝即停及反压阈值等政策约束，一律以 [AGENTS.md](../AGENTS.md) 与 [docs/collaboration.md](collaboration.md) 为准，不得在本手册放宽**。

---

## 1. 第 1 步：动态署名与锚点极速早退核对清单

1. 确认本轮真实会话短 ID 与实际运行模型名称。
2. 读取总控 Issue（当前 `#196`）最新一条含 `<!-- patrol-anchor: ... -->` 的巡检协调员留言，并拉取轻量远端快照：
   - 当前 `main` 最新 SHA 及全部适用 `push` 工作流明细（`main_ci`，逐项含 `run_id`、`a<run_attempt>`、状态/结论）；
   - 所有 Open PR（编号、head SHA、是否 Draft、`updatedAt`、CI 状态）；
   - 所有 Open `status:ready` Issue 及 `frozen / deferred` 状态；
   - 待拍板条目与 `#196` 的最新评论（防漏检仓库所有者新拍板或显式重审指令）。
3. **早退执行**：若活跃 PR、`main` 及全部适用 `push` 工作流终态（禁缺字段、禁非终态、禁粗粒度单汇总词、禁遗留未耗尽补跑额度的外因取消）、任务池、待拍板回复均无实质变化，**且**上次锚点 `audit=<sha>` 等于当前最新 `main` SHA、无新满足合入或补池项、无所有者尚未处理的显式全量重审指令，则不拉 diff、不查日志、不发评论，仅输出：
   `本轮无实质变动，极速早退`。

---

## 2. 第 2 步：在途变更严格增量深审清单

仅拉取新增或发生变动的 PR / Issue / CI 记录与完整 diff，逐项核查：
- **冻结与暂缓防回潮**：`status:frozen / deferred` 有无变相扩写代码；
- **公理与蓝图语义**：时间区间闭合 vs 投影勘误、复合综合反回音室、`unknown != 0` 与禁编造假概率、规则技能与密级解耦、软引导替代脆弱正则、采信前 `memory_check`、跨密级不造替代现状、活人感优先于盲目抠省 Token；
- **明显工程缺陷与主链路接线**：锁序/并发/恢复缺陷、权限越界或异常回显泄密、会话污点漏传、未接通真实 CLI / MCP / Worker / `tools/build_zipapp.py` `MODULES` 的悬浮死代码、空心 mock 测试、Windows 子进程 `CREATE_NO_WINDOW` 等跨平台隐患及文档账实矛盾；
- **L0 / L1 / L2 语义定级复核**：对照 [collaboration.md §3.3](collaboration.md) 按变更语义（而非仅看文件名或 AI 席位是否全票同意）核定等级；凡新增/放宽任何安全外发边界、改变保护模型或引入新高后果语义，一律归入 **L2**。

---

## 3. 第 3 步：协调、5-macOS 槽位错峰与托管池未领取补跑操作细则

1. **极小共享白名单与执行位释放**：对仅在 `tools/build_zipapp.py` `MODULES` 追加自身单个新模块名等不改逻辑、不越红线的微协调及已完结单锁释放，由唯一协调员直接裁定并在工单与 `#196` 留档。
2. **5-macOS 共享槽位动态核算（`Update branch` 与放推前置必做）**：
   - 常规放推须先按 [collaboration.md §3.1](collaboration.md) 核最新 `main` **全部适用 `push` 工作流及依赖门真实满绿**。主干未绿时，严格复核主档的四条件窄例外：（1）前序满绿 PR 已合入且整树等于其已核满绿预览；（2）全适用工作流枚举无缺口且仅剩确证未领取取消（不含派生 required 失败）；（3）无在途重跑、全仓 `0/0/0` 空闲且由唯一协调员登记派发；（4）仅放行下一顺位 Draft 入队。缺报、非终态、真实失败或归因不明不得借例外放推，PR 自身的合入门禁不豁免；
   - 标准托管池共 5 个账户级共享 macOS 槽位，且 GitHub Actions `concurrency` 仅按同 workflow + `github.ref` 去重；
   - 派发同步（单轮最多 3 个 PR）或放推新 Draft（活跃重型矩阵 Open PR 上限 4 个）前，唯一协调员必须统计 `main` 与全部活跃 ref/事件/attempt 下所有 `in_progress / queued / waiting`、取消中未终态、上游 `preflight / scope` 尚未展开但下游可能启用的矩阵、手动 `workflow_dispatch` 及已发通知未出 run 的预留（单 PR 单 macOS 三合一新编排按 `1` 计，旧 3-macOS 编排按 `3` 计，命中纯普通文档免矩阵的 PR 按 `0` 计），确认留足主干余量后错峰派发；严禁强推、重复派发或擅自取消在途真实 CI。
3. **托管池未领取取消五重核验补跑步骤**（须 100% 满足 [collaboration.md §3.1](collaboration.md) 政策红线）：
   - **核对 ① 终态与有效头**：核实事件、精确 SHA（最新 `main` `push` 或活跃已批主线 PR 最新 `head` + 有效基线）、适用工作流、唯一 `run_id`、当前 `run_attempt` 与完整作业列表；
   - **核对 ② 官方未分配铁证**：目标作业 `completed/cancelled`、`runner_id=0`（`runner_name=""`）、`steps=0` 且官方 Annotation 证实 `"The job was not acquired by Runner of type hosted even after multiple attempts"`；若同 attempt 含唯一派生 `required / ...` 失败，必须核实上游 `preflight/scope` 及全部非目标测试均实跑 `completed/success`（`runner_id != 0, steps > 0`），且 `required` 仅在 `Verify applicable ... checks` 步以 `SCOPE_RESULT=success`、`RUN_REQUIRED=true`、`TEST_RESULT=abandoned`（或一致 `cancelled`）报固定消息 `required gate failed: missing, failed, or inconsistent result` 退出码 `1`；
   - **核对 ③ 空闲队列与限额**：确认全仓 `in_progress=0, queued=0, waiting=0` 且该 `run_id` 累计 `run_attempt < 3`（最多自动补跑 2 次）；单取消配派生 `required` 失败时仅调用单作业补跑 `POST /repos/{owner}/{repo}/actions/jobs/{job_id}/rerun`（严禁仅补跑 `required` 或扩大为 `--failed` / 整组重跑；无派生失败的多取消维持原严格 `gh run rerun <run_id> --failed`）；
   - **核对 ④ 补跑后实跑闭环**：核实新 `run_attempt` 目标作业与 `required` 均真实领机（`runner_id != 0, steps > 0`，开始时间不早于新 `run_started_at`）并 `completed/success`。

---

## 4. 第 4 步：分级合入执行、L1 核验表模板与 `macos-15-intel` 运维记录

### 4.1 L0 / L1 合入操作与《L1 零扩权红队核验表》标准模板
- **L0 合入**：核齐 [collaboration.md §3.2–§3.3](collaboration.md) 条件（`施工席 ≠ 独立复审席 ≠ 唯一合入席`、基于最新 `main` 合并预览正式 CI 满绿、完整 diff 合规）后，转正待审完结 Draft、发表真实署名审查通过评论（含精确 commit SHA、diff 与蓝图核对结论、CI 结果），合入 `main` 并删源分支。
- **L1 合入**：除上述核验外，独立挑战席（优先异构）须在 PR 评论出具以下四维核验表，协调员复核六项硬约束全过并在合入留言中引用该评论链接，同时在 `#196 (A)` 附 `<= 3` 行白话变更摘要（工程证据未齐则退回施工/复审席补齐，不塞入 `#196 (B)` 打扰所有者；若事后发现代码越界，立即回滚仓库代码并冻结受影响子方向）：

```markdown
### L1 零扩权红队核验表
- **三席独立核对**：独立挑战席 `<独立会话ID（模型名）>` ≠ 施工席 `<作者ID（模型名）>`（优先异构，且均非合入席）
- **锚定已批目标契约与受测预览**：`<已批规范文件名 §章节 / 拍板评论链接>` ｜ 候选 `head=<sha>` ｜ 最新 `main=<sha>` ｜ 正式 CI 满绿合并预览树 `tree=<sha>`
- **零 L2 治理/工作流/未批信任根改动**：确认未触碰 `AGENTS.md`、`docs/collaboration.md`、`.github/workflows/**`、未批常驻 `SKILL.md/CLAUDE.md/GEMINI.md`、已批根规范实质边界及分支保护
- **红队四维边界与正向功能核验**：① 授权/撤权/真实来源与证据边界未放宽；② 端点与受众 A/B/C 完整配对路线未越界；③ 未知投递/执行结果先查账不盲重放；④ 原件/恢复无损毁且所有者已批正向功能未被过度收紧阉割
- **负向不变量单测实证**：已核查 `<测试文件::用例名>` 真实覆盖拒绝/隔离/防回退负向路径（非空心 mock）
- **判级结论**：`Merge-L1 合规放行`（或 `退回补齐工程证据：<缺项>` / `确有未批边界或取舍升 Merge-L2：<具体问题>`）
```

### 4.2 现行 CI 矩阵覆盖范围与 `macos-15-intel` 选型运维备忘
- **现行矩阵分层**：`Local ledger CI` 运行 Ubuntu `preflight` + 5 路 `smoke`（`ubuntu-latest` 3.11/3.14、`windows-latest` 3.11/3.14、`macos-15-intel` 3.11 同机串行执行便携包构建、`accept_cross_harness.py` 与 `npm ci + accept_codex_host.py`，`timeout-minutes: 40` 多进程并发单测）；`multi-harness-contract.yml` 与 `codex-host.yml` 独立运行 `[ubuntu-latest, windows-latest]` 矩阵，单 PR 峰值 macOS 占用压降至 `1`。现行矩阵**未覆盖** `macos-15-intel / 3.14` 与 `macos-arm64`，汇报时如实区分。
- **`macos-15-intel` 排队经验记录**：基于本仓 `2026-12-21T14:51Z ~ 2026-12-29T11:28Z` 公开 Actions 600 次运行快照元数据观察，`macos-15` / `macos-26` ARM64 镜像曾出现短窗高频未分配排队超时（如运行 `51037454558` / `51042570780` 空等 40～64 分钟未领机而 `macos-15-intel` 正常执行），故固化采用 `macos-15-intel`（注：外形统计不作全网流量因果外推）。按官方公告（`actions/runner-images#15456`），`macos-15` Intel/ARM64 镜像定于 **2027-08-02 弃用、2027-11-29 退役**（后续待实测候选为 `macos-26-intel` / `macos-26`）；经实测并获所有者 L2 拍板前，严禁擅改工作流 runner 标签。

---

## 5. 第 5–7 步：主干健康审计、受控补池与锚点三段汇报

1. **第 5 步（`audit` 锚点驱动主干四查）**：以第 4 步处理后届时最新 `main` 为准，缺有效 `audit` 或所有者新提出尚未执行的显式全量重审指令时（包括同 SHA）做当前全仓基线审计；仅有效旧锚点存在、主干 SHA 已变且无显式全量指令时核查 `old_audit..latest_main` 增量；同 SHA 无显式重审才跳过。全量核当前主干代码模块、运行入口、打包/CI 配置、核心文档及活跃任务池，增量核新合入变更与这些既有契约的衔接；两种均执行四查：① 蓝图/公理方向对齐、② 主链路/便携包 `MODULES` 真实接线、③ `docs/architecture.md` / `README.md` / 专题文档 / 类型 B 核心架构活地图（`docs/*.html`）账实同步（类型 A 历史拍板冻结快照豁免追更）、④ 存量缺陷与任务池僵尸锁。新发现问题附精确文件/行号/提交证据，按 [collaboration.md §3.3](collaboration.md) 分流：已批范围内工程缺证或可补正缺陷退回原工单及施工/独立挑战席自行补齐，按需暂停受影响下游，不报所有者重复决策；未批准的实质新增边界或真正取舍才列 `#196 (B)` 待所有者拍板。严禁擅建散单、冻结无依赖主线或重复刷屏。
2. **第 6 步（受控补池）**：满足 [collaboration.md §3.1](collaboration.md) 水位与反压前提（有效未认领 `status:ready < 5` 且全仓待消化积压 `< 5`；积压为审核中 Open PR 数加本地已双签待放推 Issue 数，同一已开 PR 工单不重复计，达到 5 暂停补池）时，核清与全部在途 PR / 已认领单文件零重叠后，按端到端闭环粒度从 `#196` 白名单拆建子单并同步登记 `#196` 与 `#88`。
3. **第 7 步（更新锚点与三段汇报）**：有实质处理、状态变化或执行第 5 步审计时，在 `#196` 输出 `(A)` 自动合入（L1 附 `<= 3` 行白话摘要）/协调/审计结论/`(B)` 待所有者拍板 L2 清单（方案取舍项核附白话决策卡；紧急安全/主干阻塞第一时间如实文字上报不因缺图延迟，无新增写 `0 项`）/`(C)` 变动主线简表，并在末尾写入完整锚点：
   ```html
   <!-- patrol-anchor: main=<latest_main_sha> main_ci=<run_id:a<attempt>:state[+...]> audit=<audited_main_sha> prs=<pr:sha:state,...> ready=<issue,...> decisions=<issue:comment_id,...> -->
   ```
