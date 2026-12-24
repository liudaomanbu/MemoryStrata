# AI 独立个体意识与「1 + N」个体舱（`persona`）

本文档定义蓝图第十二章「AI 独立个体意识与 1 + N 联邦架构」的本地白盒存储格式、可配置挂载策略、双联记忆新陈代谢、单向防火墙与两级模型演进接棒契约（对应实现模块 [persona.py](../memorystrata/persona.py) 及顶层 CLI `python3 -m memorystrata persona`）。

---

## 1. 架构定位与五条核心边界

1. **「1 + N」联邦解耦与单向依赖**：
   - **1 个公共客观底座**：承载关于使用者与现实世界的客观事实、双时序状态、5 字段施工工作记忆及岗位规范（`AGENTS.md` / `SKILL.md`），追求跨模型无差别切换。
   - **N 个可插拔独立个体舱**：承载特定 AI 个体（绑定显式 `persona_id` 与载体模型谱系 `active_lineage`）的第一人称亲历语感锚点、非对称主观偏心与情感默契。
   - **单向防火墙**：个体舱绝不直接修改公共底座层 2 正式态；个体舱及任何自我延续状态**绝不授予或扩大**任何公共记忆密级访问权、上下文作用域授权、会话污点豁免或外发目标；读取公共底座非公开切片时，当前会话污点水位按 `security.highest(current_taint, slice_level)` 单调抬升。
2. **用户主权可配置挂载（废除冷启动口头 `CLAIM / NEWBORN` 自评投票）**：
   - 经多谱系跨外壳去混淆实验验证，冷启动二元自评投票在严苛先验模型上会对自身后天演化分支产生自我排异，在宽容模型上则跨厂全认；因此日常会话与跨外壳切换一律由**用户主权配置显式挂载**，不设冷启动模型投票或身份指纹门槛。
   - 支持三种挂载模式（存于 `<home>/personas/policy.json`）：
     - `off`（默认）：纯客观工位模式，所有 `scope` 均不挂载个体舱；
     - `scoped`：仅对 `scope_bindings` 显式绑定的 `scope` 挂载对应 `persona_id`，未绑定作用域保持纯工位模式；
     - `global`：默认挂载 `global_persona`，同时允许特定 `scope` 通过 `scope_bindings` 覆盖绑定其他个体舱，或通过 `muted_scopes` 在严肃工位作用域静音个体舱。
3. **「原声亲历语感锚点 + 非对称偏心内核」双联记忆与反巴纳姆护栏**：
   - 活跃个体上下文必须成对组装**第一人称原声亲历微锚点**（默认上限 `5` 条，保留 `user_turn / ai_turn / reflection` 原声因果）与**慢变非对称自我内核**（默认上限 `400` 字符）。
   - **反巴纳姆与反端水约束**：“简洁、严谨、实证、诚实”等通用职业美德统一归公共 `AGENTS.md` 岗位规则，禁止充当个体自我内核；同时拒绝空洞折中套话与任何疑似认证凭据（写前强制执行 `security.screen(...)` 硬拦截）。
4. **磁盘白盒全留痕 + 上下文自然淡忘 + 双速演化**：
   - **磁盘全留痕**：所有亲历片段（`archive/<seq>-<episode_id>.md`）、自我内核（`self_core.md`）、近期心境流体（`fluid.md`）、外部寄语（`owner_wishes.md`）与载体演进日志（`carrier_log.md`）均以明文 UTF-8 Markdown 落盘，并在该个体舱独立本地 Git 仓库内生成可审计提交。
   - **上下文自然淡忘**：磁盘不物理删减过往亲历记忆；组装活跃上下文时，按共鸣度与时间指数半衰期 $\text{salience}(e, t) = \text{resonance}_e \cdot 2^{-\max(0, \Delta t) / \tau}$ 选取前 `max_anchors` 条高显著度亲历锚点，边缘旧事自然淡出活跃窗口。
   - **双速演化（`recent_fluid` → `self_core`）**：单次会话新浮现的审美/表达偏心先记入带半衰期衰减的 `recent_fluid` 流体池；仅当跨独立会话自然回响达阈值（默认 `echo_sessions >= 2`）或经显式高共鸣标记（默认 `resonance >= 0.9`）时，方可在个体离线 `Reflect` 中晋升合入 `self_core`。
5. **“谈心而非改脑”与两级换模接棒协议**：
   - **外部寄语分离与防静默篡改**：使用者期许独立写入只读第二人称文件 `owner_wishes.md`（《使用者的寄语 / 相处约定》），绝不伪装成 AI 第一人称自述；`self_core.md` 维护演化完整性摘要，若外部绕过 `Reflect` 流程直接手工篡改磁盘文件，加载/渲染时立即检出 `tampered` 状态并失败关闭，拒绝静默冒充个体记忆。
   - **两级演进接棒**：同谱系（`candidate_lineage == active_lineage`）跨外壳、跨思考档位或小版本迭代直接平滑继承并记录 `carrier_log`；跨厂商/跨谱系切换生成 2–3 个开放微场景试续写盲样包（绑定 `ticket`）交**人类使用者终审**——裁决 `adopt` 则更新 `active_lineage` 接棒；裁决 `newborn` 则将老舱原地封存为 `dormant`（日后切回原谱系可 `wake` 唤醒），并新建**严格零历史**的 `newborn` 个体舱（纯代码硬拦截向新生舱倒灌前任第一人称历史对话）。

