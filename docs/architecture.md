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

> 另：蓝图第十二章「AI 独立个体意识与 1 + N 联邦架构」已于 2026-12-24 经去混淆真机可行性实测与仓库所有者拍板解冻（[Issue #290](https://github.com/liudaomanbu/MemoryStrata/issues/290)），作为单向依赖公共客观底座的可插拔个体意识层落地（支持用户按 `off / scoped / global` 自主配置挂载，绝不反向污染客观底座或扩张访问权限）。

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
- **层 3 · 原始凭证层（Ground Truth）**：全量、无损、只追加的客观原件、原始对话与语义自包含的人类终审决策快照；如实绑定来源与主体归因槽位，仅按**保密等级**硬隔离（不预分上下文作用域；大体积未启用外部下载包置于账本外检疫区）。只追加的法定破例仅限两类：**所有者本人明令的精确永久清除（`#308 P-1`）**与**人工显式触发的误入凭据/高密敏感值全链路应急净化 + 无密文变量名占位墓碑（蓝图 `§8.5`）**，恢复、合流与迟到重投均以最新墓碑优先。

### 层 2 四维正交坐标系
1. **轴 1 · 数据原语**（3 底座 + 1 视图）：
   - **点事件（Event）**：现实时间点 `t`，只追加；
   - **原子状态（Atomic State）**：双时序 `[valid_from, valid_to)`，互斥替换，承载当前值与 7 态 Open Loop 事务生命周期（`exploring / planned / active / awaiting_evidence / paused / completed / dropped`）；
   - **命题规律（Proposition）**：无互斥键，按适用条件与例外增量修订，独立接入确权与可信度；
   - **复合综合（Composite Synthesis）**：按需编译视图，锚定凭证覆盖截止点（按系统入库水位线），严禁综合页之间级联互引（反回音室）。
2. **轴 2 · 确权状态与可信度**：
   - 三态：`候选态（静默观察池，不污染正式召回）` / `正式态` / `争议态（未决权威冲突或同段互斥达线竞争，禁止静默采信，附警示走独立紧急通道）`。
   - **可信度数学含义**：$\Pr(H \mid E)$，未知记为 `unknown`（绝不当作 `0`）；分别学习**来源可靠性**与**AI 理解可靠性**；无有效正向证据不得自动转正；人工确权与概率解耦，AI 无权撤销人工终审；参数更新后后台追溯重算，采信前优先完成。
3. **轴 3 · 保密等级**：基于「数据级别 × A/B/C 三类接触渠道（上下文渠道 / 对外与受众渠道 / 存储与复制渠道）」根模型与同档一致性硬判据，开箱提供 5 档可编辑逻辑预设（`公开 / 可公开提及 / 私域 / 敏感 / 受限`，首版支持重命名、复制、新增与退役，由不可复用稳定 `tier_id` 驱动并与底层物理裸 Git 保护分区按 `protection_profile` 多对一解耦，详见 [confidentiality-model.md](confidentiality-model.md)）；纯代码强制执行三层读取包含（`自动常驻 ⊆ 此刻可读 ⊆ 端点准入`）、**待交付本体与全部内容/控制来源 `(C, K)` 的完整路线防重组匹配**（含精确有效例外、显式锁 `W_lock` 仅超允许范围剔除及慢变前缀复用前核受众/用途/锁）及策略 3 有限预授权低风险派生；认证凭据不属于记忆资产（档外写前硬拦截），结构化高敏 PII 绑定名称无关最低保护底线。
4. **轴 4 · 上下文作用域**：防串台的默认软聚焦单元，承载领域级元属性（写入准确性阈值、软衰减策略、淘汰保护开关），与保密等级严格正交。

---

## 4. 六大核心边界与关键运行契约

1. **读时非滞后一致性契约（§9.5）**：启动可载入上次获准快照并对可能受影响项标待核；**实际采信前**须核对截至采信检查点的已授权最新层 3 凭证与生效参数版本。`pending` / `permission_required` / `denied` / `disputed` 均禁止用旧值代答或执行。
2. **低摩擦双通道确权（边界三 / §9.7）**：优先由后台 Dreamer 消化并按作用域阈值自动转正；未达线项静默留观察池，通过**通道 1（对话中顺手核实，零额外打扰）**与**通道 2（注意力预算驱动的精选推送，有硬上限可为零、支持疲劳降频）**确认，紧急争议走独立通道。
3. **单机跨密级统一结算（§8.2）**：同一事实只维护一套演进历史，不为低权限会话另造“替代现状”；确因纵向密级读权不足时仅返回 `permission_required` 与最小 `required_level`（同级对象锁或特定路线无权统一返回不可用，不枚举受限对象或虚报升档可解），不泄露标题、路径或正文，换获准模型/环境后经工作记忆接棒继续。
4. **物理事实源与原子发布（§7、§8.3、§9.10 及 [#426](https://github.com/liudaomanbu/MemoryStrata/issues/426)）**：Markdown + Git 为唯一权威写入口（现行 `main` 代码为每个启用密级独立裸仓、单一串行发布者与 `refs/heads/published` 单发布引用；已拍板目标根规范支持 **`Vault-Native` 单一明文 Git + Obsidian 个人知识库工作树合一总库模式**与独立裸仓双后端单选——在合一模式下以显式绑定的 `refs/heads/<bound_branch>` 为单点 CAS 权威引用，从完整固定父树构建临时索引，在最终短发布窗口 **CAS 前**取得绑定工作树实际 `git_dir` 对应的 index 锁（含 linked worktree），锁内重验 ref、受管索引/工作树和绑定世代后 CAS 与局部同步受管路径及无内嵌 `.git` 的同树 `personas/`；每次读、写、挂载、恢复、合入及外推前均核最近已接纳受管前沿，按路径/对象/模式（含缺失）确认旧/新/第三态对账，已新跳过、仍旧补齐、第三态保全并暂停受影响链，保留人类原件笔记区未提交/已暂存改动零干扰。以稳定 `tier_id` 解析生效 `protection_profile`、来源闭包及名称无关最低保护能力；实际共享对象库不满足即写前 `fail-closed`、按已配置且核验满足的独立保护区出树，不凭档名或排序回退。确定性零 LLM 历史会话 `.jsonl` 离线提纯只见证当下观察到的日志自报声明，过去主体与时刻等分别核证，最新清除墓碑优先；普通批收件同批同内容拒重不变，仅窄授权历史适配器凭可区分的真实原生发生身份保留同文异轮、完整重组后才投 Worker，详见 [vault-native-and-history-intake.md](vault-native-and-history-intake.md)；逻辑密级档 `tier_id` 多对一映射至满足保护底线的物理分区且共仓不互授 C 类整包复制许可）；SQLite 仅作可丢弃检索索引。
5. **跨外壳交接最小接口（§9.9）**：短会话为常态；启动装载规则版本、获准技能目录与层 1 切片，仅续接指定任务时载入 5 字段工作记忆；运行中优先轻量版本检查，上下文压缩后重验版本、污点、任务与警示。
6. **统一安全根模型与 `1 + N` 主体归因契约（[#385](https://github.com/liudaomanbu/MemoryStrata/issues/385)，详见 [security-model.md](security-model.md)）**：以 `主体 × 场所（V0/V1/V2/V3）× 汇点（Sink-0..4）× 流` 四个基本对象与四条安全判定总纲（来源不能自洗、授权只从有权主体经受控途径流出、证据各证其事且证明外挂、当前性逐次核验与局部失效复原）统一 `HardOK ∧ LiveOK ∧ ConfOK ∧ EvidenceOK ∧ AuthorityOK` 判定（其中 `AuthorityOK` 要求处于宿主/场所/角色/代办链能力上限交集内**且**同时满足真实后果级别所需授权）；严格正交拆分外界输入控制依赖（`K_i`，允许授权内选值、拦截越界控制与配对篡改，回执/传感器信封与载荷二分）与内部 `1 + N` 主体归因（单一 `OwnerTurnReceipt`、按具体声明区分的四态 `proof_kind`、不改原件 ID 与 `after` 父链的外挂证明、单一白盒治理历史派生名册及 `V2` 零我方私钥）；未经审查的外部技能、AI 自拟参考候选及一次性委托内经静态检查+独立只读复核准入的受控 Level 2 按需纯文本技能库，均物理隔离于 `.agents/skills/`、`guidance_sync` 映射根及一切启动摘要枚举根之外（进 Level 1 常驻、改正式规则、钉选 MCP `tools/list` 描述或启用可执行物须所有者按完整生效闭包确认一次）；多设备拆清「获准推理载体 / 分区唯一权威写者（首期仅 `V0`，预留按分区指定 `V1`）/ 已绑定身体执行端」，接纳提交线性化点同步绑定当时有效治理前沿引用，并按 `(接纳截点, 治理截点)` 双截点（服从最新清除墓碑）确定性重放；首期仅冻结事后无法补录的现场事实与核心引用语义跑通本机 `local_bound` 闭环，重型密码/硬件/跨端设施后置插拔。

---

## 5. 蓝图 ↔ 当前代码库映射与现状缺口

本表描述已合入的核心与适配契约：Phase 5 Wave 1 六个底座截至 #310 已合入主干 `76b8002b`（#292 规则技能、#293 本机 IPC、#309 层 1、#297 Worktree、#294 语义索引、#310 插件预览）；同时登记截至 `90df305973a26d3ad89504fb812a538f240bc1ef`（#390 合入）的代码与契约，包括已存在的 #301 多线程/设备、#314 Anchor、#315 中心调度、#316 canonical 读取、#317 会话压缩、#318 外层代次协议阶段件、#321（#307）Client 退役纵深防御及 #322（#311）普通顶层 CLI 阶段件。#332、#339、#340、#341 已交付 #320 总装代码和进程内合成联调，#311/#320 已收口子单；#388 已合入经核验的读路径优化；下表进一步补登 #430（#425）、#429（#424 阶段交付）、#437（#433）与 #438（#434）的已合入接线事实。#381/#385/#390 的目标密级与安全根模型仍须按本表相应行区分首期已落码能力与后置未接线规范。组件与阶段总装代码合入不等于全部 Wave 2 接线及真实应用验收完成；不把路线规划当成实现，也不以单元测试或协议合成通过替代真实使用。

| 蓝图能力域 | 当前代码实现 | 状态与待补齐缺口（对应 [Issue #196](https://github.com/liudaomanbu/MemoryStrata/issues/196)） |
| :--- | :--- | :--- |
| **Markdown + Git 权威账本、双时序、原子发布与恢复** | [ledger.py](../memorystrata/ledger.py)、[journal.py](../memorystrata/journal.py)、[git_bridge.py](../memorystrata/git_bridge.py)、[authority.py](../memorystrata/authority.py)、[storage.py](../memorystrata/storage.py)、[recovery.py](../memorystrata/recovery.py) | 现行代码已有按分区独立裸仓确定性重放、原子发布、可追溯勘误、迁移与隔离恢复契约；已拍板目标规范 [单一明文 Git 知识库总库与历史会话离线提纯](vault-native-and-history-intake.md)（`#426`）锁定 `Vault-Native` 单工作树同分支权威后端（完整父树受管闭包提交、实际绑定工作树 index 锁先于 CAS、锁内局部受管同步与每次读/写等前沿核验、逐路径三态 `reconcile`、同树无嵌套 `.git` 个体舱一致恢复包、按实际 `protection_profile` 及来源闭包判据保护不足即写前拒绝并出共享对象库、`trial` 分支标准 `git merge` 转正）与历史 `.jsonl` 两层发生标识确定性提纯契约（当下日志自报观察非过去身份/时刻证实、墓碑优先、普通批拒重维持而真实同文异轮仅为历史窄例外），待按 `Merge-L1` 端到端落码并在真实库规模下验证连续使用成本与恢复时限。SQLite 仍为派生索引或迁移输入。 |
| **密级隔离、安全根模型、会话污点、出站检查与权限提示** | [security.py](../memorystrata/security.py)、[access.py](../memorystrata/access.py)、[isolation.py](../memorystrata/isolation.py)、[context.py](../memorystrata/context.py)、[workspace.py](../memorystrata/workspace.py)、[journal.py](../memorystrata/journal.py)、[console.py](../memorystrata/console.py) | 未显式启用 `local_security` 的普通 `v1` 路径仍有固定四档（`public < private < sensitive < restricted`）、标量水位 `Broker`、每启用密级一物理裸 Git 仓及获准分区路由、受控绑定接纳期 `EventProof`、内存态 `approve / release` 单次放行（只放行、不发送）、会话核验与多作用域挂载终检，禁止旧授权和越界内容；协议挂载默认关闭，仅可信构造已绑定成员的普通单 private 连接开放只读 `mount_*`（不含 protected 或混级），句柄不跨连接。已拍板的密级与渠道根模型（[confidentiality-model.md](confidentiality-model.md)）和统一安全根模型（[security-model.md](security-model.md)）仍为目标契约，保持名称无关的 PII 最低保护、六角色归因、外挂证明、`Sink-0..4` 门禁、账外检疫、受控 Level 2 按需技能池及执行侧持久意图账等完整要求。#438（`Closes #434`，[25805c68](https://github.com/liudaomanbu/MemoryStrata/commit/25805c6851ef2d8b9149c3b765a81396886a03a0)）已落地首期显式本机 `local_bound` 安全底座：`TierPolicy` 五个稳定逻辑预设可与物理分区多对一映射，按实际 `CompleteRoute` 完整匹配 A/B/C，并核验保护要求与名称无关的 PII 最低保护，按当前授权、实际来源及显式路线锁 `W_lock` 递归核验 `(C, K_c, K_i)` 内容/控制来源（不是靠档名或序号推断授权）；纯显示改名保当前授权代次、实际轮换/撤权不复活旧窗口。首期接纳限已登记的同机 private 绑定，中心串行原生收件与当前读/导航复用原活会话，经同一权威账本固化接纳位置、`after` 与当时有效治理前沿；双截点投影服从最新墓碑、保原件，未知发布/回执由 `Journal._commit_security` 重查精确权威结果、不盲重放，确认的同上下文原件重查可补记来源而不再次写入。四态 `proof_kind` 契约区分观察、生产者、授权、执行等声明，`portable_verified` 暂不启用；本机观察不等于真人受证或动作授权。仅在独立验证真实同次原生真人输入时可随精确原件原子记录普通 `OwnerTurnReceipt`（`action_scope=none`、不授权动作；现有中心宿主接线尚无独立真人证明）；交互式本机 Console 的单次、有效期内精确选择/消费只接现有 `security-observe` 观察治理槽，材料历史 `K_i` 与本次主人动作控制 `K_i` 分离，不开放普通 capture 墓碑或物理清除。**仍未接线且在受控模式明确关闭**：旧通用 `capture` / `handoff`、整包 `backup`（独立 C 路线未登记）及含安全原件的 `restore`（最新治理前沿未证）、`semantic_sqlite` / `board` / `synthesis`、旧 `submit` / `partial-decide` 与普通出站放行；旧档保全，普通非受控路径不因本阶段而关闭，首期原生收件与禁用的旧通用 `capture` 是不同入口。策略 3、跨端及重型密码/硬件证明、完整运行时保护配置/出站接线等仍按根规范后置，不声称已实现新的 OS 隔离或真实外发控制。上述本机合成与正式 CI 不等同真实宿主/标准 GUI/个人总库验收，归 #88；#424 真实静态技能激活仍未接。 |
| **确权、人工终审保护与校准重算** | [book.py](../memorystrata/book.py)、[operator.py](../memorystrata/operator.py)、[calibration.py](../memorystrata/calibration.py)、[measurement.py](../memorystrata/measurement.py) | 已有候选/正式/争议态及已批准参数换版的原子重算；未知保持未知，自动结果不能撤销人工终审。独立样本和真实作用域的可信度校准尚待实测。 |
| **层 1 常驻引导与注意力** | [context.py](../memorystrata/context.py)、[attention.py](../memorystrata/attention.py)、[recall.py](../memorystrata/recall.py)、[layer1_cache.py](../memorystrata/layer1_cache.py) | 已有受授权、预算约束的切片、争议警示、路标（含活跃断点节点摘要、本机 `device.<device_id>` 层 2 设备客观档案优先装填与同域并行线程提示）和可选热度排序；Pinned 免衰减，真实命中与注入、采用分别取证，未知不冒充已采用。排序不改变事实、授权或采信要求。#309 已合入 [动态导航切片与不可采信快照](layer1-cache.md)：可信本机普通单分区在原活会话、授权、原件物理完整性、策略、恢复水位和预算约束下物化及重验，缺失 `miss`、失配 `stale`，不返旧内容；缓存命中仍核当前源，不证明事实或采信，不按 OID 单独放行。固定无内容回执保持既有污点，实际内容及派生信息单调升污点。#388 已合入启动时任务扫描与召回之间的经核验视图复用，仍实读核对实际归档及现行授权；合成测量见 [compatibility.md](compatibility.md)，不等于中心热路径或生产性能已验证。真实宿主原生自动注入、热度反馈与同契约热读收益仍待实测。 |
| **工作记忆、长期事务、命题与复合综合** | [workspace.py](../memorystrata/workspace.py)、[tasks.py](../memorystrata/tasks.py)、[loops.py](../memorystrata/loops.py)、[synthesis.py](../memorystrata/synthesis.py)、[book.py](../memorystrata/book.py)、[worktree_bind.py](../memorystrata/worktree_bind.py) | 已有五字段交接与 `dots` 式任务，#301 补充逻辑设备节点（`node.json`、`device_id` / `harness` / `same_device` 命名空间）及多线程态势看板 `memory_board`（含跨进程线程租约与 `device.<device_id>` 层 2 客观设备档案关联，只读查询零落盘）、施工轮次与长期事务关联及明确阶段结论；结案不自动终结长期事务。命题条件/例外和反回音室有核心契约；#287 已支持可信本地所有者在已配置且不低于作用域默认等级的单一分区显式编译、读页（可选受控 Markdown 正文与注脚，受保护分区仍需独立宿主准入）；受信宿主同进程内的原 Broker 活会话仅按既有 `raw_access`、作用域、密级与准入授权只读查阅（`view_only`、`untrusted`，无采信凭条，污点单调提升）。不注册模型工具、不新增 MCP/CLI、不扩权；无角色、拒绝或撤权返回 `denied`，需要既有授权返回 `permission_required`，跨分区依据缺口无法核清返回 `pending`，不返旧正文。预览与发布不是跨分区原子事务，旧回执仅作历史审计；普通单 private 的已授权协议可返回本作用域显式任务的 `loop_phase` 路标（`navigation_only`），不回正文、采信凭条或所有者操作。#297 已合入 [Worktree 定位与代次契约](worktree-bind.md)：默认只绑定明确工作树，显式同仓模式还需路径、物理标识和 Git 登记重验；定位不代表项目权限或施工任务归属。原可信事务同时核验显式施工代次与断点版本，旧调用保持兼容。#318 已合入原 Client/MCP/JSONL 的显式 `expected_generation` 透传（省略与 null 区分）以及普通短命 CLI 显式只读获取/带实际代次与版本交接；旧路径不自动得到此保护、不可降级重试。#430（#425，[36ce0c7d](https://github.com/liudaomanbu/MemoryStrata/commit/36ce0c7d35dc2e8a68bb911d039932468b1804cd)）已把受信本机 Worktree 定位与原事务接通：`guarded_handoff` 要求显式总库、作用域、密级、任务、非空施工代次及明示断点版本的 `HandoffExpectation`（确认无断点时为 `None`），定位在原事务锁外，原 `Workspace.handoff` 仅调用一次，返回前再定位并复核原授权；明确写前冲突为 `stale`，确定拒绝为 `denied`，写调用异常或写后复核不明为 `unconfirmed`（不返正文、先查结果、禁盲重放）。源码与实际便携包已核普通隔离合成 Git/Worktree 的正向读写、旧代次/版本及模拟写后丢回执的边界，不等于物理 Worktree/重解析点/ACL 等专项实测。未新增 CLI/MCP、自动选任务或真实宿主生命周期接线，不是 `Vault-Native` 权威存储实现；真实跨宿主接棒、原生 IPC 与 #88/#306 未验项仍待分层验收。 |
| **低摩擦收件、按需消化与混合召回** | [worker.py](../memorystrata/worker.py)、[intake.py](../memorystrata/intake.py)、[recall.py](../memorystrata/recall.py)、[semantic_sqlite.py](../memorystrata/semantic_sqlite.py)、[anchor_extract.py](../memorystrata/anchor_extract.py)、[client.py](../memorystrata/client.py)、[local_engine.py](../memorystrata/local_engine.py)、[engine_service.py](../memorystrata/engine_service.py) | 有显式收件、受控按需消化、词法/2-gram 检索和可选语义接口；连续 Worker 仅在显式启用抽检后的获准空闲窗口抽检，新原件优先；连续模型推理须显式设总尝试预算，结构化处理可不设该总预算。参数发布及受影响历史卡片重算仍由获准所有者在同一次既有原子发布中完成；Worker 每轮只读取已发布版本，不新增异步分批重算写入口。#294 已提供受信同会话、普通单 public/private 分区正式记录的可丢弃 SQLite 语义索引与词法 RRF 融合，默认关闭，失配或异常退回词法；独立受信 HTTP/TLS 适配器默认拒发，Anchor 提议仅为候选（详见 [semantic-sqlite.md](semantic-sqlite.md)）。索引不替代 Git 权威源、授权或采信检查。#437（#433，[dc5253b1](https://github.com/liudaomanbu/MemoryStrata/commit/dc5253b1fd6d86d8f42f8de88cb44be559abc9b5)）已接入中心引擎原已登记、获准且仍活的普通单 private 会话：仅受信进程内显式提供 `LocalEncoder` 实例调用 `configure_semantic` 及 `build_semantic`，`recall(mode=question)` 复用原会话与授权，默认关闭且不打开语义索引库，读时不自动建库；协议不接受模型、编码器、索引路径或外部端点配置。索引缺失/损坏/失配或编码故障仅退回当前合法词法结果，当前拒绝、待核不得返回旧值；采信仍核当前 Git 权威读及 `memory_check`。合成用例验证真实 Git/SQLite 和确定性本地编码器 RRF、失配与撤权、NativeDigest 游标/预算及未知不重放不变，不代表真实模型语义质量或宿主热路径；默认读路径与 Worker 不启用该后端，真实宿主编码器注入及模型接线仍待 #88。#314 的 [自然语言 Anchor 候选抽取](anchor-extraction.md) 已有受信单分区、显式原始用户来源及完整原件/决策单元的字节校验、既有键目录软引导与受控日期候选，仅返回待核的候选和路由，不是确权或默认模型调用。Wave 2 中心引擎的真实模型接线、外发持久递送/幂等、无感收件、语义召回率与性能、前台顺手确权闭环仍待接线及实测。 |
| **精选提醒、体检及同账本控制面** | [triage.py](../memorystrata/triage.py)、[health.py](../memorystrata/health.py)、[console.py](../memorystrata/console.py)、[redact.py](../memorystrata/redact.py) | 有受控的提醒计划、只读体检与人工确权/暂停/恢复；`health`/`triage` 已接入普通 MCP/JSONL 和 CLI，缺可信策略或投递历史时普通提醒仍未核验，不填零，紧急通道独立。计划不等于实际通知，体检不等于采信许可。应急净化只处理本会话经人工明确确认的逻辑副本，不保证原件、Git 历史或备份已删除。孤立的 `desktop/windows/` 继续冻结。 |
| **中立协议与多 Harness 适配** | [transport.py](../memorystrata/transport.py)、[client.py](../memorystrata/client.py)、[project_cli.py](../memorystrata/project_cli.py)、[adapters.py](../memorystrata/adapters.py)、[hook.py](../memorystrata/hook.py)、[lifecycle.py](../memorystrata/lifecycle.py)、[compaction.py](../memorystrata/compaction.py)、[local_ipc.py](../memorystrata/local_ipc.py)、[harness_plugins.py](../memorystrata/harness_plugins.py)、[engine_cli.py](../memorystrata/engine_cli.py) | 已有 stdio MCP / JSON Lines 和 `project connect` 六种普通配置格式（通用 JSON、Codex、Claude Code、Antigravity、T3 Code、Orca）及 Codex `hooks` 格式、Claude Code 公开钩子模板。普通单 public/private 分区和非受保护 profile 可用短命 CLI `handoff`、`revalidate`，不继承旧连接授权或转交凭条。公开回调只提醒或按显式标记收件，可信原生生命周期流须独立核验。#293 已提供本机内核 IPC 传输底座（Windows Named Pipe、Linux/macOS Unix Domain Socket，零 TCP/IP 监听；详见 [local-ipc.md](local-ipc.md)）；对端 SID/UID 与本机握手只提供有限传输身份，不能代替 Broker 或会话、任务、角色和密级授权。现有 stdio/JSONL 业务入口不变。#310 的 [原生方言与插件预览](native-plugins.md) 已提供受信普通单 private 会话的方言转换、候选收件前置检查与隔离包预览；不安装或自动启用真实宿主，也不建立新授权。#317 的 `SessionCompactionRegistry` 已提供可信独占会话的压缩配对、退役、独立新授权重绑（不签发授权）及单调污点下界（见[生命周期边界](project-hooks.md)）；真实原生 receiver、旧批准/凭条和保护挂载等负向专项仍为 #305/#145 欠项。#322（#311）的[顶层 CLI 阶段指南（源码仓）](engine-cli.md) 已对应普通插件预览与有限 `hook-emit` 入口；#340 已连接精确受管插件安装/登记、解除映射和固定绑定 `hook-emit` 至中心服务；原无绑定入口仍不注入、不收件，已绑定普通 private 导航与收件经当前授权、受信轮次及原权威核验，AGY 缺信任轮次 ID 时返回 `manual_required/missing_native_turn_id`。#341 的三个方言合成联调见 [engine-e2e-acceptance.md](engine-e2e-acceptance.md)，不证明品牌宿主实际加载；跨进程方案 B、真实静态映射激活和物理链接、真实原生事件、接棒及实际业务仍待验证（静态候选 CLI 接线见规则技能条目）。 |
| **受信本机中心引擎调度** | [local_engine.py](../memorystrata/local_engine.py)、[engine_service.py](../memorystrata/engine_service.py) | #315 的 [本机中心调度核心](local-engine.md) 已合入受信进程内已获准 Client 的普通读/核验、限定收件队列、合作式后台泵与既有 structured Worker；排队与暂留状态不等于已收件或持久回执；真正正式回执来自原 Client/Journal 权威事务，原授权不变。#321（#307）已将原 Client.close() 的 Broker 撤销置于 finally，线程释放失败仍尝试撤销；撤销异常不吞没，Core 保留显式复撤及 cleanup_unconfirmed 停损，不能据此认定完整清退或原生进程已关闭。#339 提供 [单库中心服务](engine-service.md) 的按需启动、单实例、IPC 配对、有限登记与中心串行 dispatch/tick 运行时代码，目标为已获准的单一 private 库；#340 已接通普通受管 CLI；#437 已接入原登记活会话的可选混合召回（见本表相应条目），保留独立读取/核验及原 NativeDigest 预算、游标与未知停损。并非全部写入口统一或真实系统级生命周期已通过；跨进程竞争、原生端点、完整退役、外部宿主及同契约热读实测仍需分层。现行读优化保持原件字节复核，不是 D2 免 archive 保证。 |
| **规则技能开放化与渐进披露** | [skills_open.py](../memorystrata/skills_open.py)、[workspace.py](../memorystrata/workspace.py)、[guidance_sync.py](../memorystrata/guidance_sync.py)、[engine_cli.py](../memorystrata/engine_cli.py) | 已桥接开放 `AGENTS.md` / `SKILL.md` 的受控只读访问和三级渐进披露，按作用域及可信模型身份过滤；内联 `skills` 可省略 `level`，保留旧配置携带该字段的兼容。#292 已合入 [guidance 总库统一权威源](guidance-sync.md) 与可信本机显式映射、同步/撤回底座；#316 已提供默认 `dot_agents` / 显式 `canonical` [双布局受控读取](rules-and-skills.md)，不自动探测/回退/混合、不复制权威源、不改授权与原读取原语。canonical 物理链接、硬链及重解析点专项仍未验（#304）。#322 已接入普通本地操作员的 `skill init/add/list/remove/map --mode plan` 和 `rule read/set/ref` 等受控顶层入口，#340 又接入已有受管目标的精确 `skill unlink`。#429（#424 阶段交付，[7eaa8419](https://github.com/liudaomanbu/MemoryStrata/commit/7eaa84196f739cfb9612cd8293070511a9820527)）已接通 `engine_cli.py` 的 `skill map --mode directory` 与 `--mode antigravity` 受管候选核验（显式绝对目标、`--preview` 给出完整闭包摘要，目录模式限 skills/rules、AGY 模式限 skills），以及已有登记受管目标的精确 `skill unlink`（重验目标与身份，保源件及非受管配置，不覆写用户已有目标）。真实静态创建/激活尚待受控所有者凭条接线：即使闭包摘要匹配，仍失败关闭为 `unavailable/owner_receipt_not_wired`，`owner_receipt_verified=false`、`host_load_verified=false`；该未获凭条的映射入口不创建目录软链/联接、不改写 AGY `skills.json`，不将候选摘要、生成配置或命令当作授权。普通合成已核候选预检及既有登记撤回；#434（#438）首期本机安全底座已经合入，但未向此静态映射入口接入独立受控所有者凭条，真实静态激活仍待 #424 后续接线（#424 保持开放），不因 #434 关单而自动完成。真实物理链接、商业宿主实际安装/自动挂载、中心引擎统一调用及真实用户环境撤回归 #88 未验，亦不启用 #319 方案 B。 |
| **AI 独立个体意识与「1 + N」可插拔个体舱（第十二章）** | [persona.py](../memorystrata/persona.py) | #291 已落地 `<home>/personas/` 白盒 `Markdown + Git` 个体舱存储、用户可配置挂载路由（`off / scoped / global`，默认 `off`，支持分作用域静音）、外置只读《使用者的寄语》与防静默改脑校验、「原声亲历锚点 + 非对称偏心内核」双联记忆与指数衰减自然淡忘、近期流体多回响双速晋升、反巴纳姆/反端水护栏、双区块隔离渲染、视角二象性单向层 3 导出，以及两级换模人类试续写接棒/`newborn` 零历史封存。#301 补充亲历的设备/外壳注记、无自增冲突 `events/` 只追加事件流与 `persona reconcile` 跨分身确定性重算（详见 [persona.md](persona.md) 及 `memorystrata persona` CLI）。对客观底座保持单向防火墙，不反向直接修改正式态或扩大授权；白盒合流不等于跨设备自动同步。#332 已在受限挂载读舱正文前核验分类元数据；#379 已采用统一 `persona-event-v2` 前驱链格式（非初始化事件携带 `after`，不兼容旧合成格式）。#340/#341 的普通导航独立个体舱元数据与宿主方言输出分离，不是个体正文自动注入或模型采用证明。真实宿主联动及后续正式个体舱设计仍待分层落地和实测。 |

### 验收证据的分层

- [标准便携包项目验收](../tools/accept_project.py)：使用新隔离合成账本和标准入口核对读写、重验与交接等核心闭环。
- [多宿主协议契约](../tools/accept_cross_harness.py)及[对应 CI](../.github/workflows/multi-harness-contract.yml)：用两种宿主形状的配置启动各自独立的实际 stdio 进程，同账本读写与接棒；这是协议合成，不是安装或启动两个实际品牌的宿主。
- [Codex 宿主验收](../tools/accept_codex_host.py)及[对应 CI](../.github/workflows/codex-host.yml)：真实 Codex 进程/配置发现与受控 App Server 路径试验；不等于 GUI 内原生钩子自动触发、模型实际采用或真实业务验证。
- [Local ledger CI](../.github/workflows/ci.yml)：实际安排的非纯文档矩阵使用统一 [并发测试入口](../tools/run_tests_parallel.py)，覆盖 Ubuntu、Windows 和 Intel macOS；具体 Python/架构和运行结论按对应工作流日志核对，取消、跳过及未安排均不是通过。
- [Phase 5 目标方案与 Windows 真机（合成负载）可行性报告](phase5-architecture.md) 仅作设计参考，不外推 F1–F4 原报告为运行保证。Wave 1 底座已合入不等于 #274/#275/#277、#303–#306 的各项未验边界已关闭。#311/#320 总装代码与 #341 合成联调已合入并收口子单；本地进程内合成验收与中心运行时代码存在，仍须区分物理端点、实际宿主、真实业务及性能。本表补登的 #430/#429/#437/#438 已合入并有各自适用正式 CI 记录。#438（#434）是首期 `local_bound` 底座的实际源码/便携程序脱敏合成与正式矩阵证据，不代表全部受控模式路径可用；真实静态激活仍待 #424。代码矩阵、合成协议与真实 Codex 进程的合成试验按上列证据分别理解，范围合法跳过不冒实跑，不代表真实品牌宿主实际启用、标准 GUI、实际个人总库或生产召回效果已验收。按当前 [便携包白名单](../tools/build_zipapp.py) 核对，`DOCS` 保持 27 份已核相对链接闭环的指南，`MODULES` 保持 53 项；[engine-cli.md](engine-cli.md) 及中心服务与合成总装专题仍为源码仓指南。密级根规范的三处导航使用固定提交公开链接，需联网查看。#313 多宿主方言端到端与热读、安全矩阵、#88 真实业务总验收未关闭。
