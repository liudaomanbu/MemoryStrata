# MemoryStrata · Agent 协作与架构硬护栏

> 本文件面向所有参与本仓库开发、评审与排期的 AI Agent / Harness（Codex、Antigravity、Claude Code、T3 Code、Orca 等）。开工前请先阅读本文件与 [架构总纲](docs/architecture.md)；涉及详细规则时按需查阅 [完整架构蓝图 v2.10.25](docs/blueprint/architecture-blueprint-v2.10.25.md)。

## 1. 项目北极星定位

MemoryStrata 是**独立于不同 LLM 和执行外壳（Harness）、但适配各个 LLM 和 Harness 的个人本地白盒底层记忆系统**。

- **“单机型”指单机本地运行**（本地主权、不依赖云端托管、暂缓多端同步），**不是**“与 AI 隔离的独立封闭桌面应用”。
- 核心目标：个人在一台设备上掌握记忆数据与访问策略，不同模型与编程/对话外壳共享同一套持久记忆、工作记忆断点与规则技能，切换工具不丢上下文、长期事实可溯源原件、高敏内容硬隔离。

## 2. 不可违背的 5 条底层公理

1. **开放规范白盒唯一事实源**：当前首选 Markdown + Git；SQLite 仅作可丢弃的派生索引（除非完成迁移验收并切换唯一写入口）。禁止闭源黑盒或不可审计隐状态作为事实源。
2. **白盒与自动智能正交**：白盒保证主权、可审计与可回滚；自动智能负责低摩擦抽取、整理与按需召回。
3. **文本粒度与时间状态正交**：长文档与短事实均可处于当前有效或已闭合历史态，不以长短分类。
4. **失效即时间区间闭合（与投影勘误严格区分）**：真实世界状态变化闭合 `[valid_from, valid_to)` 保留历史；抽错/误录直接删除或对照原件更正重建，绝不制造伪历史，勘误动作本身只追加记入层 3。
5. **原始凭证为最高权威**：层 2 结构化记忆与层 1 引导视图均为层 3 原始凭证的可重建投影。严禁脱离原件反复改写旧摘要导致漂移；严禁复合综合页级联互引（反回音室）；人类终审决策以语义自包含快照留存层 3，全量重建必须 100% 确定性复现。

## 3. 方向红线与明确非目标（Non-Goals）