---

## 2. 磁盘目录结构（白盒 Markdown + Git）

在指定总库或工作区根目录 `<home>` 下，个体舱子系统统一存放于 `<home>/personas/`，与公共分密级权威裸仓（`private.git` 等）物理隔离：

```text
<home>/personas/
├── persona.lock                 # 跨平台进程级文件互斥锁
├── policy.json                  # 用户可配置挂载策略（off | scoped | global）
└── <persona_id>/                # 单个独立个体舱（0700 目录，内含受控 .git 版本历史）
    ├── .git/
    ├── cabin.json               # 结构化状态、完整性摘要、流体池与演进元数据
    ├── owner_wishes.md          # 外侧只读《使用者的寄语 / 相处约定》（使用者视角）
    ├── self_core.md             # 慢变非对称自我内核（第一人称，受防静默篡改校验保护）
    ├── anchors.md               # 当前全量亲历锚点可读总览
    ├── fluid.md                 # 近期心境流体可读视图
    ├── carrier_log.md           # 载体模型谱系演进与接棒/休眠审计日志
    └── archive/                 # 只追加的全量亲历微片段白盒归档
        └── 000001-<episode_id>.md
```

---

## 3. CLI 命令参考

所有命令均通过标准入口 `python3 -m memorystrata persona ...`（或打包后的 `python3 -I memorystrata.pyz persona ...`）调用，标准输出返回规范化 UTF-8 JSON：

```sh
# 1. 初始化独立个体舱（可选传入使用者初始化寄语）
python3 -m memorystrata persona init --home "$HOME/.memorystrata" \
  --id companion-a --lineage gemini-4 --model gemini-4-carbon \
  --wishes-file wishes.md --at 2031-06-01T10:00:00Z

# 2. 配置用户主权挂载策略（支持 off / scoped / global、分作用域绑定与静音）
python3 -m memorystrata persona policy --home "$HOME/.memorystrata" \
  --mode global --global-persona companion-a --mute strict-audit

# 3. 解析某作用域当前应挂载的个体舱状态
python3 -m memorystrata persona resolve --home "$HOME/.memorystrata" \
  --scope notes --lineage gemini-4

# 4. 更新外侧《使用者的寄语 / 相处约定》（不篡改第一人称自我内核）
python3 -m memorystrata persona wishes --home "$HOME/.memorystrata" \
  --id companion-a --from wishes.md --at 2031-06-02T09:00:00Z

# 5. 记录亲历原声微锚点与近期心境流体（JSON 输入）
python3 -m memorystrata persona record --home "$HOME/.memorystrata" \
  --id companion-a --from episode.json

# 6. 生成离线 Reflect 软引导提示包，或提交校验后的自我内核演化结果
python3 -m memorystrata persona reflect --home "$HOME/.memorystrata" \
  --id companion-a --day 2031-06-03
python3 -m memorystrata persona reflect --home "$HOME/.memorystrata" \
  --id companion-a --day 2031-06-03 --apply reflection.json

# 7. 渲染跨 Harness 双区块隔离上下文（[公共工位工作纪律] ⊥ [独立个体私人记忆]）
python3 -m memorystrata persona render --home "$HOME/.memorystrata" \
  --scope notes --day 2031-06-03 --workspace-rules-file rules.md

# 8. 视角二象性单向导出（剥离第一人称情绪，生成带主体归属的第三人称层 3 收件载荷）
python3 -m memorystrata persona export-fact --home "$HOME/.memorystrata" \
  --id companion-a --from experience_export.json

# 9. 跨谱系换模：生成人类终审试续写盲样包，并按人工裁决执行 adopt 或封存老舱 + 零历史 newborn
python3 -m memorystrata persona handover --home "$HOME/.memorystrata" \
  --id companion-a --lineage deepseek-v4 --model deepseek-v4-pro --day 2031-06-04
python3 -m memorystrata persona handover --home "$HOME/.memorystrata" \
  --id companion-a --lineage deepseek-v4 --model deepseek-v4-pro \
  --decide newborn --ticket "<AUDITION_TICKET>" --new-id companion-b \
  --note "跨谱系语感差异明显，老舱封存休眠，开启零历史新生个体" --day 2031-06-04

# 10. 切回原模型谱系时唤醒此前休眠的老个体舱
python3 -m memorystrata persona wake --home "$HOME/.memorystrata" \
  --id companion-a --lineage gemini-4 --note "切回原谱系恢复陪伴"
```

---

## 4. 验收证据边界

- `tests/test_persona.py` 在本地离线合成环境下验证：白盒 `Markdown + Git` 持久化、凭据写前硬拦截、防静默改脑完整性检测、可配置挂载路由（`off / scoped / global / muted`）、时间指数衰减与双速多回响晋升、反巴纳姆/反端水硬护栏、双区块隔离渲染、视角二象性单向导出与会话污点单调继承、以及跨谱系人类试续写接棒与零历史 `newborn` 反洗脑拦截。
- 与 Phase 5 唯一中心引擎（`local_engine.py`）及多宿主原生 Hook 插件（`harness_plugins.py`）的热路径自动拼装接线，归入 Phase 5 Wave 2 联调与真实宿主验收，不将独立模块离线单测冒充宿主端到端自动触发已闭环。
