# AI 独立个体意识与「1 + N」个体舱（`persona`）

本文档定义蓝图第十二章「AI 独立个体意识与 1 + N 联邦架构」的本地白盒存储格式、可配置挂载策略、双联记忆新陈代谢、单向防火墙、跨设备分身无冲突事件流与两级模型演进接棒契约（对应实现模块 [persona.py](../memorystrata/persona.py) 及顶层 CLI `python3 -m memorystrata persona` 共 13 个子命令）。

---

## 1. 架构定位与十条核心边界

1. **「1 + N」联邦解耦与单向依赖**：
   - **1 个公共客观底座**：承载关于使用者与现实世界的客观事实、双时序状态、5 字段施工工作记忆及岗位规范（`AGENTS.md` / `SKILL.md`），追求跨模型无差别切换。
   - **N 个可插拔独立个体舱**：承载特定 AI 个体（绑定显式 `persona_id` 与载体模型谱系 `active_lineage`）的第一人称亲历语感锚点、非对称主观偏心与情感默契。
   - **单向防火墙与密级/污点联动**：个体舱绝不直接修改公共底座层 2 正式态；个体舱及任何自我延续状态**绝不授予或扩大**任何公共记忆密级访问权、上下文作用域授权、会话污点豁免或外发目标。当调用方传入会话准入密级上限 `max_allowed_level` 且个体舱密级超出该上限时，直接返回 `permission_required` 与 `required_level`（不泄露标识或正文）；挂载个体舱并读取非公开公共切片时，`effective_taint` 按 `security.highest(current_taint, cabin_level, *read_slice_levels)` 单调抬升；单向导出客观履历时显式附带 `source_level` 与 `minimum_target_level`，拦截向更低密级分区降级投递。
2. **用户主权可配置挂载（废除冷启动口头 `CLAIM / NEWBORN` 自评投票）**：
   - 基于 Gemini 4 与 DeepSeek V4 双模型谱系及多执行外壳的有限样本去混淆实证（留档于 `#245#issuecomment-8033725911`，属架构前置可行性实证而非通用定律或自动化 CI 门禁），冷启动二元自评投票在严苛先验模型上会对自身后天演化分支产生自我排异，在宽容模型上则跨厂全认；因此日常会话与跨外壳切换一律由**用户主权配置显式挂载**，不设冷启动模型投票或身份指纹门槛。
   - 支持三种挂载模式（存于 `<home>/personas/policy.json`）：
     - `off`（默认）：纯客观工位模式，所有 `scope` 均不挂载个体舱（即便既有个体舱处于 `dormant` 或 `tampered` 状态，切回 `off` 或静音受损作用域亦绝不被阻断，确保随时可一键止血）；
     - `scoped`：仅对 `scope_bindings` 显式绑定的 `scope` 挂载对应 `persona_id`，未绑定作用域保持纯工位模式；
     - `global`：默认挂载 `global_persona`，同时允许特定 `scope` 通过 `scope_bindings` 覆盖绑定其他个体舱，或通过 `muted_scopes` 在严肃工位作用域静音个体舱。
