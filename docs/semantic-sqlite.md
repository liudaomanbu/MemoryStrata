# 可选本地混合语义召回与受信推理端点

对应 [#276 / P5-5](https://github.com/liudaomanbu/MemoryStrata/issues/276)、[#269](https://github.com/liudaomanbu/MemoryStrata/issues/269) 及[总控安全裁定](https://github.com/liudaomanbu/MemoryStrata/issues/276#issuecomment-8036367071)。本模块不是第二套事实源、授权系统、模型安装器或驻留服务；当前默认不调用外部模型、不使用语义索引。既有 Markdown + Git、双时序、确权、出站与采信检查不变。

## 1. 受信本机进程内的可丢弃索引

仅由受信宿主构造，不能由 MCP / JSONL 的模型请求指定路径、模型、密级、服务、源版本、数据集合或授权。为一个实际已签发的会话、日期、已核模型版本/维度/池化构造独立实例。这里的 `local_encode` 是可信且纯本机进程内的确定性计算接口，不是 HTTP 服务；下面只说明 API，未安装模型：

```python
from memorystrata.semantic_sqlite import LocalEncoder, SemanticSqliteBackend

encoder = LocalEncoder("synthetic-embedding-v1", 2, "mean", local_encode)
backend = SemanticSqliteBackend(workspace, session, day, encoder)
# 首次显式构建或时效落后后重新构建；失败不影响词法。
backend.build(("sandbox", "private"))
# 首选绑定当前会话的入口。
nav = backend.navigator()
result = nav.recall(session, "sandbox", day, query="citrus", mode="question")
```

`backend.navigator()` 实际核对召回传入的会话对象与原绑定对象；误传不同会话时自动退回既有普通召回，不借用原绑定会话访问语义缓存。直接构造 `Navigator(workspace.broker, semantic=backend.index())` 仅为兼容既有 `SemanticIndex` 的受信内部用法，由调用方自行确保始终是同一绑定会话；它不是可跨会话复用的等价入口。

- Builder 只从该可信 Workspace 的真实 Broker 生成当前正式词集合；不是调用方提交任意文本/ID/Header 的接口。完整重新读取已发布 Git 归档与恢复水位、跨分区统一解析及授权。候选、待核、争议、失效旧值、原件全文和其它作用域均不进向量库。原 Broker 为跨密级依赖核验仍可在可信进程内读取自己的物理分区；这里的零未授权读回/外发指不会把这些分区的文字交编码器、写缓存或返回调用者，不声称改造 Broker 内部存档校验。只允许每个文件一个普通 `(scope, public|private)` 交付分区，已获准受保护分区的高密会话也不开放这个磁盘路径。密级与污点不因可搜索、已缓存或模型名称而降低。
- 仅在 Workspace 自己的 `cache/` 创建每分区独立命名的 SQLite 文件；文件名用内部摘要，避免明文作用域名。POSIX 以 `0600` 创建并核验所有者权限，目录为受信 owner-only；Windows 的 `0600` 是 Python 创建模式/读写位，实际 NTFS ACL 继承受信工作区目录，**不把 chmod 当作 Windows 私有 ACL 证明**。拒绝静态符号链接、重解析点、多硬链接、越界、未授权、异常 schema、未知 WAL/journal/SHM，不会跟随或修复它们。采用只读 `mode=ro&immutable=1`、`PRAGMA trusted_schema=OFF` 及参数化查询。更新用同目录唯一临时文件完整构建后替换原派生文件，不改账本；并行变化时弃用本轮。既有同机同账号不受信进程不能直接访问文件的 OS 隔离仍是前置条件；这不是针对可改写任意同账号文件的密码学完整性保护。
- 表头逐字段绑定 `SemanticHeader`（`source_version`、`partition`、`model`、`dims`、`pooling`、`view`、`tokenizer`），另绑定 workspace identity、policy、context epoch、日期和行数；只保存正式字段 ID、输入的 SHA-256、归一化有限向量及一致性摘要，不保存原文或完整字段值。摘要用于发现损坏/不一致，不是源权威或模型数值的真实性签名。缺库/失配/损坏/异常时，返回空语义投票，不能遮蔽词法、必需依赖或争议警示。
- Search 先重算授权结果并绑定真实源证明及会话；仅在当前已核 `eligible` 与该分区正式词集合完全一致、当前查询经 `screen`、污点及权限核验后，才打开磁盘并逐一读匹配行。每次返回前重核已发布引用与实际归档字节、恢复下限、授权状态；撤权、世代切换、源变化、未知身份及模型变换时不能借旧缓存工作。实际返回仍由 `Navigator/SemanticIndex` 复核。对 query/文档向量退化、空向量、NaN/Inf、维度不符、计算异常同样退回词法。Cosine 正分排序和 RRF 是候选导航排序，不是置信度/自动转正概率，也没有强制命中数。
- 只有当前仍获准且输入摘要、同一分区/库身份/授权世代/策略/模型/维度/池化/分词器完全匹配的条目才能增量复用；不从其它分区迁移向量，读取旧库时只按当前获准 ID + 文本摘要选择行，不枚举不再获准的向量。日期与发布版本推进需要显式新快照和完整新表头。不自动触发模型或索引重建；缓存文件删除后读取自动回到词法，重新建立同一确定性本机编码器可再得同结果。现实推理模型若换版或不确定，不能承诺数值逐字一致。当前 bounded size 为 64 MiB、4096 项/维及 8 MiB 本轮源文本总量，超限不使用该加速层，不截断证据。

该模块额外重核发布物理字节与权限，未测性能收益；不能以索引或旧 OID 代替真实存档完整性验证。

## 2. 独立的 HTTP/TLS 端点适配器（不挂入 Navigator）

`EndpointConfig` 指定真实模型 API 方言 `openai_compatible`（各兼容端点）或 `gemini_native`、用途 `embedding|extraction`、**精确操作 URL**、模型名、独立固定版本、显式 `admitted_levels`，以及 embedding 预期维度、超时和最大响应 JSON 字节数。不会自动在端点发现/切换模型；端点的自报名称仅作为不一致时的拒绝条件，绝不是独立模型身份认证。OpenAI 兼容传输不自动声明每一家都有 Embedding 能力；不支持即返回不可用。Gemini 需将 model 固定于其原生操作路径。

`EndpointAdapter.embed(...)` 与 `extract(...)` 都必须由**可信宿主**明确传入活 Broker / Session、scope、来源密级 `level`（只能提高真实上游最低级）、与配置 URL 完全相同的 `destination`、Broker 已登记的目标 `target_level`；默认禁网络。HTTPS 必须显式开启 `allow_external` 且标准 CA 校验；本轮仅显式 `loopback_test=True` 的字面 `127.0.0.1` 临时明文假服务允许测试，拒绝真实 credential、其它 HTTP/别名/代理/重定向。凭据如未来获准真实 HTTPS 部署，由可信宿主单次传入运行时 header，不在模型请求、URL、索引、日志、任务或配置中持久化；无默认读取环境变量、明文退回、隐式转发或重试。本模块不安装、登录、连接任何真实模型。

每次发起网络连接前：

1. 复用既有 Broker 的活会话、scope 与可读级别授权（read grant）检查；核当前污点、实际来源级别、作用域默认密级及最终序列化 JSON 与解析字段的 `screen` 最低保护级别。将这些保护要求取最高；必须属于受信配置 `admitted_levels` 并通过既有可读级别及下述出站许可。端点声明、低级参数、索引命中不能授权，也不能下调该水位。这里**未新增** `collect` / `process` / `raw_access` 角色门卫；现有对应的采集、评估、原件读接口仍遵循各自的规则。Wave 2 接真实抽取入口时，是否必须校验 `process` 角色由总控与所有者另定接口。
2. 精确目标必须与 Broker 的 destination map 一致。调用既有 `Broker.release` 对**实际最终 JSON 字节**发出许可；若涉及更低目标，另需同会话/作用域/动作/目标/字节的有效单次审批（必须同时满足端点 admitted_levels；审批不扩大端点能力）。可信方可用 `embedding_payload()` / `extraction_payload()` 取得完整 JSON，按原有 owner 通道申请绑定动作 `semantic-embedding` / `semantic-extraction` 的批准，不会自行生成批准或外发。
3. 才建连接，真正发 JSON 前重新检查活授权；HTTP 3xx 不跟随，任何超时、不合法 JSON、响应上限、NaN/Inf、错误维数、模型标签不一致、非文本抽取或撤权均返回 `None`。不返回服务错误、payload、凭据或内部路径。请求一旦获准发出，随后撤权只能阻止尚未发出的内容和此次返回，无法撤回此前实际交付；审批若已经消费，不因服务失败自动恢复，也不自动补发。

标准库 `http.client` 不使用代理环境变量；HTTPS 使用 `ssl.create_default_context()`。请求上限 256 KiB；响应 JSON 上限最高 2 MiB，显式 socket 超时及连接完成后按同一绝对期限的独立截止计时器（大于 0 且至多 30 秒），只 shutdown 本次私有 socket、不会取 Broker 锁，切断慢速响应头/正文的逐片发送；DNS、建立连接及系统调度并非 Python 的严格全程实时保证。为保证既有无授权代次扩张，本轮独立端点调用在 Broker 锁内执行有界的连接、请求与结果复核；可能阻塞等待该 Broker 的其它调用，不是热路径性能方案。后续异步总装要另外处理授权生命周期和排程，不在当前共享索引查询中接入。真实服务的身份、运营策略、网络隔离、计费和返回质量由后续单独验证并授权；此 API 不进入 Wave 1 `LocalSemanticBackend.open/search`（该接口没有当前真实 Session），Wave 2 才能从可信宿主作明确接线。当前独立适配器仅消费既有 `Broker.release` 的单次审批（适用时）且禁用自动重试，**尚未实现** [出站访问契约](access.md) 要求的真实发送方持久业务递送/幂等记录。Wave 2 开启任何真实网络或模型调用前，必须由实际可信发送方补齐这项契约。Wave 1 仍禁止真实公网请求、真实模型调用及使用真实密钥；仅受控字面环回假服务与合成数据验证本组件。

## 3. Anchor 软引导与候选校验

`anchor_prompt(anchors, original)` 只构造指令与隔离的原文数据；不采集、不发网络、不执行工具。目录限定由可信调用者提供的当前 scope 已获准摘要。联机抽取只可使用上一节独立受信入口。

`validate_anchor_proposals` 对模型返回的候选列表严格校验：仅已有 key 或合规小写 `domain.topic`（可含更细点分段）；`fragment` 必须是源文本逐字连续子串，不归一、不修正；每条 `qualifiers` 也须为原文精确文字，调用方已独立识别的必保限定词缺一即拒绝，完整保留全部所报限定词和未裁剪原始 `source_context`。不能靠正则/模型自报证明自然语言所有条件均正确识别；否则即使片段真实也可能省略例外。为此不删除原文上下文、所有结果始终候选且 `review_required`，后续必须对照完整原件核实，而非以片段构造立即生效事实。禁止输出中自选权限、密级、确定性或模型日期；可信宿主明确知道当场拍板及 `session_day` 时，且模型候选时间标签为 current，才把会话日作为候选生效日；任何模糊追述/未核时间保持 `unknown`。不修改主账本、原工作记忆或自动采信。

## 4. 复验与证据边界

```sh
python3 -m unittest discover -s tests -p test_semantic_sqlite.py -v
python3 -m unittest discover -s tests -p test_hybrid_recall_and_hints.py -v
python3 -I tools/build_zipapp.py dist/memorystrata.pyz
python3 -I tools/accept_project.py --program dist/memorystrata.pyz
```

专项使用真实 Git 与 SQLite、现有 Navigator/Broker、确定性本机 fake 和实际源树之外的标准安装包；HTTP 方言仅用独立字面环回假服务，记录请求次数验证零请求拒绝、精确审批、无重定向、超时、超量、坏响应和候选校验。其余标准全量串/并、正式 CI、真实外部宿主、模型、GUI、业务及语义质量/性能应分别记证。没有实际模型 API、实际公网、付费、凭据或业务数据，不声称已完成真实外壳/实际源采集/Wave 2 总装。
