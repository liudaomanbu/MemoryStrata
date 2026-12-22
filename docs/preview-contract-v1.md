# 预览契约：memorystrata.p12/1

> 本页保留旧版底层回放与迁移试验背景，不是当前项目入口的说明。正式工作区默认使用 Markdown + Git；运行中的项目操作见[项目接口](project-api.md)。

此页描述当前单机合成预览**已实现并可测试**的约定，不是完整产品 schema。协议定义见 [wire.py](../memorystrata/wire.py)，读写规则见 [ledger.py](../memorystrata/ledger.py)。使用受信本机操作员；不同密级标签、作用域和目录本身都不做身份认证。

## 1. 交换包和字段

`{snapshot, sha256}` 是一个 UTF-8 JSON 对象，不是 JSONL，也不是 Git commit。快照为 `format`（固定 `memorystrata.p12/1`）、`level`（预览中的 `private` 或 `sensitive`）及可省略的有序 `history`。历史中一项就是一次逻辑发布的 `{request, receipt}`。空历史相当于第 0 版。

| 对象 | 必填字段 | 可选字段及说明 |
| --- | --- | --- |
| 请求 | `operation_id, base, level, published_at, policy` | `sources, records, decisions, scan_to, resolve`；至少产生一项实际变更 |
| 收件 | `receipt_id, seq, origin, edition, issued, received, sha256` | 协议形状允许省略 `bytes`，但完整发布/恢复**必须**含非空、规范 Base64 原件并校验 SHA-256；`gap` 有 `reason, retry_when` 和可选 `excluded_anchors` |
| 记录修订 | `id, revision, kind, level, scope, anchor, valid_from, timezone, status, confidence, created_at, updated_at, author, evidence` | `value, decision, links, body, extensions`；发布**必须**有非空 `body`，`state` 须有非空 `value`，`stop` 不得有非空 `value`。未知可信度用显式 `null` |
| 证据与链接 | 证据：`source, fragment, event_group, direction, grade`；链接：`id, revision` | `direction` 只支持 `for / against`；档位和事件组只是输入标签，不被自动计权 |
| 人工裁决 | `id, target, reviewed, reviewer, at, reason` | `target` 是固定的记录 ID 与修订号；`reviewed` 是实际审阅的收件 ID 列表。预览校验引用，不验证审阅人身份 |
| 回执 | `operation_id, version, previous_receipt_sha256, payload_sha256, affected` | `affected` 是排序后的变更标识；首个回执的前序摘要为 `""` |

- `receipt_id` 标识一次到达，`seq` 在分区内从 1 连续递增。同字节可以有多个收件 ID 及序号；迁移不能按字节摘要合并收件。`issued` 可为 `unknown`。原件不是路径、标题或摘要的同义词。
- 一条记录用 `id` 标识，一份逻辑修订用 `id + revision` 标识。证据从收件 ID 取原始对象；链接固定到同一分区完整历史中的具体修订，不随最新版本移动。数据契约可携带同密级跨作用域链接，只验证目标存在，不因此授予跨域访问，也不支持跨库链接解析。
- 公布、收件和核验时刻使用 UTC `Z`，最多 9 位小数；公布时刻不能倒退，可以相同。现实时间 `valid_from` 到日，`timezone` 是保留且同锚点一致的标签，不做时区转换。没有存储 `valid_to` 字段，结束点由查询结算。
- 最外层摘要是规范化快照的 SHA-256；每个回执绑定规范化请求和上一份规范回执。输出字段顺序和可选空值省略由协议控制；外部文件缩进和最后一个换行不影响逻辑摘要。摘要用于完整性检验，不是签名。

## 2. 修订、生效与拒绝

