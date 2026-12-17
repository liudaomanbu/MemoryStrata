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
