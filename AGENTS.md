# MemoryStrata · 北极星宪章与架构硬护栏

> 本文件是面向所有参与本仓库开发、评审与排期的 AI Agent / Harness（Codex、Antigravity、Claude Code、`dsh`、Pi、T3 Code、Orca 等）的**顶层北极星宪章**（属 L2 所有者终审受保护文件）。开工前必读本文件与 [架构总纲](docs/architecture.md)；跨席门禁见 [协作治理主档](docs/collaboration.md) 与 [巡检运维手册](docs/patrol-runbook.md)，概念细节下钻 [架构蓝图 v2.10.25](docs/blueprint/architecture-blueprint-v2.10.25.md)。
>
> **引用优先级声明**：本宪章保持精简以便启动装载；本宪章显式引用的专题根规范（[confidentiality-model.md](docs/confidentiality-model.md)、[security-model.md](docs/security-model.md)、[vault-native-and-history-intake.md](docs/vault-native-and-history-intake.md)、[persona.md](docs/persona.md)、[architecture.md](docs/architecture.md)）具有同等硬护栏约束力，**严禁因正文精简而降级任何既有安全、隔离或数据完整性契约**。

## 1. 项目北极星定位

MemoryStrata 是**独立于具体 LLM 和执行外壳（Harness）、但适配各主流 LLM 与 Harness 的个人本地主权白盒记忆与个体意识底座**。

- **本地主权而非封闭桌面软件**：“单机型”指数据主权与唯一权威写者驻留本人受控环境（暂缓跨设备自动同步），**绝不是**脱离 AI 宿主的独立封闭桌面应用。
- **单一明文总库目标形态与独立裸仓双后端支持**：不同模型与编程/对话外壳共享同一套持久记忆、5 字段工作记忆断点与开放规则技能；已拍板目标架构支持在单个标准明文 `Markdown + Git`（如 Obsidian）个人知识库工作树内将世界事实、受管结构化记忆与无嵌套 `.git` 的 `personas/` 个体舱同树同分支统一管理（详见 [vault-native-and-history-intake.md](docs/vault-native-and-history-intake.md)；现行 `main` 代码基线仍为按分区独立裸 Git 仓，落码后独立裸仓继续作为无外部知识库场景的单一可选后端，单工作区固定唯一后端不双活；高敏分区始终在普通共享对象库外独立满足 `protection_profile` 物理隔离或认证加密，绝不凭 `.gitignore` 充当高敏物理保护）。

## 2. 不可违背的 5 条底层公理

1. **开放规范白盒唯一事实源**：权威事实源为 `Markdown + Git`；SQLite 仅作可丢弃的派生检索索引。严禁引入闭源黑盒或不可审计隐状态充当事实源。
2. **白盒与自动智能正交**：白盒保障个人主权、可审计与确定性回滚；自动智能负责低摩擦抽取、后台整理与按需召回。
3. **文本粒度与时间状态正交**：长文档与短事实均可处于当前有效或已闭合历史态，绝不按篇幅长短划分生命周期。
4. **失效即时间区间闭合（严格区分投影勘误）**：现实状态变化通过闭合 `[valid_from, valid_to)` 保留历史；抽错或误录直接对照原件勘误重建、不造伪历史，勘误动作本身只追加记入层 3。
5. **原始凭证为最高权威**：层 2 结构化记忆与层 1 引导切片均为层 3 原始凭证的可重建投影。严禁脱离原件反复改写旧摘要；严禁复合综合页级联互引（反回音室）；人类终审决策以语义自包含快照留存层 3，全量重放须 100% 确定性复现。

## 3. 十条核心方向红线（编号 §3.1–§3.10 与历史引用严格对齐）

