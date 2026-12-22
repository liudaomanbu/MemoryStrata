# MemoryStrata 架构总纲

> 本文档提炼自 [《个人 AI 记忆系统概念与架构蓝图（v2.10.25 草案）》](blueprint/architecture-blueprint-v2.10.25.md)，并对照当前代码库给出「蓝图概念 ↔ 源码模块 ↔ 当前缺口」映射，帮助人类与 AI 快速建立完整上下文。详细数学定义、回归案例与边界条款请按需下钻查阅完整蓝图。

---

## 1. 问题拆解与当前范围

蓝图将个人 AI 记忆系统严格拆分为三个彼此解耦的问题：

| 问题 | 核心职责 | 当前阶段状态 |
| :--- | :--- | :--- |
| **问题 1：记忆系统本体** | 定义持久记忆（三层架构 + 四维正交模型）与工作记忆的概念模型、双时序、确权与可信度、保密隔离与恢复契约；独立 Dreamer 近实时消化增量事件并空闲期复核抽检。 | **核心主线（底座已成型，持续完善闭环）** |
| **问题 2：跨 Harness / Agent 统一适配层** | 横跨「持久记忆 + 工作记忆 + 规则与技能」的统一接入与协议层，支持在 Codex、Antigravity、Claude Code、T3 Code、Orca 等多执行外壳与不同模型间无缝切换与断点接棒。 | **核心主线（当前最大缺口，重点纠偏补齐）** |
| **问题 3：多终端自动同步** | 跨设备安全传输与同步。 | **暂搁置（非单机首版前置条件）** |

> 另：蓝图第十二章「AI 独立个体意识与 1 + N 联邦架构」亦属**远期概念备忘（暂搁置）**，不纳入当前首版验收。

---

## 2. 系统资产三分法

按「是否属于记忆」与「生命周期是否随单次施工任务结束」划分为三类资产：

1. **持久记忆（Persistent Memory）**：跨任务长期留存的个人事实、双时序历史状态、因果决策（ADR）、领域命题规律、复合综合与原始凭证。采用三层架构。
2. **工作记忆（Working Memory）**：绑定当前进行中**单次施工任务**的极薄高层交接现场，必须覆盖 5 个逻辑维度：
   - 目标与验收口径；
   - 进展与精确断点、下一步动作；
   - 关键现场认知与已排雷的死胡同；
   - 当前任务级临时覆盖与边界约束；
   - 外部运行环境定位与外部临时执行产物指针及极简摘要（日志/堆栈本身不入工作记忆或层 3）。
   - 暂停或切换外壳时保留；任务结束或中止时先按需将长期价值结论沉淀进层 2，随后彻底清理工作记忆本体（且不自动终结关联的层 2 长期事务）。
3. **规则与技能（Rules & Skills）**：**不属于记忆**，而是规范性“员工手册 + 工具箱”（行为纪律、输出风格、SOP 技能）。与**保密等级彻底解耦**，仅按全局/上下文作用域与（能力补足型技能的）模型适配状态做三级渐进式披露（Level 1 名称+触发描述预加载 → Level 2 按需载正文 → Level 3 按需读资源/执行脚本），面向开放规范 `AGENTS.md` + `.agents/skills/`（`SKILL.md`）。

**一句话划界**：层 3 回答“现在/原件长什么样（What）”，工作记忆回答“手头这件活停在哪（Where）”，规则与技能回答“按什么规矩和方法干活（How）”，持久记忆层 2 回答“为什么变成这样与过去发生过什么（Why & History）”。

---

## 3. 持久记忆三层架构与四维正交模型

### 三层架构
- **层 1 · 常驻引导层**：按「保密等级 × 上下文作用域」静态切分的只读热快照、必要警示、1–3 件紧要活跃事务与层 2 路标；会话启动时仅拼装获准交集，受行数与 Token/字节双重上限约束。
- **层 2 · 记忆本体层**：经「未来有用性」过滤的结构化投影，运行四维正交模型，承载双时序、确权与可信度演进。
- **层 3 · 原始凭证层（Ground Truth）**：全量、无损、只追加的客观原件、原始对话与语义自包含的人类终审决策快照；仅按**保密等级**硬隔离（不预分上下文作用域）。唯一清除破例为人工显式触发的「误入凭据/误写高密敏感值全链路应急清除 + 变量名占位墓碑」。

### 层 2 四维正交坐标系
1. **轴 1 · 数据原语**（3 底座 + 1 视图）：
   - **点事件（Event）**：现实时间点 `t`，只追加；
   - **原子状态（Atomic State）**：双时序 `[valid_from, valid_to)`，互斥替换，承载当前值与 7 态 Open Loop 事务生命周期（`exploring / planned / active / awaiting_evidence / paused / completed / dropped`）；
   - **命题规律（Proposition）**：无互斥键，按适用条件与例外增量修订，独立接入确权与可信度；
   - **复合综合（Composite Synthesis）**：按需编译视图，锚定凭证覆盖截止点（按系统入库水位线），严禁综合页之间级联互引（反回音室）。
2. **轴 2 · 确权状态与可信度**：
   - 三态：`候选态（静默观察池，不污染正式召回）` / `正式态` / `争议态（未决权威冲突或同段互斥达线竞争，禁止静默采信，附警示走独立紧急通道）`。
   - **可信度数学含义**：$\Pr(H \mid E)$，未知记为 `unknown`（绝不当作 `0`）；分别学习**来源可靠性**与**AI 理解可靠性**；无有效正向证据不得自动转正；人工确权与概率解耦，AI 无权撤销人工终审；参数更新后后台追溯重算，采信前优先完成。