| 输入或查询条件 | 当前行为 |
| --- | --- |
| 首个 / 后续修订 | 首版号为 1，不能首写 `retracted`；后续只能加 1，保持 `created_at, scope, anchor, kind`；`updated_at` 取本次发布时刻。以前一修订有人审阅时，本次须提供指向新修订的新裁决 |
| `candidate` | 可用 `valid_from: "unknown"`，可按 ID 和修订取证；不出现在正常事实查询 |
| `accepted` | 不经人工的预览输入需要数值可信度和至少一个正向证据；无自动阈值、无评分学习。可信度能保存 0–1 或未知，不应把任一数值视为身份、阈值达成或真实核验 |
| `disputed` | 正式读返回 `disputed` 和有争议的依据，而不是值；同一生效日的互斥投影也不靠排序选赢家 |
| `retracted` / `stop` | 撤回修订使错误投影不再进入当前现实线，旧发布前缀仍可审计；已接受的 `stop` 则从其生效日产生现实空档。这不是全产品生命周期或终态转换表 |
| 时间 / 扫描 | `--valid-at` 查询半开区间；`--known-at` 截至 UTC 认知时刻，或使用 `--version` 精确选择历史前缀，二者互斥。未扫完或有可能相关的未决缺口则 `pending`，不返回旧值。扫至末端不等于消化完成 |
| 拒绝提交或恢复 | 错分区、非法状态/时间、未扫或仍有缺口的证据、坏裁决或缺失的固定修订、同一发布重复记录、断裂回执等均拒绝；已发布版本不变。读取损坏的本地账本也失败，不把损坏当空库 |
| 幂等 / 并发 | 同操作 ID 与同规范请求返回原回执，即使 `base` 已落后；同 ID 不同内容拒绝；新 ID 的旧基线拒绝。先写进事务/新树，校验后再发布 |

这些是**受信调用者指定枚举**时的校验和读侧后果，不是自动状态转换引擎。真实变化应追加有新生效日的事件/记录；不能借修订和覆写让过去的现实状态无故消失。

## 3. 载体粒度：可换载体，不换逻辑身份

| 内容 | Markdown/Git 实验桥产物 | SQLite 预览 |
| --- | --- | --- |
| 一次发布 | `manifest/<至少六位的发布序号>.json`，含请求与回执以及分离对象的列表；`manifest/header.json` 指定格式、分区、版本及包摘要 | `operations` 每个发布一行，存版本、操作 ID、请求和回执；`metadata` 一行记录版本与摘要 |
| 一份收件 / 一份独立字节 | `raw/<receipt_id>.json` 每次收件一份元数据；`objects/<sha256>.bin` 按字节去重 | 收件与经 Base64 编码的原件在请求中；本预览不承诺数据库层物理去重 |
| 一份记录修订 / 一份裁决 | `scopes/<scope>/{inbox,facts}/<id>/r<至少六位的修订号>.md` 一修订一文件。候选入 `inbox`，其余历史修订入 `facts`。前置区为 JSON，正文 UTF-8 原样保存。每份裁决为 `decisions/<id>.json` | 修订和裁决仍在请求中，不是各用一张表；读时从逻辑历史回放 |

目录和文件名是**本版写出布局**，不是身份、通用 Markdown front matter 或生产授权。Git 恢复只能写新裸库，锚定 `refs/heads/published`；重新装载可更换 Git commit ID，逻辑版本、正文、证据和回执仍须相同。权威已提交内容不是可任意编辑的工作区；[受控草稿实验](manual-markdown.md) 另有确认流程。交换包用来验证、迁移和恢复，不是在线双写。

## 4. 兼容性边界与复测

- 已发布的 v1 向量和规范包校验值必须继续可读。整个记录或其他对象的未知核心字段，以及未知 `format`，目前拒绝。没有未经验证的降级；如果将来要改变含义或格式，另定版本和转换测试。
- `record.extensions` 是专用不解释的扩展容器。非空扩展对象在两种载体往返；嵌套 JSON、数组顺序、精确数字词法（如 `1e+02`、`-0`、超出原生精确范围的整数）保留，扩展对象第一层按键排序。不承诺保留输入 JSON 的空白或字符串转义写法。包括扩展在内的重复键（含只差大小写）和非法 UTF-8 JSON 不接受。正文不同于 JSON 序列化：测试会核对 Markdown 换行和字节。
- **未实现或未定案**：完整记忆原语、综合页/导览层、来源或模型可靠性参数、权重、各作用域转正阈值、跨级链接及鉴权、生产清除/恢复、真正增量索引、正式的长期源布局、适配器 API 及 schema。SQLite 是此 CLI 的试跑默认；不代表生产存储选型。仓库中的 [应用内隔离演示](isolation.md) 不等于 OS 隔离。

