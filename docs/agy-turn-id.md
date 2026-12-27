# AGY 提交轮次身份：原生 Hook、Portable 1.1 与 SDK 的契约边界（#330）

记录者：6.2-17（GPT-6.2 Astra Ultra）

本文是依 [#330 8129246576 路径 B](https://github.com/liudaomanbu/MemoryStrata/issues/330#issuecomment-8129246576) 同范围重新核证撰写的**新稿**，不是 87 行旧候选 blob `a1f680d3664ce635257c403f8414d5eb25bef742` 的恢复件，不能继承旧对象双签。旧官方核证日期为 **2026-12-26 UTC**，见 [公开核证](https://github.com/liudaomanbu/MemoryStrata/issues/330#issuecomment-8091051564) 和 [独立预审](https://github.com/liudaomanbu/MemoryStrata/issues/330#issuecomment-8090978061)；本稿 **2026-12-27 UTC** 重读以下公开文档、规范/schema、冻结 SDK 源码及仓库主干 `cb9d872c834c9eab09767e76d95fa727f2983152`。只据已读公开资料，不表示今日任何实际安装版、具体模型、真实 App 载荷或产品运行已实测。滚动发布和公开网页缓存可能不一致。

## 1. 问题与结论

已绑定的同一系统账号日常宿主是受信本地客户端，不另加敌对内鬼式行动限制；但其同账号身份不等于每一回调都是本人原创、一次提交或成功收件。遵守 [架构总纲](architecture.md)、[原生适配契约](native-plugins.md)、[隔离边界](isolation.md) 和 [蓝图](blueprint/architecture-blueprint-v2.10.25.md) §9.9、§9.10，收件仍需明确来源、当前绑定及可耐久复用的原始提交身份；重投幂等与两次相同内容的新提交不能混淆。

**结论：** 已读公开合同尚未证明日常 AGY App 中真实用户逐轮提交的稳定 ID、原件来源与接纳/重投关系。按所有者 [#330 8091822985](https://github.com/liudaomanbu/MemoryStrata/issues/330#issuecomment-8091822985) 已拍板路线，保持日常 App 交互，继续交付 Codex / Claude Code 自动收件和 AGY 在线读、导航、显式 `memory_capture`；AGY 无身份的被动自动收件维持 `manual_required / missing_native_turn_id`，不算已打通，不阻塞其他主力闭环。只有新公开合同足够时再评估最小接线；受控 SDK 是另议备选，不是已选路线。

## 2. 公开合同：按版本与证据层分列

### 2.1 Native camelCase：会话和调用计数不是提交身份

[Google Hooks](https://antigravity.google/docs/hooks/) 的 Common input fields、SessionStart、PreInvocation、Stop 条款与 [App Changelog](https://antigravity.google/docs/changelog/)（原 2026-12-26 核证，2026-12-27 重读）：

| 已公开的字段或事件 | 可确定的用途 | 未承诺的身份关系 |
|---|---|---|
| `conversationId` / `rootConversationId` | 对话及所属根，后者用于根/子代理区分（App 2.38.0、2026-12-03；CLI 1.5.22 起） | 一根对话可多次提交；无每轮持久键 |
| `SessionStart` | 会话建立与首次调用前导航；原生结果使用 `injectSteps` | 非每次新用户请求回执 |
| `PreInvocation` / `PostInvocation`、`invocationNum`、`initialNumSteps` | 调用前后、模型调用序号、轨迹步数 | 无跨提交、重投、恢复或回退稳定身份保证；首调用为 0 也不是新原件证明 |
| `lastUserInput` / `modelName` | 文本与模型标识；文档示例为 gemini-3.6-flash-medium，并非实测模型 | 相同原话可来自独立新提交，文本/模型不能定义来源或 ID |
| 工具调用 ID、Stop 的 `executionNum` / `continuationActive` | 工具相关性、执行尝试、续行状态 | 非用户提交键；续行/取消亦不等于新提交 |

官方示例中的轨迹或文件位置字段不是读取私人转录的授权。即使偶见额外字段，也不能脱离已声明的合同推断跨投递唯一性或原件作者。旧核证截至 App 2.43.1（2026-12-24，修复说明未披露新逐轮身份），不能由 App 2.39.0 开始支持 Portable 直接推得原生字段发生改变。

### 2.2 Portable Agent Plugins 1.1.0：接收请求之前的事件，不是耐久收件回执

[Google Build plugins / portable hooks](https://antigravity.google/docs/build-plugins/#portable-hooks)、[Agent Plugins 1.1.0 规范 §7.3.3–7.3.5](https://agent-plugins.org/specification)（页面标 Published，未用猜测填写发布日期）、[1.1.0 hooks schema](https://agent-plugins.org/schemas/1.1.0/hooks.schema.json) 的 `userPromptSubmitInput`。

- App 2.39.0（2026-12-08）发布说明引入 Agent Plugins 1.1。旧核证还记录 CLI 1.6.1（2026-12-18）新增本地会话 Portable Hook 支持，不含 remote-agent，故不可泛称 App 独占；当时所读 CLI 1.6.2–1.6.4（12-22、23、24）更新摘要未披露稳定逐轮 ID。2026-12-27 从 [CLI Changelog 单页结果](https://antigravity.google/docs/changelog/?tab=cli) 再核 1.6.1 支持范围；综合页面缓存与分版页面显示的版本范围不总一致，不用其中一个页面推断实际最新安装版本。
- `UserPromptSubmit` 的规范输入仅含 `hook_event_name`、`session_id`、`cwd`、`prompt` 四必填项（schema `additionalProperties: false`）。`session_id` 属根对话，`prompt` 为请求的文本表示，纯附件时可空，没有独立附件原件字段；不能拿它代替完整来源证明。规范发送端只发送其实现版本定义字段，接收端对未知字段不赋予规范语义。
- 该事件含程序化提交与直接面向子代理的外部请求；内部派发、报告及自动续行不应产生该事件。这里先观察提交，不意味着原件已接纳：任一成功 `deny` 可阻止整个请求。规范允许客户端因 handler 失败拒绝，Google 方言文档则说明执行异常、非零、超时或无效 JSON 会被忽略；两者均未提供本项目持久收件成功证明。普通空输出不加意见，不能用 Native 的 `{}` 与 Portable 语义混同。
- 新根会话到达首模型请求前的 `SessionStart` 有一次性约定（§7.3.4），但并非 `UserPromptSubmit` 跨恢复、网络重投或迟到的耐久 exactly-once 合同。公开 schema 没有 `turn_id` / `prompt_id`；工具 ID 不能充作它们。真实再提交同文须有不同身份，同一事件断电重投则应有同身份，现有四字段不能区分。

### 2.3 SDK v0.1.24：自有会话入端可控，不等于 App 被动订阅

[SDK lifecycle](https://antigravity.google/docs/sdk/lifecycle/)、[API reference](https://antigravity.google/docs/sdk/reference/)、[Sessions and context](https://antigravity.google/docs/sdk/sessions/)。原核证指定 SDK v0.1.24（官方发布摘要 2026-11-16，Git 标签日期旧核证记为 11-19，分别记录不混同）。2026-12-27 实际读取对应 tag 解析的固定 commit `d82b5a3199c5ab367a8467258a8a385829a405b9`，只读以下源片段：

- [hooks.py L48–66, L150–158](https://github.com/google-antigravity/antigravity-sdk-python/blob/d82b5a3199c5ab367a8467258a8a385829a405b9/google/antigravity/hooks/hooks.py#L48-L66) / [PreTurnHook](https://github.com/google-antigravity/antigravity-sdk-python/blob/d82b5a3199c5ab367a8467258a8a385829a405b9/google/antigravity/hooks/hooks.py#L150-L158)：`TurnContext` 是会话下本轮状态对象；`pre_turn` 收到 SDK Content（可含媒体），可以拒绝当前 SDK 轮。
- [hook_runner.py L182–199](https://github.com/google-antigravity/antigravity-sdk-python/blob/d82b5a3199c5ab367a8467258a8a385829a405b9/google/antigravity/hooks/hook_runner.py#L182-L199)：每次 pre-turn dispatch 构建新 TurnContext；没有持久逐轮提交 ID。
- [conversation.py L118–183](https://github.com/google-antigravity/antigravity-sdk-python/blob/d82b5a3199c5ab367a8467258a8a385829a405b9/google/antigravity/conversation/conversation.py#L118-L183) / [L278–303](https://github.com/google-antigravity/antigravity-sdk-python/blob/d82b5a3199c5ab367a8467258a8a385829a405b9/google/antigravity/conversation/conversation.py#L278-L303)：`send` 先记录轮起点再发送，`receive_steps` 是该连接轨迹；`turn_count` 是 send 计数，`clear_history` 会清轮索引，既不是成功接纳证明也不是耐久身份。
- [types.py L1427–1467](https://github.com/google-antigravity/antigravity-sdk-python/blob/d82b5a3199c5ab367a8467258a8a385829a405b9/google/antigravity/types.py#L1427-L1467)：Step.id 属单步、默认可空；轨迹 ID、步序及来源也不能组合成真实逐次用户提交身份。

SDK 支持受控会话持久恢复及独立应用数据目录；其默认模型更新为 gemini-4-hydrogen 的发布说明不说明某用户实际使用哪个模型。已读契约未承诺 SDK 可旁路被动订阅已有日常 App 人工输入。若未来另选受控入口，身份必须由真实接收方在接收时建立且持久关联原件、来源和接纳结果，同事件重试复用，结果不明先查证；不是在每次 hook 回调生成 ID。不要把程序发送的消息冒充人类原件。此为备选设计，无 SDK 代码或实际运行。

### 2.4 Sidecars / Agent API：主动投递不证明任意提交事件流

[Google Sidecars / agentapi](https://antigravity.google/docs/sidecars/#agentapi) 公开列出创建专属项目对话的 `new-conversation` 与向已知对话主动发布的 `send-message`，运行时事件记录描述 Agent API 调用，而非现有 App 的任意人工输入。Sidecar 属 App 显式配置的后台进程，插件 sidecar 在全局插件受启停管理、非 workspace 插件运行；CLI 不运行 Sidecar，`agent_permissions` 约束其创建的 agent 而不约束 Sidecar 本身。不能把它当免费、低风险的输入监听能力。App 2.35.0（11-23）公告 Conversation Management API、2.39.0（12-08）公告 OpenTelemetry export，均未在已读合同说明可供本系统稳定判定本人提交与持久重投的被动订阅接口。无需为未知能力启用遥测、附加调试、读转录、探测私有接口或修改日常宿主。

## 3. 项目当前静态证据与最小未来接线边界

主干 cb9d872（2026-12-27），相对 4e27ef17，`harness_plugins.py`、native-plugins、isolation、architecture 内容未变。下列仓内行号为该固定主干：

- [harness_plugins.py L137–150](https://github.com/liudaomanbu/MemoryStrata/blob/cb9d872c834c9eab09767e76d95fa727f2983152/memorystrata/harness_plugins.py#L137-L150) 的 EventProof 由独立可信验证者提供完整原件、来源、绑定/授权代与原帧证明。[L172–214](https://github.com/liudaomanbu/MemoryStrata/blob/cb9d872c834c9eab09767e76d95fa727f2983152/memorystrata/harness_plugins.py#L172-L214) 区分 native/其它方言；AGY 首次 PreInvocation 实际给出 input、turn=None；后续调用 ignored，不凭计数生成身份。
- [L293–354](https://github.com/liudaomanbu/MemoryStrata/blob/cb9d872c834c9eab09767e76d95fa727f2983152/memorystrata/harness_plugins.py#L293-L354) 已有绑定、会话、授权代、原文精确摘要和真实来源核对，以可信轮次构造稳定 `capture_id`，同 ID 不同正文冲突；候选不等于权威账本凭据。不要把内容摘要或恒为 0、计数、随机/每回调 UUID 填成提交身份。
- [engine_service.py L543–566](https://github.com/liudaomanbu/MemoryStrata/blob/cb9d872c834c9eab09767e76d95fa727f2983152/memorystrata/engine_service.py#L543-L566) 在自动收件路径检查真实轮次缺失返回 `manual_required/missing_native_turn_id`，不调用收件发布；[engine_cli.py L271–279](https://github.com/liudaomanbu/MemoryStrata/blob/cb9d872c834c9eab09767e76d95fa727f2983152/memorystrata/engine_cli.py#L271-L279) 允许该固定诊断返回。自动收件未打开另为 manual_required；授权/静音及其他拒绝仍依既有门卫，不改这些状态。已核原代码，不运行实际 IPC 或模型。

若未来公开生产者合同提供稳定、独立可信且能关联实际接纳的逐轮 ID，才另建实施单在薄适配层识别版本/方言及严格字段形状、把该身份传给既有 EventProof/收件幂等契约；拒绝缺失、歧义、来源不清、失配及已撤权的输入，不发明新安全规则，不改底层账本。不将未知字段自动转为授权，也不因同账号信任而省略原件凭证。保持 Native camelCase 与 Portable snake_case 输出各自合法。

## 4. 两条路线与验证计划（全未执行）

| 路线 | 代价与体验 | 处理 |
|---|---|---|
| A：原生 App 被动接入 | 保留已有交互，工程只需等真实供应商提交身份/来源/接纳及耐久重投合同，暂缺自动收件完整证明 | 已拍板；先交付其它可用能力。持续检查官方 Hooks/Portable schema/SDK/版本公告；发现新合同独立评审 |
| B：受控 SDK 提交入口 | 需要用户改用新入口；受控入口自身的提交身份、持久回执及重投协调，版本兼容、运行/账号/预算与隔离均另议 | 备选未选；不冒充已有 App 的透明被动接入 |

只有新官方合同出现、或所有者另行明确批准隔离合成真机核证必要范围时，再在专用新测试会话用脱敏合成数据核真实 App/CLI 版本、Hook 是否注册、事件字段名及其与真实提交的关系；若探索 SDK 备选须另批选择入口及相应 runtime、模型/账号、费用和环境边界。本计划仅列验收问题，不是运行授权。逐次比对如下，全部 **not_run**：

| 场景 | 身份/行为预期与观察 |
|---|---|
| 用户两次独立提交完全相同的合成文字 | 必须是两次原件身份；各自最多一份已接纳凭证；若无法区分则继续手动 |
| 同一次提交重复投递、自动续行或迟到 | 重投沿同一个可信 ID，不因为回调或调用计数变化增收；自动续行、程序转交不当成真人提交 |
| 重启恢复、压缩、回退及重投 | 同一真实旧事件仍用独立持久身份，旧授权不延续；新事实不被旧轮次覆盖；无法核实结果时不盲重发 |
| 取消/拒绝及失败结果不明 | 前置事件不是实际接纳回执；核清已接纳与未接纳、待件和最终权威凭证，失败未知不冒报成功 |

不记录实际私人输入、路径、凭据、转录或日志；不启用远程调试、读取未文档私有服务、修改用户宿主配置、启动真正宿主/SDK/模型/IPC。即使另次隔离合成观察到某个未公开字段，也不得外推为供应商保证，须回公开契约核对并依既有 #88 证据分层。本文仅完成公开合同与固定源码核证、未执行试验设计，不代表真实品牌宿主、跨进程物理边界或真实业务验收。