3. **轴 3 · 保密等级**：默认 4 档（`公开 / 私有 / 敏感 / 受限绝密`，可扩展），由纯代码执行三维度可配置策略矩阵（模型与环境准入 × 会话挂载方式 × 外发边界）+ 会话级单调污点传播；认证凭据不属于记忆资产，写前硬拦截。
4. **轴 4 · 上下文作用域**：防串台的默认软聚焦单元，承载领域级元属性（写入准确性阈值、软衰减策略、淘汰保护开关），与保密等级严格正交。

---

## 4. 五大核心边界与关键运行契约

1. **读时非滞后一致性契约（§9.5）**：启动可载入上次获准快照并对可能受影响项标待核；**实际采信前**须核对截至采信检查点的已授权最新层 3 凭证与生效参数版本。`pending` / `permission_required` / `denied` / `disputed` 均禁止用旧值代答或执行。
2. **低摩擦双通道确权（边界三 / §9.7）**：优先由后台 Dreamer 消化并按作用域阈值自动转正；未达线项静默留观察池，通过**通道 1（对话中顺手核实，零额外打扰）**与**通道 2（注意力预算驱动的精选推送，有硬上限可为零、支持疲劳降频）**确认，紧急争议走独立通道。
3. **单机跨密级统一结算（§8.2）**：同一事实只维护一套演进历史，不为低权限会话另造“替代现状”；需要高密依据时仅返回 `permission_required` 与 `required_level`，不泄露标题、路径或正文，换获准模型/环境后经工作记忆接棒继续。
4. **物理事实源与原子发布（§7、§9.10）**：Markdown + Git 为首版唯一权威写入口（每个密级独立分区与单发布引用，操作 ID 幂等防并发覆盖）；SQLite 仅作可丢弃检索索引。
5. **跨外壳交接最小接口（§9.9）**：短会话为常态；启动装载规则版本、获准技能目录与层 1 切片，仅续接指定任务时载入 5 字段工作记忆；运行中优先轻量版本检查，上下文压缩后重验版本、污点、任务与警示。

---

## 5. 蓝图 ↔ 当前代码库映射与现状缺口

| 蓝图能力域 | 当前代码实现 | 状态与待补齐缺口（对应 [Issue #196](https://github.com/liudaomanbu/MemoryStrata/issues/196)） |
| :--- | :--- | :--- |
| **Markdown + Git 账本、双时序、原子发布、勘误与迁移** | [ledger.py](../memorystrata/ledger.py)、[journal.py](../memorystrata/journal.py)、[git_bridge.py](../memorystrata/git_bridge.py)、[authority.py](../memorystrata/authority.py)、[storage.py](../memorystrata/storage.py) | **稳固**：已验证乱序/迟到重放、双时钟回看、Git 原子发布与 SQLite 迁移。 |
| **密级隔离、会话污点、出站检查与权限提示** | [security.py](../memorystrata/security.py)、[access.py](../memorystrata/access.py)、[isolation.py](../memorystrata/isolation.py) | **稳固**：已具备单机分区隔离、污点单调上升与越界阻断。 |
| **确权、人工终审保护、校准重算与恢复** | [book.py](../memorystrata/book.py)、[operator.py](../memorystrata/operator.py)、[calibration.py](../memorystrata/calibration.py)、[measurement.py](../memorystrata/measurement.py)、[recovery.py](../memorystrata/recovery.py) | **稳固**：核心裁决、人工终审与备份恢复链路完整；独立样本校准与正式参数仍待实测。 |
| **层 1 启动切片、工作记忆交接与任务生命周期** | [context.py](../memorystrata/context.py)、[tasks.py](../memorystrata/tasks.py)、[workspace.py](../memorystrata/workspace.py) | **良好**：5 字段交接与快照重验已就位；PR #179 补齐精确任务启动。 |
| **中立传输协议层（stdio MCP / JSON Lines）** | [transport.py](../memorystrata/transport.py)、[client.py](../memorystrata/client.py) | **良好**：保持 LLM/Harness 无关，是问题 2 的中立核心底座。 |
| **问题 2 · 跨 Harness 适配层与生命周期钩子** | [project_cli.py](../memorystrata/project_cli.py)、[hook.py](../memorystrata/hook.py)、[compaction.py](../memorystrata/compaction.py)、[codex-host.yml](../.github/workflows/codex-host.yml) | **核心缺口**：目前仅适配 Codex（`connect --format codex/hooks`、Codex App Server 私有压缩事件、`accept_codex_host.py`）；Claude Code、Antigravity 等其他 Harness 适配与跨外壳双宿主真机交接为零。 |
| **规则与技能开放化** | [workspace.py](../memorystrata/workspace.py)（当前内置于 `current.json`） | **缺口 + 小偏差**：尚未桥接开放规范 `AGENTS.md` / `.agents/skills/`（`SKILL.md`），且 `skills` 当前强制携带 `level`，与蓝图“规则与技能与密级解耦”原则不符。 |
| **低摩擦消化、顺手核实与混合召回** | [worker.py](../memorystrata/worker.py)、[recall.py](../memorystrata/recall.py)、[intake.py](../memorystrata/intake.py) | **体验缺口**：`recall` 仍仅词面/2-gram 匹配，缺少语义检索；缺少前台对话顺手核实（通道 1）与读时自动按需触发消化闭环。 |
| **人工控制面（vs. 孤立桌面应用）** | [console.py](../memorystrata/console.py)（核心）；`desktop/windows/`（**已冻结**） | **已纠偏冻结**：`desktop/windows/` 演变为无 AI/无 Harness 的独立应用线（PR #164），按 #196 冻结扩张并逐步清理其对核心的 CI/README 耦合；人工控制面统一收敛至核心工作区。 |