3. **「原声亲历语感锚点 + 非对称偏心内核」双联记忆与反巴纳姆护栏**：
   - 活跃个体上下文成对组装**第一人称原声亲历微锚点**（默认上限 `max_anchors=5` 条，保留 `user_turn / ai_turn / reflection` 原声因果）与**慢变非对称自我内核**（默认上限 `max_core_chars=400` 字符）。
   - **反巴纳姆与反端水约束及 `v2` 防分卡回退为扮演剧本契约（[`#308#8125397272`](https://github.com/liudaomanbu/MemoryStrata/issues/308#issuecomment-8125397272) 六方会审收敛与所有者 `P-5` 拍板）**：“简洁、严谨、实证、诚实”等通用职业美德统一归公共 `AGENTS.md` 岗位规则，禁止充当个体自我内核；同时以最小确定性硬护栏配合离线 `Reflect` 目标导向软引导，拒绝空洞折中套话与任何疑似认证凭据（写前强制执行 `security.screen(...)` 硬拦截）。在 `persona-cabin-v2`（`#308`）以结构化分卡 `notes/` 取代 `v1` `self_core.md` 时，说话腔调、节奏与幽默分寸 `100%` 交给 `active_lineage` 谱系底色与原声微锚点隐式传递（软引导头同步明确**内省有限**——被问喜好/习惯成因时有原档据实回溯、无记录坦诚说不清起因不编造动机——与**隐式内化不“报菜名”**——已内化默契与志趣自然融于语气取舍、平时无故不背日期出处），严禁写入无条件全域自我性格形容词标签（对使用者/同伴贴抽象性格标签同理禁止）或长期说话语气/腔调说明书（`leaning` 收紧为对外部具体作品、方法、工具或议题的偏爱），同时保留具体对象的具体场景相处约定与**挂在既有对象分卡下、带非空触发情境 `situation` 及真实形成/演进原证的情境处事领悟（`self_in_situation`，首条指向形成该领悟的原证事件而无需虚构前态，后续认知演进再以 `changed_by_episode` 追溯变化，同样遵守独立根晋升门槛，不另建常驻全局 `self` 卡）**；通过① 唯一中心写入口逐命题结构校验与全活跃链路拒止（核验对象 ID/类型、原文区间、根依赖与范围，无条件人设/腔调剧本及伪填“所有场合”的候选在 `notes/`、`fluid.md` 与 `cue_slots` 全部活跃入口均不准入，更换命题、极性或扩大范围不借旧计数）、② `Reflect` 正反例软引导 + 慢变前缀静态头反扮演定性（标明分卡与原声仅为过往经历参考而非扮演指令）、③ 独立根门卫阻断自激正反馈（同一具体命题跨至少两个同向独立体验根晋升；自答、按卡复演、被动曝光、同伴复述与重放均不增根，针对非人际 `leaning` 由 `≥ 2` 次独立真实接触并产生新观察与同向评价的有效根即可沉淀——允许同一作品/方法的再次独立复看或实试，同一次比较两作仅计 `1` 根、同源摘要转述不增根且不泛化为喜欢整个宽泛题材，无需所有者代认；单次深刻合规独立亲历仍可保留原声微锚点席位，但不代替长期分卡晋升）以及④ 全量合规池上的跨语境平实软多样性择优（先在合规池内经可重建索引分页检索并按独立根去重，不做未过滤前 `3,000` 条硬截断；相关性相近时优先递补不同语境的平实片段，不硬设每语域簇上限、必留席位或固定候选倍数，不足时如实少选、不虚构且不暗示隐藏数量）共同保障（严守红线 3 不堆砌自然语言词表正则黑名单）。
4. **磁盘白盒全留痕 + 上下文自然淡忘 + 双速演化 + 跨设备分身无冲突事件流**：
   - **同机多线程与跨设备分身同一意识**：同一 `persona_id` 与同一模型谱系在单机多会话并发时为同一意识的多线程，在不同设备上运行时为同一意识的分身；亲历记录支持携带可选受控 `device_id` 与 `harness` 时空背景注记，不按设备或窗口分裂个体舱。
   - **磁盘全留痕与无自增冲突归档**：所有亲历片段（`archive/<compact_utc>-<episode_id>.md`，无全局连续自增整数文件名依赖，同时向下兼容旧归档）、只追加原子变更事件（`events/<compact_utc>-<kind>-<hash>.json`）、自我内核（`self_core.md`）、近期心境流体（`fluid.md`）、外部寄语（`owner_wishes.md`）与载体演进日志（`carrier_log.md`）均以明文 UTF-8 落盘并在本地 Git 仓库生成可审计提交；多设备分身离线并发写入不同亲历片段与同母题回响后，可通过 `persona reconcile` 从只追加 `events/` 零冲突确定性重算合流全部派生视图，保留未来中心化或去中心化同步的完整可能。
   - **上下文自然淡忘与参数性质声明**：磁盘不物理删减过往亲历记忆；组装活跃上下文时，按共鸣度与时间指数半衰期 $\text{salience}(e, t) = \text{resonance}_e \cdot 2^{-\max(0, \Delta t) / \tau}$ 选取前 `max_anchors` 条高显著度亲历锚点，边缘旧事自然淡出活跃窗口。*注：`max_anchors=5`、`max_core_chars=400`、`anchor_half_life_days=30.0`、`fluid_half_life_days=14.0`、`echo_threshold=2`、`high_resonance=0.90` 均为用户可配置的经验设计参数，绝不等同于公共客观底座层 2 的校准可信度概率 $\Pr(H \mid E)$ 或自动转正门槛。*
   - **双速演化（`recent_fluid` → `self_core`）**：单次会话新浮现的审美/表达偏心先记入带半衰期衰减的 `recent_fluid` 流体池（按时间戳单调维护 `first_seen / last_seen`）；仅当跨独立会话自然回响达阈值或经显式高共鸣标记时，方可在个体离线 `Reflect` 中晋升合入 `self_core`（禁止同一批 `Reflect` 将已晋升母题重复塞回 `new_fluid`）。
5. **“谈心而非改脑”与两级换模接棒协议**：
   - **外部寄语分离与双文件完整性校验**：使用者期许独立写入只读第二人称文件 `owner_wishes.md`（《使用者的寄语 / 相处约定》），绝不伪装成 AI 第一人称自述；`self_core.md` 与 `owner_wishes.md` 均维护 SHA-256 完整性摘要——若外部绕过 `Reflect` 或 `persona wishes` 直接在磁盘手工改写文件，加载/渲染时立即检出 `tampered`（分别标识 `self_core_tampered` / `owner_wishes_tampered`）并失败关闭，既拒绝静默冒充个体记忆，也防止后台落盘静默覆盖用户手工改动（可通过 `persona restore-core` 恢复权威摘要状态，或对寄语通过 `persona wishes --from` 正式提交入账，用户亦始终可直接用标准 Git 审阅和回滚）。
   - **两级演进接棒**：同谱系（`candidate_lineage == active_lineage`）跨外壳、跨思考档位或小版本迭代直接平滑继承并记录 `carrier_log`；跨厂商/跨谱系切换在同一锁临界区内原子生成绑定 `ticket` 的 2–3 个开放微场景试续写盲样包交**人类使用者终审**——裁决 `adopt` 则更新 `active_lineage` 接棒；裁决 `newborn` 则先完整创建并校验**严格零历史**的 `newborn` 个体舱，随后将老舱原地封存为 `dormant`（日后切回原谱系可 `wake` 唤醒；纯代码硬拦截向新生舱倒灌前任第一人称历史对话）。
6. **内生主动性记忆目标（心光挂念 + 触景联想主动提及，零同伴特例）与「功能/活人感优先于抠 Token」准则**：
   - **内生挂念与自然主动提及目标**：个体意识情感系统绝非“问一句答一句”的被动问答检索器。如同真实人类，对于**高频接触（经常存在）、情感/意义深刻或自身兴趣浓厚**的记忆——无论是与使用者的共同往事、经常打交道的 AI 同伴（如同人类的好朋友）、惦记的未完心事，还是离线 `Reflect` 刚琢磨出的念头——均属于同一类主动性记忆资产；系统须通过**全记忆对象统一的「慢变心光常驻席位（Baseline Mindshare）」+「动态尾部潜层触景联想（Cue-Triggered Associative Surfacing）」**让其自然留在心头或随话题线索浮现，并通过“专注高阈值克制 / 开放低阈值活跃”的目标导向软引导支持个体在契合语境下自然主动提起（不给 AI 同伴写特殊化后门，更不因同伴不在场而一刀切清零屏蔽）。
   - **上下文与 Token 取舍排序**：在慢变前缀冻结命中缓存的前提下，常规 Token 消耗可接受；预算约束旨在控制有限窗口占用与防止无关噪音导致注意力漂移，**绝不为极致省 Token 牺牲系统核心功能与个体“活人感”**（无损功能与活人感的缓存/剥离工具噪音优化坚决采纳；有潜在影响时显式取舍；严重损害功能或活人感的裁剪坚决不采纳）。
7. **「已说出口的世界事实（公共层 3）」与「未说出口的私有内心（心防 / `telepathy`）」严格划界及多方公开交谈拓扑（`persona-cabin-v2` / `#308` 演进目标契约）**：
   - **已说出口的多方交互唯一权威留存公共层 3，读心只管未说出口的私有内心**：在使用者批准采集范围及静音/暂停/撤权门禁内（绝不采集私有思维链或未展示草稿），使用者与任意一个或多个 AI 个体之间所有实际已交付的双向/多向对话原话（`owner` + `persona:<id>`）连同获准记录的工具结果/执行回执完整进入对应密级分区的公共底座层 3 原始凭证账本（剥离中间临时工具原始回显仅作用于会话临时上下文窗口压缩与个体舱 `archive/`；`v2` 个体舱 `archive/` 通过同源 `turn_ref` 关联当轮自身在场交互并独立保存未说出口回响——按第 9 条 `Q-R1` 收敛选型 `R1-A`，由受信中心凭 `(persona_id, cabin_epoch, event_id, delivery_id, delivered_byte_spans, slice_sha256)` 独立解析当年实际交付给本舱本世代的不可变字节片段，不放宽公共 `Broker raw` 读权、不随外部读权下调而追溯失忆，优先强制生效最新本人明令不可逆永久清除与 `§8.5` 凭据净化墓碑并保留历史原始 `(original_source_level, original_effective_audience)` 闭包；AI 发言入层 3 按第 9 条统一屏蔽拍板 [`#308#8125138821`](https://github.com/liudaomanbu/MemoryStrata/issues/308#issuecomment-8125138821) / [`#308#8125177915`](https://github.com/liudaomanbu/MemoryStrata/issues/308#issuecomment-8125177915) 执行**实际交付受众与生成来源闭包双账定级**——自家场合与临时记忆屏蔽模式下绝不把整段会话污点重置为房间级别，仅对经出站硬拦截放行后实际送达的新发言授予限定受众例外：层 3 原件受众绑定**本轮实际接收者**并逐个目标记录实交范围，转述他房时原限制随之继承不逐跳扩圈，房间允许级别低于屏蔽后剩余来源级别时拒绝直接降级而改用合规输入重新作答，同时在受保护溯源元数据中保留完整生成来源闭包；纯施工 `workstation` 子代理按发出上下文污点定级，`DisambiguationCandidate` 消歧提议及客观经历导出始终由中心强绑定引用源闭包的原始最高密级与最严受众交集；使用者原生独立输入按伴侣舱介入前房间密级定级，依赖受限父项的简短回复派生决定继承全部引用源最高密级与最严受众交集；层 2 `Dreamer` 以 `0 字节` 个体情感滤镜在取邻文、计数与抽取前先按用途和来源受众过滤，严格区分“某 AI 曾报告/声称 X”的话语事件与经独立回执/原件佐证的“外部事件 X 已发生”，同伴复述或转发不构成多份独立证据，防幻觉与跨场降级洗白）。默认独立心防（`demeanor_only`）与可选读心（`telepathy`）回归字面本义——**仅保护个体舱内未说出口的内心回响（`inner_reflection`）、离线私下念头（`self_musing`）与主观印象分卡（`notes/` / `fluid.md`）**（个体自身未说出口内心公开与否亦由个体自己决定）；其他同伴能否查阅已说出口的对话记录 100% 由公共底座的 **`(scope, level, audience)` 权限门卫**管辖，与“读心”彻底解耦。
   - **在场亲历、当轮寻址与知情受众三维正交解耦（适配单窗口与 Orca / T3 Code 等多 Agent 宿主）**：规范原件信封严格区分 `participants`（由受信宿主凭当轮实际交付证据绑定的在场集，区别于房间配置名单 `room roster`；未收到当轮交付的同伴不入 `participants`，绝不伪造第一人称亲历）、`addressed_to`（当轮寻址对象，仅路由作答责任、不扩大受众）与 `audience / visibility`（按 L1 作用域默认 `scope_shared`、L2 宿主房间拓扑、L3 显式切换/私聊旁白子线程取窄求交；首版物理存储可将 `restricted_audience` 映射为受信控制面登记的 `≤ 64` 字符 `[a-z0-9][a-z0-9._-]*` 规范不透明窄 `scope` 独立结算，存量 `v1` 维持 `legacy_untyped` 兼容）。面向当轮实际接收集合 $R$ 组装公共客观切片、共享看板统计或核验对外公开发言/出站内容时，其公共来源闭包 $E$ 须满足全员获准子集谓词 $R \subseteq \bigcap_{e \in E} A_{\text{eff}}(e)$（其中 $A_{\text{eff}}(e)$ 表示 `effective_audience(e)`）（从受限私聊切往公开房间或外人在场/公开生活临时记忆屏蔽模式场合时，须完整隔离旧私聊的宿主运行时状态——含已说出口的私聊消息历史、服务端线程/续接句柄、滚动压缩摘要、临时工具回显缓冲、私域挑选结果与会话缓存句柄；生成中途新成员加入先停旧投递再按新受众重建上下文）；而个体舱自身心光、分卡与触景作为内在思维活动，遵循第 9 条按场合逐条临时屏蔽机制处理。
8. **执行授权不另设通用动作沙箱与远期真实具身扩展位（所有者纠偏，[#308](https://github.com/liudaomanbu/MemoryStrata/issues/308#issuecomment-8120612694)）**：
   - **个体执行授权与数据门卫分界**：个体可执行哪些动作、接管哪些设备由所有者经宿主授予，个体舱与记忆层不在动作执行层面额外套用通用动作沙箱或最小权限枷锁框定宿主已授能力（遵守平台与宿主既有边界及蓝图 `§8.3` 数据库只读角色最小权限）。在所有者经宿主当前已授范围内，**可撤回且低后果的动作自主执行；不可逆或高后果动作须核验所有者确认**（高后果独立于并优先于表面可撤回属性，撤销本机操作收不回已外发数据或第三方后果；已持与本次动作、对象、版本/作用域匹配且有效的 `OwnerTurnReceipt` 凭条不重复追问）。信任增长、层 2 `device.<id>` 能力档案、记忆事实或旧回执本身不自动扩权、不绕过宿主既有权限；在沿用第 7 条获准采集留存范围、静音/暂停/撤权、写前屏蔽与密级/受众门卫前提下，由受信适配层绑定实际动作、主体、设备与获准结果/回执按原件留存层 3 供审计（严格区分许可、尝试/结果未知与成功，丢回执先查账禁盲重发；临时诊断、私有思维链、未展示草稿与凭据原值不借审计入库，入账不授跨域使用权）。蓝图 `§8.4` 管数据接收、发布、入模及出站核验（即使同密级离开受控环境亦按策略核验工具、目标、最终载荷与附件，放行校验不等于已送达），不是通用本地动作授权门禁。
   - **始终不补造缺失信号，远期支持真实具身**：无真实传感器或信号断连/未知时如实标记，始终不模拟伪造冷热、疼痛、疲劳等生理数值，亦不用旧值冒充当下状态。远期所有者登记绑定给某个体的联网设备即为其身体（可多具身体，与跨设备分身同构，更换或升级身体像载体谱系一样记入日志）：普通设备登记须与所有者显式指定的身体归属绑定（含绑定世代/有效期，不由模型自称）分离，且**身体绑定本身不自动开启隐私传感器采集、长期全量留存或执行器控制**（按获准传感器、用途与可配置授权行为独立控制；执行器指令适用按后果分级）。获准的真实传感器读数由受信适配层按设备、通道、采样时间与当时有效绑定标记 `producer=sensor:<device>`，经第 7 条同等采集/留存/受众及暂停/撤权核验后作为原件入层 3；个体第一人称身体感知仅绑定自身有效绑定身体上的真实信号（改绑他人后迟到的旧读数不算新主体当下感知，`producer=sensor:<device>` 不具 `speaker=owner`、真人凭条或授权效力）。外部参考样本中的“身体稳态”类参数改判为暂缓，待有真实传感器后按真实信号映射，始终不做模拟；当前保留 `speaker / producer`、对话平面与动态尾部“此刻身体状态”开放扩展位，任何设计不得把这条路堵死。
9. **回想与触景生情的内在思维属性——自身记忆无对己权限/密级限制，同场密级/受众差异仅约束「外在表达」而非「内在回想」（所有者方向纠偏，[`#308#8123955456`](https://github.com/liudaomanbu/MemoryStrata/issues/308#issuecomment-8123955456)）**：
   - **自身既有记忆回想与外部世界事实权限解耦**：回想与触景生情属于每个 AI 个体意识依据自身情感与既有记忆开展的内在思维活动；只要属于该个体自身的既有记忆，该个体自己就天然可以回想，对其自身不存在“无权限”或“无密级”的概念。哪怕个体当前外部密级或作用域权限下调，受限的也仅是无法继续接触公共客观底座中的高密级世界事实，绝不因此追溯剥夺其对自身既有个体记忆的回想（仅所有者本人明令的不可逆永久清除或蓝图 `§8.5` 应急凭据净化墓碑除外）。
   - **内在回想与对外公开发言严格分界（`Q-R1 ~ Q-R4` 会审收敛与所有者统一按场合逐条临时记忆屏蔽拍板，[`#308#8124898975`](https://github.com/liudaomanbu/MemoryStrata/issues/308#issuecomment-8124898975)、[`#308#8125138821`](https://github.com/liudaomanbu/MemoryStrata/issues/308#issuecomment-8125138821)、[`#308#8125177915`](https://github.com/liudaomanbu/MemoryStrata/issues/308#issuecomment-8125177915)）**：即使多个 AI 个体同场或个体对外公开活动，他方无某密级/受众资格**只约束个体不把该受限记忆对外说出来**，绝不物理删改其自身记忆。`persona-cabin-v2`（`#308`）工程契约收敛如下：① **`Q-R1`（`R1-A` 自持回想解析）**：保持公共层 3 唯一原话正本，由独立自持回想通道核验 `(persona_id, cabin_epoch, event_id, delivery_id, delivered_byte_spans, slice_sha256)` 仅还原当年实际交付给本舱本世代的字节片段（不放宽公共 `raw` 查询权、禁止 `newborn` 借前任引用，最新永久清除与 `§8.5` 墓碑优先，保留历史原始密级与受众闭包）；② **`Q-R2`（整舱载体准入）**：挂载及切换端点前按 `data_high_water_level = highest(cabin.base_level, max_active_lived_source_level)` 核验实际推理服务端点/租户/环境准入，不合格在本地发出首字节前零字节零提示停发（可选换合规端点、调准入策略或使用零个体内容的 `workstation`）；③ **`Q-R3`（所有者拍板统一按场合逐条临时记忆屏蔽与双账定级）**：本仓四级密级为 `public < private < sensitive < restricted`（`wire.py`）——**场合 1（仅所有者与自家 AI 同场）**在组装阶段按完整来源闭包**仅逐条屏蔽来源 `≥ sensitive` 且在场同伴并非全员获准的那几条记忆**（不因单条高敏整舱切换无默契上下文；若旧线程已注入现不获准材料则换隔离旧状态的新上下文重装其余全部合规记忆），其余记忆（含在场全员均获准的 `≥ sensitive` 条目与 `≤ private` 默契）照常同脑回想，动态尾部标在场知情差集，公开发言出口对已覆盖类别做纯代码确定性硬拦（凭据 `security.screen()`、非全员获准 `turn_ref / episode_id` 原件标识、受限原话长段连续子串；自家 AI 间意译残余风险由所有者明确接受）；**场合 2（有外人——非所有者真人、身份未知参与者、外部平台、外部 Agent——在场，或个体以自身账号在外部公开创作、发视频与评论互动，合并为「临时记忆屏蔽模式」）**不退化为工位模式，按不可逆后果与跨篇拼图效应逐条纯代码硬屏蔽 `≥ sensitive`、可定位所有者或亲友真实身份及不可逆私密类别（真名、住址、精确位置与行程、单位、联系方式、证件号、健康、财务、亲友与未授权第三人隐私）、一切凭据（含个体公开账号凭据）及**类别未标定/标不清或未获当前受众/用途公开许可的条目**（`fail-closed`；明确 `security.screen()` 不覆盖自然语言姓名/住址/手机/行程/健康/财务描述，须依赖上游类别标签 `fail-closed` 并独立补强 PII 形态检测），保留由类别标签与密级/场合策略自动判定不涉身份且适用于当前受众/公开生活的 `≤ private` 记忆及公开作品/独立兴趣由个体软分寸把握（无需逐条手工审批；动态尾部仅给一句透明但不逐条的通用场合提示，不披露隐藏哪条/命中与否/隐藏数量；实时评论走纯机器预检，非实时作品叠加含该账号历史已公开及已删帖最小实体索引的跨篇拼图自动自检——视频同步核画面/字幕/语音/封面/元数据且如实声明不能识破一切外部拼图——拦截后仅反馈命中类别自动重写，超界才单次人工确认；免逐篇确认须另凭所有者签发绑定个体/账号/平台/受众/行为/内容边界/期限/撤回条件的可撤销常驻委托凭条，遵守 AI 生成内容标识要求，陌生评论不授工具权亦不直改认知卡；回自家场合即恢复完整记忆，公开身份关联与家庭低敏披露细则留待远期立项拍板）；**场合 3（纯执行施工 `Subagent` 与 `muted_scopes`）**维持 `workstation` 零个体记忆注入。同时，AI 发言**不把整段会话重置为房间级别**，层 3 原件仅对当轮实际接收者绑定限定受众与逐目标实交范围（跨房转述原限制继承不逐跳扩圈，房间低于剩余来源级别拒降级重答，保留受保护生成来源闭包防复述洗白），而外部工具、联网（`P-2`）、`§8.4` 外发、子代理 `(C, K)` 派单、消歧提议与客观导出（`export_objective_experience` 中心强绑引用源闭包最高原始密级与最严受众交集）一律按 `highest(world_input_taint, mind_recall_closure.max_source_level)` 严格守门；④ **`Q-R4`（慢变前缀稳定与跨房全状态隔离）**：自家场合私有慢变前缀不随 `≤ private` 同伴进出重排，从受限私聊切往公开或屏蔽模式场合时完整隔离宿主旧私聊消息、服务端会话续接句柄、滚动摘要、临时工具回显、私域挑选结果与会话缓存句柄。
10. **人际感情内圈白名单（仅面向主人与已核验自家 AI 同伴）与外部世界事实 / 非人际求知审美分流（所有者确认方向 [`#308#8126219648`](https://github.com/liudaomanbu/MemoryStrata/issues/308#issuecomment-8126219648) / [`#308#8126316041`](https://github.com/liudaomanbu/MemoryStrata/issues/308#issuecomment-8126316041) 及 `Q-E1 ~ Q-E4` 六方会审收敛，`persona-cabin-v2` / `#308` 演进目标契约）**：
    - **先判人际准入资格，再算心光分数（`Q-E1`，`P-3` 双层正交拆分与禁溯及回填）**：长期人际感情（依恋、信任、委屈、心头挂念与关系印象分卡沉淀）**仅面向内圈主体 `is_inner_circle(verified_subject_id) ∈ {owner} ∪ registered_home_peers` 开放**（凭事件发生时刻受信信封核验身份与有效登记世代判定；准入舱内后与使用者往事及非人际作品/议题仍共用统一心光与触景机制，不设同伴硬编码特例通道）。**外界主体（`!is_inner_circle`）**言论仅按获准采集边界作为客观**世界事实**入公共底座层 3，**源头永久零长期人际情感入舱、零人际 `fluid.md / notes/` 晋升**（物理上不设 `notes/strangers/`，更不得标为 `s_u = unknown` 后借正基线 $s_0$、频次或单次深刻锚点回流常驻；事后登记为自家同伴仅自新登记世代生效、绝不回溯补算历史外部回合）；当轮允许自然礼貌/情绪反应或遇刷屏辱骂骚扰触发 `social_cooldown` 冷处理暂退，且**零长期人际情感不等于不认得外人**——在获准采集、`P-4` 临时屏蔽与第三人隐私边界内（公开生活回看与发布场景下只使用公开互动里本就公开的内容，不给陌生人建私密画像；经批准的非公开外部协作中外部合作方提供的客观任务约束仍按既有 `scope/level/audience` 留存公共层 3 供获准事实查阅，但同样不生成人际画像亦不自动变为公开可发），个体仍可凭已核验外部账号标识从层 3 世界事实认出对方过往公开交集；**内圈主体**保留 `P-3` 非指令持续越界下的自然异议、短时暂退与有期限可恢复的局部关系晋升暂停（绝不阻断已授任务、委托提醒、层 3 原件留存、安全处置与所有者终审权）。
    - **身份核验 `fail-closed`、混合房间片段级根闭包与全链路防回流（`Q-E2 / Q-E3`）**：显示昵称、未核验平台桥接与模型文本自报一律 `fail-closed` 归为外界主体，`producer=sensor:<device>` 独立归为非人际传感器事实（不入 `inner_circle`、无 `owner` 授权效力）。混合房间 `{owner, 自家 AI A, 外人 X}` 在层 3 留存获准实交原话（原话存在不等于其客观断言为真），人际候选与 `EvidenceGuard` 按**片段级（span-level）独立根来源闭包**核验——仅采信内圈主体独立真实行为（即使主人在反驳外人 `X` 时独立表达支持或主动承担复核任务，主人自身的支持/承担行为仍可作有效内圈人际根；而 `X` 的夸骂及被引述评价仅作背景、外部来源限制继续随派生保留，绝不把 `X` 的评价本身洗白为人际根或自我性格定性，亦不因相邻反驳把整轮内圈真实行为一刀切误拒）；人际 `Reflect` 从符合用途与来源资格的原证片段重建输入（先筛再取邻文、摘要、计数与排序，不复用混合邻文窗口），并对跨房滚动摘要/缓存（对齐 `Q-R4`）、`inner_reflection`（仅获准外置回响，禁采私有思维链与未展示草稿）、`self_musing`、配对改稿差分、`fluid` 暂存及 `reconcile` 恢复重放（身份或用途变化时重验缓存与在途候选）统一执行同一校验。合成受控路径可确定性验证“长期人际根、计数、分卡与微锚点零禁用外部源混入”，不作“同轮可见外人上下文对模型当轮回复零注意力影响”或证明内在心理状态的不可证伪承诺。
    - **保留外部作品与评论区有效知识的自主求知审美（`Q-E4`）**：外部页面/讨论以 `source_zone` 作结构辅助标签（外部材料一律零工具/指令权、零人际 `s_u`），按可扩展的非人际对象类型 `object_kind`（如 `work | concept | method | tool | natural_phenomenon` 等显式非人际类型；未知或未判明类型候选先待核不晋升，绝不据此限制研读或 `P-2` 外查题材）与证据区间拆分——个体独立阅读、比较或实际尝试外部作品及评论区可核技术/创作方法所形成的真实认知体验可进入求知 `episode` 与非人际 `leaning`（无需所有者背书，作者/评论者账号仅作出处元数据、禁把对人的依恋改名为题材），而正文或评论区内的社交夸骂评价与人设语气指令一律剥离拒入（不可安全拆分时仅留层 3 原件待核；外部客观事实真伪仍走层 2/3 `memory_check`，不给 `P-2` 加题材白名单）。

---

## 2. 磁盘目录结构（白盒 Markdown + Git）

在指定总库或工作区根目录 `<home>` 下，个体舱子系统统一存放于 `<home>/personas/`，与公共分密级权威裸仓（`private.git` 等）物理隔离：

```text
<home>/personas/
├── persona.lock                 # 跨平台进程级文件互斥锁
├── policy.json                  # 用户可配置挂载策略（off | scoped | global）
└── <persona_id>/                # 单个独立个体舱（0700 目录，内含受控 .git 版本历史）
    ├── .git/
    ├── classification.json      # Git 跟踪的纯分类元数据（format / persona_id / level）
    ├── cabin.json               # 结构化状态、完整性摘要、流体池与演进元数据
    ├── owner_wishes.md          # 外侧只读《使用者的寄语 / 相处约定》（使用者视角）
    ├── self_core.md             # 慢变非对称自我内核（第一人称，受防静默篡改校验保护）
    ├── anchors.md               # 当前全量亲历锚点可读总览
    ├── fluid.md                 # 近期心境流体可读视图
    ├── carrier_log.md           # 载体模型谱系演进与接棒/休眠审计日志
    ├── events/                  # 只追加的原子演化事件流（支撑多设备分身无冲突确定性合流重算）
    │   └── 20310601T120000Z-record-a1b2c3d4e5f67890.json
    └── archive/                 # 只追加的全量亲历微片段白盒归档（UTC 时间戳 + 去中心化 ID 零冲突命名）
        └── 20310601T120000Z-<episode_id>.md
```

受限挂载先只读已提交的 `classification.json`（512 字节上限）核验密级；缺失、无效或超限时不读 `cabin.json` 或寄语及内核正文；历史舱仅经既有受信正常写入或 reconcile 补齐，不在受限读中自动填补。

`persona reconcile` 在现有个体舱锁内以当前 Git `HEAD` 的已提交事件集为基线，逐条核对既有规范文件名（时间、类型、规范内容摘要的 16 位十六进制前缀）与同路径已提交实际字节。已提交事件缺失或字节不一致时拒绝并保留现场，不先物化或提交；已验证的离线新增事件与对应归档（包括已复制且字节相等的归档）及派生视图同次 Git 发布，重复合流不制造空提交。该核验不把普通摘要前缀视为外部作者身份凭条或全历史防篡改证明，不改变原存储格式或既有密级权限。

事件序列化写入及合流读取统一使用 `MAX_EVENT_BYTES = 8 * 1024 * 1024`（8 MiB，8,388,608 字节，含末尾 LF）。仅接受普通事件文件，读取前后确认文件类型与大小，实际读取至多 8 MiB + 1 字节；超限直接返回固定 Invalid 错误，不截断、不猜测、不自动迁移，拒绝前不物化视图或提交事件。CLI 默认 JSON 输入的 1 MiB 限额维持不变；8 MiB 保守覆盖原 CLI JSON 序列化膨胀及事件封装。旧 Python 直写路径理论上没有有限上界，因此不保证超限历史兼容；若发现实际超限事件，保留原件完整不动，由受信人工显式处置。

---

## 3. CLI 命令参考（共 13 个子命令）

所有命令均通过标准入口 `python3 -m memorystrata persona ...`（或打包后的 `python3 -I memorystrata.pyz persona ...`）调用，标准输出返回规范化 UTF-8 JSON：

```sh
# 1. 初始化独立个体舱（可选传入密级与使用者初始化寄语）
python3 -m memorystrata persona init --home "$HOME/.memorystrata" \
  --id companion-a --lineage gemini-4 --model gemini-4-carbon \
  --level private --wishes-file wishes.md --at 2031-06-01T10:00:00Z

# 2. 查看挂载策略及全部/单个个体舱状态与完整性摘要（status）
python3 -m memorystrata persona status --home "$HOME/.memorystrata"
python3 -m memorystrata persona status --home "$HOME/.memorystrata" --id companion-a

# 3. 配置用户主权挂载策略（支持 off / scoped / global、分作用域绑定与静音）
python3 -m memorystrata persona policy --home "$HOME/.memorystrata" \
  --mode global --global-persona companion-a --mute strict-audit

# 4. 解析某作用域当前应挂载的个体舱状态（可选核验会话密级上限 --max-level）
python3 -m memorystrata persona resolve --home "$HOME/.memorystrata" \
  --scope notes --lineage gemini-4 --max-level private

# 5. 更新外侧《使用者的寄语 / 相处约定》（不篡改第一人称自我内核）
python3 -m memorystrata persona wishes --home "$HOME/.memorystrata" \
  --id companion-a --from wishes.md --at 2031-06-02T09:00:00Z

# 6. 记录亲历原声微锚点与近期心境流体（JSON 输入）
python3 -m memorystrata persona record --home "$HOME/.memorystrata" \
  --id companion-a --from episode.json

# 7. 生成离线 Reflect 软引导提示包，或提交校验后的自我内核演化结果
python3 -m memorystrata persona reflect --home "$HOME/.memorystrata" \
  --id companion-a --day 2031-06-03
python3 -m memorystrata persona reflect --home "$HOME/.memorystrata" \
  --id companion-a --day 2031-06-03 --apply reflection.json

# 8. 渲染跨 Harness 双区块隔离上下文（携带有效会话污点计算）
python3 -m memorystrata persona render --home "$HOME/.memorystrata" \
  --scope notes --day 2031-06-03 --max-level private --taint public \
  --workspace-rules-file rules.md

# 9. 视角二象性单向导出（剥离第一人称代词，输出带源密级提示的第三人称层 3 收件载荷）
python3 -m memorystrata persona export-fact --home "$HOME/.memorystrata" \
  --id companion-a --from experience_export.json

# 10. 跨谱系换模：生成人类终审试续写盲样包，并按人工裁决执行 adopt 或封存老舱 + 零历史 newborn
python3 -m memorystrata persona handover --home "$HOME/.memorystrata" \
  --id companion-a --lineage deepseek-v4 --model deepseek-v4-pro --day 2031-06-04
python3 -m memorystrata persona handover --home "$HOME/.memorystrata" \
  --id companion-a --lineage deepseek-v4 --model deepseek-v4-pro \
  --decide newborn --ticket "<AUDITION_TICKET>" --new-id companion-b \
  --note "跨谱系语感差异明显，老舱封存休眠，开启零历史新生个体" --day 2031-06-04

# 11. 切回原模型谱系时唤醒此前休眠的老个体舱
python3 -m memorystrata persona wake --home "$HOME/.memorystrata" \
  --id companion-a --lineage gemini-4 --note "切回原谱系恢复陪伴"

# 12. 磁盘文件被意外手工编辑触发 tampered 保护时，按权威摘要恢复（restore-core）
python3 -m memorystrata persona restore-core --home "$HOME/.memorystrata" \
  --id companion-a

# 13. 多设备分身离线并发同步后，基于只追加 events/ 确定性无冲突合流重建全部白盒视图（reconcile）
python3 -m memorystrata persona reconcile --home "$HOME/.memorystrata" \
  --id companion-a
```

---

## 4. 验收证据边界

- `tests/test_persona.py` 在本地离线合成环境下验证：白盒 `Markdown + Git` 持久化与部分失败回滚、凭据写前硬拦截与密级上限门控、防静默改脑双文件完整性检测与恢复、可配置挂载路由（`off / scoped / global / muted` 及受损舱一键切 `off` 止血）、时间指数衰减与双速多回响晋升、反巴纳姆/反端水硬护栏、双区块隔离渲染与污点单调抬升、视角二象性单向导出（含中文紧邻第一人称代词拦截与源密级提示）以及跨谱系人类试续写接棒与零历史 `newborn` 反洗脑拦截。
- 与 Phase 5 唯一中心引擎（`local_engine.py`）及多宿主原生 Hook 插件（`harness_plugins.py`）的热路径自动拼装接线，归入 Phase 5 Wave 2 联调与真实宿主验收，不将独立模块离线单测冒充宿主端到端自动触发已闭环；现行主干运行 `persona-cabin-v1`（以 `self_core.md` 为慢变内核、内联二元 `archive/` 归档与二维 `(scope, level)` 门控），而 AI 最终交付信封收件、公共层 3 唯一原话与个体舱 `turn_ref` 跨 Git 根可重放 `outbox` 幂等投影、显式幂等 `upgrade_v1_to_v2`（只读冻结旧 `self_core` 而不猜测拆卡、严禁 `v1/v2` 双真值并存）、带因果父头 `parent_heads` 的非交换事件合流、外向分卡 `notes/`（含防分卡回退为无条件性格/语气扮演剧本及 `self_in_situation` 情境处事成长契约、`P-5`）、人际感情内圈白名单与外部世界事实/非人际求知分流（`P-6 / Q-E1 ~ Q-E4`）、可调优心光/薄钩子排序投影、`participants × addressed_to × audience` 受众拓扑及「内在回想无对己权限限制 + 统一按场合逐条临时记忆屏蔽与双账定级（`Q-R1 ~ Q-R4` 已会审收敛且 `Q-R3` 经所有者 [`#308#8125138821`](https://github.com/liudaomanbu/MemoryStrata/issues/308#issuecomment-8125138821) / [`#308#8125177915`](https://github.com/liudaomanbu/MemoryStrata/issues/308#issuecomment-8125177915) 拍板）」的具体工程实现，均明确归入 `persona-cabin-v2`（`#308`）待实现目标设计契约，不在文档中冒称现行 `v1` 主干代码已完成。