运行定向契约测试和现有迁移演示（Windows 把 `python3` 换为 `py -3`）：

```sh
python3 -m unittest discover -s tests -p "test_contract.py" -v
python3 -m memorystrata demo --git
```

需 Python 3.11+；完整的适配器对照需 Git 2.28+，没有 Git 会明示跳过相应测试。用的是全新的、合成数据临时库。

## 5. 项目日志的可选原语：独立命题与综合页

这是同一项目 Git 账本上的两个显式事件，不是新库、另一个应用或一种 v1 迁移。由本地受信操作员通过现有 `project admin` 的 `submit` 写入，`receipt` 可按事件 ID 复核原始提交。旧的 `assess.kind=pattern` 继续按历史槽位重放，**不静默改义**。已发布 v1 向量、原子状态的双时序和点事件不变。旧版本对不认识的新项目事件不会重建为已确认事实。未增加 MCP 工具、身份认证或生产环境验收。

- **`pattern-revision`**：`pattern` 是作用域内稳定逻辑 ID，不是现实状态的锚点；`previous` 必须是前一修订事件 ID（首次为 `null`）。`patch.statement` 是一个 `{receipt,fragment}`；`conditions` 和 `exceptions` 是这种引用的列表。只替换提交的字段，未提交字段照旧，因此补例外不会抹去条件；显式传空列表才清空该字段。每次变动的 `basis` 也必须是本作用域已处理、可用的原件原文片段。维护初次记录和最后修订时间，无虚构的现实起止日期，可并存多条命题。层 3 原件保留每次补充、更正、退池与撤回。
- **确权**：`status` 为 `candidate / accepted / retracted`。人工终审须附 `decision={actor,reason,snapshot}`；`snapshot` 必须精确包含此次 `pattern,previous,status,fields,basis`（`fields` 是补丁应用后的完整陈述、全部条件与例外及其原文引用）。受人工终审保护的版本即便只改一条例外或退池也须重新明确复核；模型不能撤销该决定。这里沿用受信操作员入口，不把 `actor` 字符串当作身份凭据。
- **受规则采信**：没有人工决策时，只有提供已按既有校准策略确认的同作用域 `rule_claim` 才能发布正式命题。须为现行、已核验的正向 `pattern` 候选，来自陈述所引同一原件，值与被确认的原文陈述完全一致；不能用它批准新归纳的条件或例外。重读时重验原依据：不再达线则退池，争议或待核时不放行，综合页也不再交付旧正文。这里没有默认概率或新门槛；独立的人工终审不会被规则重算推翻。
- **`synthesis-revision`**：`page,previous,body,upstream,navigation` 必填。上游只允许显式引用本作用域已处理的原始 `{kind:"source",id:收件ID}`、已定型的点事件/原子状态 `{kind:"event"|"state",id:提议ID}` 或正式命题 `{kind:"pattern",id:命题ID,revision:修订事件ID}`。程序查真实来源与当前状态，不信调用方给的一层标签。页 ID 只能写在 `navigation` 用于跳转；不能充当事实，也不能拿另页的发布回执冒充原件。导航互链不影响上游证据。读当前综合页前重验依赖与原件到达水位；有新原件、上游过期或被退池时只返回 `pending`，不交付旧正文。覆盖水位是已处理的本作用域最后到达的收件 ID，不是原件的签发日。
- **可核验范围**：同一前缀应逐字节重放出同一交换包和相同独立命题/综合视图；已拒绝的一批事件不移动已发布 Git 引用。本次只实现核心及受信写入入口。导航与引用类型的机器校验不能判断自然语言综述是否忠实，不能证明真实宿主交接或真实业务质量。

例如，以下为 `pattern-revision` 的合成 `data`，需先捕获、处理过示例 `r-one` 的相应原文：

```json
{"pattern":"tile-dry","previous":null,"patch":{"statement":{"receipt":"r-one","fragment":"Use the matte tile."}},"status":"candidate","basis":{"receipt":"r-one","fragment":"Use the matte tile."}}
```
