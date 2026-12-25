# 自然语言 Anchor 候选抽取（W2-1）

关联 [#302](https://github.com/liudaomanbu/MemoryStrata/issues/302)、[#269](https://github.com/liudaomanbu/MemoryStrata/issues/269)、[#196](https://github.com/liudaomanbu/MemoryStrata/issues/196)、[#84](https://github.com/liudaomanbu/MemoryStrata/issues/84) 与 [Phase 5 架构](phase5-architecture.md) §2.2。此组件提供宿主/模型无关的**只读候选抽取协议**，不是新账本、授权门卫、默认处理器或采信判断。默认无模型 Worker、CLI/MCP、前台收件不因安装本版本自动变更。实际 Worker 与本机中心引擎的总装接线需后续 Wave 2 独立验收。

## 调用边界

仅供受信本机处理方内部调用 `memorystrata.anchor_extract.extract(book, scope, current, *, level, source_kind, infer, session_day=None, current_decision=False, targets=())`。调用方必须：

- 先按现行安全契约加载并核验 **单一密级分区**的 `Book`，已授权指定作用域、原件及当前模型/环境；`Book` 自身不携带一个独立授权凭条，`level` 参数仅是已核上下文，不赋予权限；不传入混合分区、模型临时构造、不可信工具参数中的 Book 或 scope。
- `source_kind="user"` 仅由已证真实用户原创输入的受信来源设置，禁止根据正文或模型自称设置。已知工具、模型、示例（`tool/assistant/example`）不抽取，来源不明由上游保留待核；不能以空候选替代原件权限/来源核验。
- `current` 必须是当前获准层 3 原文（最多 16,384 UTF-8 字节），绝不把邻文、旧总结或其他原件拼接成证据。若上游只传一段，须已核它是完整、独立、可回查的原件及决策单位，不能为通过校验截断条件。可选 `targets` 为调用方确实声明的完整键集合，非模型猜测；默认无预设。
- `infer: Callable[[bytes], bytes]` 必须是**独立已准入的精确字节发送适配器**。组件构造、筛查请求并传递字节，本身没有默认端点、HTTP 客户端、模型名称、凭据、网络或写入行为；不调用 `Broker.release` 取得权限，真实适配器必须对精确最终载荷按现行权限、污点、目的地及策略代次核验，不能信任模型自报或把本模块检查当作授权。请求及回应各 ≤ 65,536 字节；适配器自身负责传输/模型时限、成本与未决失败处理，不缓存真实高敏内容或重试越权。

目录 `anchor_catalog` 从传入 Book 当前 scope 的既有投影取键名及 `state/event/pattern/stop` 基础提示类型，上限 64 个、整个序列化目录 ≤ 4,096 字节；按键名排序，超出明确 `truncated=true`；不读取旧值、旧正文/出处、日期、源路径或另一 scope 的 claim 内容。即使某个已有锚点未显示在截断目录，校验阶段仍以同 scope 已核 Book 索引确定是否已有该键。模型不能发送新增/变更 scope、密级、权限、概率、确认或动作。

## 软引导和硬检查

请求是单个 UTF-8 JSON：`prompt`、`schema`、`input`（`untrusted/current/catalogue/targets`）。模型须依据自然语言判断是否为明确已采纳长期决定、状态或描述性规律；将意思相符的现有键作为路由提示，不把目录当作当前值证据；无预设 key 的新提议必须符合 `[a-z][a-z0-9_-]*(?:\.[a-z][a-z0-9_-]*)+` 且满足现有核心 64 字符上限。已存在的历史合法键仍可用；调用方事先明确的合法 targets 不要求用户原话写出键名。问题、未采纳建议、未来假设、一次性动作/结果、工具回显/报错及示例应为空 claims；语义判断走软引导而非穷举自然语言正则。明确来源非用户与 Markdown 围栏走代码结构门禁（纯围栏示例不抽取；混合围栏内容待核）。

模型回应的严格 Schema 要求唯一对象 `outcome` 与 `claims`：每项只允许 `anchor/kind/fragment/value/qualifiers/effective_basis/when`，最多 16 项、8 条逐字条件。字节上限、严格 UTF-8/JSON（含重复字段、额外字段、畸形响应）、键名/targets、原文连续引用与条件逐字保真均由代码复核；所有请求正文、最终编码请求、模型回应原字节及解析后的字段均经过现有 `security.screen`，疑似凭据硬拦截，格式化内容最低保护级别高于已准入分区则失败关闭。诊断只含固定原因码，不返回恶意回应、疑似凭据、异常字符串或片段内容。

目前采取保守完整决策单元：`fragment` 必须是当前原文精确连续子串，`value` 必须在 fragment 内，`qualifiers` 每个同时出现在两者；为避免模型省略未声明条件，单次提议仅在 fragment 等于当前原文除外侧空白的完整连续单元、value 等于 fragment 时接受。跨段条件如果同属完整原件必须全部保留；不能确定多话题边界就保留待核，不跨段拼接、改写/裁剪原文或用空条件列表证明完整。此规则只证明原文字节未丢失，不能证明模型语义理解、路由和真伪；真正多主题段落切分与语义准确率仍需独立评估。

## 生效日与候选信号

- `effective_basis="explicit_date"` 且 `when="YYYY-MM-DD"`：精确日期必须占据原文独立、明确的生效日期语法角色（例如“自2032-03-07起”或“takes effect on 2032-03-07”），并与唯一可核日期一致。时间戳前缀、标题/记录日期、无关日期、存在生效歧义或不支持的表达不选为生效日；保持未知并记录原因。
- `effective_basis="session_day"` 且模型 `when="unknown"`：明确当场拍板、即时生效，须由受信调用方独立确认当场拍板且即时生效（`current_decision=True`，必须同时提供合法 `session_day`），且模型提议同向；默认 `False`，即使日期已提供、模型自报即时生效也只能输出未知。原文有明确其他日期角色或明确生效未定时不能拿会话日替换。即使双方同向也只是候选日期，不等于确权。显式 `True` 而未提供合法日期、传入非布尔参数均在调用适配器前拒绝；默认 `False` 或模型未同向时保持未知。此契约与已合入的 #276 受信日期默认值对齐，不改变独立显式日期角色校验。
- `effective_basis="unknown"`：追述模糊历史、仍待定或无法判断时 `when="unknown"`，`routing.valid_from=null`；绝不猜日期。已有同键提议保守给出 `verify_change=true`，即使模型宣称一致也不据此消除旧值重验；正式冲突与实际采信仍由既有权威结算与 `memory_check` 处理。无权限看另一密级值时，本模块绝不自行查它或另造替代现状。

## 消费形状

返回 `outcome`（`ok/degraded/rejected`），通过形状与证据校验的 `claims`，和同序 `routing`（键、是否新提议、有效日期来源、valid_from、candidate_only、status=candidate、review_required=true、verify_change），另有 `audit.reasons` 固定原因码计数、`candidate_only=true`、`review_required=true`、`retain_for_review=true`。

claims 保留待转换的 `anchor/kind/when/fragment/value/qualifiers/grade`，grade 仅为 `reported`（候选来源报道，不是置信度或正式资格）。claims/routing/audit 都不是账本事件；不得直接交给 `Worker.assessed` 或 `book.check_claim`。后续 #303 的受信转换必须保留完整当前原文、合法 ID、逐字 qualifiers 以及 routing/audit 审计轨迹，对当前权威原件、作用域、允许的模型与证据等级独立重验，保持新键或未达阈值的候选观察池，不越过人工终审。部分有效、目标覆盖缺口、未知时点、模型空提议都不能由本模块宣告原件已经完整消化或采信；标记新键的语义同义关系也尚待复核。

新组件没有任何持久化、正式态转正、撤回或审批调用；只读 Book 不修改权威事件、旧值、概率、参数及缓存。

## 验收

`tests/test_anchor_extract.py` 使用纯虚构中英文原文、真实 Book 合成事件与离线确定性字节 Callable，并检验同作用域过滤、字节/条数约束、精确条件保真、日期、候选与重验标签、畸形与筛查。模块纳入标准 pyz 的显式 MODULES 单行；本机源及成品外独立导入验收验证真实代码入口，不安装/访问真实宿主、不发起模型请求。真实模型的路由准确率、漏提/多提、漏条件、日期判定、中文英文及独立留出样本盲测仍属 #84，当前合成 Stub 仅验证软引导接口、调用方独立确认日期闸门与候选协议行为，不构成真实模型语义准确率证据。三平台正式 CI、外部真实宿主及业务验收另分层报告。