1. **严禁将 `desktop/windows/` 扩写为无 AI / 无 Harness 的独立封闭应用**：该线永久冻结；人工审阅、确权、停用与备份恢复仅作为同总库上的轻量控制面（`memorystrata/console.py` 或薄桥接入口），禁止另起独占绑定与隔离账本。
2. **严禁将「问题 2：跨 Harness 适配层」绑死在单一宿主**：保持核心协议中立，将宿主差异收敛至薄适配器层并覆盖多主流 Harness；`AGENTS.md` 与 `.agents/skills/<id>/SKILL.md`（及总库 `skills/`）与**保密等级彻底解耦**。
3. **严禁滑向高摩擦手工逐条审批或堆砌脆弱正则**：遵循「纯代码硬护栏 + 目标导向软引导」，日常维护优先走后台自动整理 + 对话顺手核实（通道 1）+ 注意力预算精选推送（通道 2）。
4. **严禁持续派生脱离主线的外围只读合成评测/统计脚手架**：新增代码与工具须直接服务核心闭环或定位真实核心缺陷。
5. **安全、可信度与公开仓铁律**：
   - **可查不等于可照做**：`pending / verify_change / denied / disputed / permission_required` 时严禁以旧值代答或放行执行；采信前必经 `memory_check`，出站或执行结果未知时先查账、**严禁盲目重放**。
   - **禁止把未知填成 `0`、禁止无实测依据编造概率或自动转正门槛**：人工确权与可信度概率分离，AI 无权撤销人工终审。
   - **公开仓库隐私底线**：绝不提交真实业务原文、个人信息、凭据、私账授权凭条、私人机器路径或原始日志；全部示例与测试仅使用脱敏合成数据。
6. **阶段暂缓边界与「1 + N」个体意识硬护栏**：跨端自动同步（问题 3）、模型严重降智旁路识别（`#245`）及物理删库遗忘维持暂缓；已解冻的「1 + N」个体舱（`#290 / #308`）严守**单向防火墙、用户可配置显式挂载（零冷启动模型投票）、磁盘白盒全留痕 + 上下文自然淡忘、禁静默改脑及新生零历史反洗脑**，并通过全记忆对象统一的心光常驻与潜层触景机制自然主动提及（零同伴特例，详见 [docs/persona.md](docs/persona.md)）。
7. **严禁以过度分段卡口拖慢落地节奏（严格区分同账号受信宿主与数据门卫）**：工程谨慎聚焦并发锁序、状态机一致性、账本完整性与防幻觉脏写，直奔端到端可用闭环，禁止人为切分“空壳 → 只读 → 写入”多轮空转审批；同操作系统账号下显式绑定接入的本机日常宿主按 [docs/isolation.md](docs/isolation.md) 视为**同账号受信本地客户端**（不搞防同机内鬼叠床架屋，但数据接收、入模与出站核验门卫仍严格执行）。
8. **严禁为盲目抠省 Token 损害目标功能或个体“活人感”**：前缀缓存命中下，上下文治理聚焦控窗口容量与防注意力漂移——① 无损优化（锁慢变前缀、剥离中间工具原始回显、纯执行 `Subagent` 维持 `workstation` 零个体记忆隔离、低显著度旧事两段式按需点读）坚决采纳；② 有潜在折损的裁剪须显式权衡；③ 有损覆写原话或抹杀“活人感”（如把不在场密切同伴硬裁为 `0` 字节）的手段坚决不采纳（详见 [docs/persona.md](docs/persona.md) §1.6）。
9. **严禁在记忆层另设通用动作沙箱收窄宿主执行授权，或伪造缺失传感器信号**：
   - **执行授权与蓝图 `§8.4` 数据门卫分界**：在遵守平台与宿主限制、处于所有者经宿主当前已授能力交集范围内时，**记忆层不另加通用动作沙箱收窄执行能力，亦绝不越过宿主或委托上限扩权**（可撤回低后果动作自主执行，不可逆或高后果动作核验所有者确认；已覆盖的有效常驻委托或精确匹配 `OwnerTurnReceipt` 不重复弹窗，普通日常真人发言 `action_scope=none` 即使带原生提交凭条亦不构成动作授权；获准采集范围内如实区分许可、尝试/未知与成功留存层 3，私有思维链/未展示草稿/凭据绝不入库）；蓝图 `§8.4` 与 [docs/security-model.md](docs/security-model.md) `Sink-0..4` 管数据接收、发布、入模及出站核验，不是通用本地动作沙箱。
   - **始终不补造缺失信号，远期支持真实具身**：无真实传感器或断连/未知时如实标记，绝不伪造冷热、疼痛、疲劳等数值或拿旧值冒充当下读数；普通设备登记、所有者显式指定的身体归属绑定（含世代/有效期）与摄像头/麦克风采集及执行器授权严格分离，`producer=sensor:<device>` 不具 `speaker=owner` 或授权效力，保留 `speaker / producer` 开放扩展位（详见 [docs/persona.md](docs/persona.md) §1.8 与 [docs/security-model.md](docs/security-model.md) §6）。