为防止再次发生 [Issue #196](https://github.com/liudaomanbu/MemoryStrata/issues/196) 记录的方向偏差，以下红线须严格遵守：

1. **严禁将 `desktop/windows/` 扩写为无 AI / 无 Harness 的独立封闭应用**
   - `desktop/windows/` 独立应用线已冻结，不再新增菜单、独立查询/录入功能或将其提升为根 `README.md` 主入口。
   - 人工审阅、确权、停用与备份恢复只应作为**挂载在同一核心工作区上的轻量控制面**（收敛回核心控制面/`memorystrata/console.py` 或同账本薄 UI），禁止另起独占绑定与隔离账本。
2. **严禁将「问题 2：跨 Harness 适配层」绑死在单一宿主（如仅 Codex）**
   - 保持 stdio MCP + JSON Lines 作为宿主中立核心协议，将宿主差异收敛到**薄适配器层**；
   - 生命周期钩子、上下文压缩重验与宿主 CI 应抽象为宿主中立契约，并覆盖多个主流 Harness（Codex、Claude Code、Antigravity、T3 Code、Orca 等）；
   - `rules` / `skills` 面向开放规范 `AGENTS.md` + `.agents/skills/`（`SKILL.md`）演进，且**规则与技能与保密等级彻底解耦**（不按密级绑定技能）。
3. **严禁滑向“高摩擦手工逐条审批”或堆砌脆弱正则**
   - 遵循**「硬护栏 + 目标导向软引导」**：安全隔离、确权闸门与最小机器元数据维持纯代码硬约束；抽取取舍、噪音过滤与正文表达采用目标导向软引导，避免无休止堆叠脆弱规则。
   - 日常维护优先走低摩擦后台整理 + 对话顺手核实（通道 1）+ 注意力预算精选推送（通道 2），不以手工桌面终端替代自动收件闭环。
4. **严禁持续派生新的外围只读合成评测 / 盲标 / 测量脚手架淹没主线**
   - 新增工具须直接服务当前核心主线或定位真实核心缺陷，不围绕已有接口反复叠加离线统计/格式化脚本。
5. **安全、可信度与公开仓铁律**
   - **可查不等于可照做**：待核（`pending` / `verify_change`）、拒绝（`denied`）、争议（`disputed`）或权限不足（`permission_required`）时，绝不以旧值代答或放行执行；采信前须经 `memory_check`。
   - **禁止把未知填成 0，禁止无实测依据编造概率或自动转正门槛**；人工确权与可信度概率分离，AI 无权撤销人工终审。
   - **公开仓库隐私底线**：绝不提交真实业务原文、个人信息、凭据、授权记录、私人机器路径或原始日志；全部示例与测试仅使用脱敏合成数据。
6. **当前阶段明确暂缓（不纳入当前主线验收）**
   - 问题 3（多终端自动同步）；
   - 模型严重降智旁路自动识别（[Issue #245](https://github.com/liudaomanbu/MemoryStrata/issues/245)，已剥离个体意识指纹逻辑并先行冻结）；
   - 重型云端/常驻外部数据库服务或仿生遗忘物理删库。
   - *注：蓝图第十二章（AI 独立个体意识与「1 + N」个体舱）已于 2026-12-24 经仓库所有者基于专项实测拍板解冻（[Issue #290](https://github.com/liudaomanbu/MemoryStrata/issues/290)），必须严守「1 + N 单向防火墙、用户可配置显式挂载（零冷启动模型投票）、磁盘白盒全留痕 + 上下文自然淡忘、禁静默改脑及新生零历史反洗脑」硬护栏。*
7. **严禁以过度分段卡口拖慢落地节奏（谨慎最多只针对编程实现设计）**
   - **整体落地节奏总原则**：工程上的谨慎与严密审查**最多只针对具体的编程实现设计**（并发锁序、状态机一致性、账本完整性、防幻觉写脏数据与边界 Bug），**绝不用于把落地推进步骤层层切片、搞多阶段挤牙膏式分段审批**。功能推进应加快进度，直奔**端到端真实可用闭环**（如连接、在线读与自动收件一步打通），禁止人为拆出“先无正文状态空壳 → 另批只读 → 再另批写入”等多轮空转审批门禁（[Issue #196 拍板](https://github.com/liudaomanbu/MemoryStrata/issues/196#issuecomment-8089203460)）。
   - **同系统账号日常宿主信任基线**：用户显式绑定接入的本机日常 AI 宿主（Antigravity、Claude Code、Codex 等）运行在同一操作系统用户下，本就具备本地文件访问权限；按 [docs/isolation.md](docs/isolation.md) 既有边界视为**同账号受信本地客户端**，禁止将同账号已绑定的本地 Hook 当作零信任敌对内鬼叠床架屋（安全重点聚焦于单写串行、防模型误操作/幻觉污染账本及高敏分区显式隔离）。

## 4. 文档按需导航（修改代码前请先查阅对应章节）

| 场景 / 子系统 | 必读文档 |
| :--- | :--- |
| 全局概念、架构边界、模块与缺口对照 | [docs/architecture.md](docs/architecture.md) |
| 多设备 / 多账户并行协作、定时巡检与自动合并门禁 | [docs/collaboration.md](docs/collaboration.md) |
| 详细概念模型、双时序、争议态、跨密级、可信度与 §9.9 跨外壳契约 | [docs/blueprint/architecture-blueprint-v2.10.25.md](docs/blueprint/architecture-blueprint-v2.10.25.md) |
| 存储契约、Markdown+Git 发布、恢复与迁移 | [docs/authority.md](docs/authority.md)、[docs/recovery.md](docs/recovery.md)、[docs/compatibility.md](docs/compatibility.md) |
| 项目接入协议、MCP/JSONL 接口、工作记忆与任务 | [docs/project-api.md](docs/project-api.md)、[docs/workspace.md](docs/workspace.md)、[docs/project-trial.md](docs/project-trial.md) |
| 保密隔离、访问边界与可选宿主钩子 | [docs/access.md](docs/access.md)、[docs/isolation.md](docs/isolation.md)、[docs/project-hooks.md](docs/project-hooks.md) |
| 后台消化、收件、召回与可信度校准 | [docs/worker.md](docs/worker.md)、[docs/intake.md](docs/intake.md)、[docs/recall.md](docs/recall.md)、[docs/calibration.md](docs/calibration.md) |
| AI 独立个体意识与「1 + N」可插拔个体舱（第十二章） | [docs/persona.md](docs/persona.md) |

> 注意：`docs/blueprint/evolution-log.md` 仅为历史演变归档，包含已被后续版本废除的旧设计，**切勿当作现行规范引用**。

## 5. 开发、测试与协作规范

- **常用本地验证命令**：
  ```sh
  python3 -m memorystrata doctor
  python3 -m unittest discover -s tests -v
  python3 -m memorystrata demo --git
  python3 -I tools/build_zipapp.py dist/memorystrata.pyz
  python3 -I tools/accept_project.py --program dist/memorystrata.pyz
  ```
- **中文协作与独立署名**：Issue、PR 标题/正文、进度评论与阶段决策统一使用中文（代码标识、命令、错误原文与 CI 链接保留原样）。不同 AI 会话在 Issue / PR 留言时，须在顶行使用各自唯一的会话标识并注明模型名称（如 `记录者：<会话唯一ID>（<模型名称>）`），便于追溯责任边界与模型表现。
- **证据分层如实记录**：本机合成测试、正式 CI、真实宿主、标准 GUI 与真实业务场景须分开报告，不用一类通过代替另一类验收。
- **提交 Issue / PR 前必做架构一致性自检**：
  - [ ] 是否保持 LLM / Harness 无关，且未向孤立的 `desktop/windows/` 独立应用扩张？
  - [ ] 若涉及宿主适配、规则或技能，是否避免锁死单一宿主并朝开放标准（MCP / `AGENTS.md` / `SKILL.md`）收敛？
  - [ ] 是否避免了高摩擦手工替代自动闭环，或无必要的外围只读脚手架派生？
  - [ ] 若涉及设计评审或拆单排期，是否将谨慎聚焦于编程实现设计、直接推进端到端可用闭环，避免对同账号受信宿主过度设卡或人为切分多轮分段审批？
  - [ ] 是否确保未泄露真实业务数据、隐私、凭据或本机路径？