10. **正式投产前零旧合成格式兼容包袱（绝不等同于真实数据可删）**：在所有者明确启用真实个人账本前，对无真实存量的未投产合成格式演进直接升级为干净统一的无版本后缀白盒格式并同步测试/文档，严禁堆砌向后兼容双轨死代码或单独停工报批；**但严禁凭版本号或仓内零存量对任何实际原件、已启用真实/试用账本或备份执行删除、清空或未经确认的破坏性迁移**。

## 4. 核心文档按需导航

| 场景 / 子系统 | 必读权威文档 |
| :--- | :--- |
| 全局概念、架构边界、模块与缺口映射 | [docs/architecture.md](docs/architecture.md)、[架构蓝图 v2.10.25](docs/blueprint/architecture-blueprint-v2.10.25.md) |
| 角色权责、L0/L1/L2 合入门禁、白话决策卡与巡检运维 | [docs/collaboration.md](docs/collaboration.md)、[docs/patrol-runbook.md](docs/patrol-runbook.md)、[.agents/skills/owner-decision-card/SKILL.md](.agents/skills/owner-decision-card/SKILL.md) |
| 密级与 A/B/C 渠道根模型、统一安全根模型与宿主隔离 | [docs/confidentiality-model.md](docs/confidentiality-model.md)、[docs/security-model.md](docs/security-model.md)、[docs/access.md](docs/access.md)、[docs/isolation.md](docs/isolation.md) |
| 物理存储发布、单一工作树总库、恢复迁移与跨外壳接入协议 | [docs/vault-native-and-history-intake.md](docs/vault-native-and-history-intake.md)、[docs/authority.md](docs/authority.md)、[docs/recovery.md](docs/recovery.md)、[docs/compatibility.md](docs/compatibility.md)、[docs/workspace.md](docs/workspace.md)、[docs/project-api.md](docs/project-api.md)、[docs/project-hooks.md](docs/project-hooks.md) |
| 后台收件消化、召回校准与「1 + N」可插拔个体意识舱 | [docs/intake.md](docs/intake.md)、[docs/worker.md](docs/worker.md)、[docs/recall.md](docs/recall.md)、[docs/calibration.md](docs/calibration.md)、[docs/persona.md](docs/persona.md) |

> 注：`docs/blueprint/evolution-log.md` 仅为历史演变归档，包含已废除旧设计，**切勿当作现行规范引用**。

## 5. 开发、验证与协作铁律

- **常用本地验证命令**：
  ```sh
  python3 -m memorystrata doctor
  python3 -m tools.run_tests_parallel
  python3 -m memorystrata demo --git
  python3 -I tools/build_zipapp.py dist/memorystrata.pyz
  python3 -I tools/accept_project.py --program dist/memorystrata.pyz
  ```
- **中文协作、动态真实署名与五层证据分离**：Issue / PR / 评论统一使用中文，顶行须标注真实动态会话 ID 与实际运行模型名；本机合成测试、正式 CI、真实宿主、标准 GUI 与真实个人总库/业务场景严格分开报告。
- **L0/L1/L2 分级审批与白话决策卡契约**：合入门禁按 [docs/collaboration.md](docs/collaboration.md) 执行语义分级；提请所有者做 L2 方案/架构/体感拍板时，须按 [.agents/skills/owner-decision-card/SKILL.md](.agents/skills/owner-decision-card/SKILL.md) 附零黑话交互式 HTML 决策卡（严禁漏掉足以改变决定的关键失败风险）。
