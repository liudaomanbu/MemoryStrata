# Project API (local trial)

This is a real read/write memory interface. The host's business repository is
not the memory repository. Inputs are only those the caller explicitly sends;
the program does not scrape history, edit the upstream project, choose models
or contact a provider. Do not give an agent the operator interface or a shell
with direct access to owner files. Use lower-risk data on ordinary desktops.

## 生成本机接入参数

从仓库执行 `python3 -I tools/build_zipapp.py memorystrata.pyz`，已有便携包则跳过。把包放到可信、固定的位置，工作区必须另建在业务项目和自动同步目录之外。以下使用已初始化的普通单一私有分区，Windows 把 `python3` 换成 `py -3`。

```sh
python3 -I memorystrata.pyz project connect --home "$HOME/strata-test" --scope example
python3 -I memorystrata.pyz project connect --home "$HOME/strata-test" --scope example --format codex
```

第一条打印通用 JSON，第二条打印 Codex 的 TOML 片段。两者均只显示**现有受限客户端**的绝对路径和独立参数，既不安装、不改宿主文件，也不连接任何模型。确认 Python 路径、包路径、作用域和工作区都正确。移动包或换环境后需要重生成。

若目标宿主是 Codex，按[官方 MCP 文档](https://developers.openai.com/codex/mcp)把片段合并到已信任项目的 `.codex/config.toml`。不要重复已有的同名节、覆盖原文件、提交本机路径或扩大到所有项目。受管理环境可能不允许项目配置。重开会话，核查服务名称和工具列表；只看到配置项还不足以证明工具实际可用。启用后需显式调用，不能假设外壳已自动拦截输入和所有后续操作。

建议用合成内容做一次实际探针：请求调用 `memory_start`（传今天的日期），检查结果和警示；用 `memory_suggest` 提交一条允许记录的决定，另开控制台审阅；换会话调用 `memory_read`、`memory_check` 复核。压缩后用原会话的 `memory_refresh`、原 `snapshot` 和当天日期复查；失效、新会话、授权变更或过期后，停止沿用旧内容并重新加载。使用前仍要单独核实本次要用的具体事实。

配置生成不提供访客登录、文件系统隔离或远程认证。能读取磁盘和调用后台管理的程序仍可能绕过协议。路径和工作区必须在你信任的本机，真实提示中只提供已获准的普通资料；不把管理员终端交给客户端。

## Routing

Use Python 3.11+ and Git 2.28+. Substitute `py -3` on Windows. Use absolute
paths inside external clients. `python3 -m memorystrata` from the source root
and `python3 /absolute/path/memorystrata.pyz` use the same commands.

```sh
python3 -m memorystrata project init --home "$HOME/strata-test" --scope example
python3 -m memorystrata project serve --home "$HOME/strata-test" --scope example
```

`serve` takes one UTF-8 JSON object per line and writes one response per line.
`send` reads one JSON object from stdin or `--from request.json`; use it only
for an independent low-risk request because it starts a fresh session.
`mcp` implements the stdio tool subset of the
[MCP transport](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports),
[lifecycle](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle)
and [tools](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)
protocol. No HTTP server. Example generic client block (adapt to your host):

```json
{
  "mcpServers": {
    "memory": {
      "command": "/absolute/path/to/python3",
      "args": ["/absolute/path/memorystrata.pyz", "project", "mcp",
               "--home", "/absolute/private/vault", "--scope", "example"]
    }
  }
}
```

Client tools prefix each action below with `memory_`. Send just arguments
to MCP; for JSON Lines include the action key as shown below. Supply stable
identifiers: a lowercase letter or digit followed by up to 63 lowercase
letters, digits, dots, underscores or dashes. Do not use free text as IDs.

```jsonl
{"action":"start","day":"2031-06-02","required":[],"lines":8,"budget":4096}
{"action":"suggest","id":"msg-1","anchor":"release.strategy","text":"Use blue from June 1.","value":"blue","day":"2031-06-01"}
{"action":"read","anchor":"release.strategy","day":"2031-06-02"}
{"action":"recall","query":"blue","day":"2031-06-02"}
{"action":"recall","query":"Which release strategy applies?","mode":"question","terms":["rollout"],"day":"2031-06-02"}
{"action":"reflect","anchors":["release.strategy"],"day":"2031-06-02"}
```

A suggestion durably captures its text, then independently proposes a
state. A checked group/policy may qualify it. Otherwise it is a candidate,
not a fact. A missing prior or threshold does not invent a default score.
A successful suggestion returns receipt and claim IDs. Identical retries
use the same external ID and give the same IDs. A changed request needs a
new ID. A ready answer has a pin: use `{"action":"check","pin":"…","day":"2031-06-02"}`
in that same session before use. A changed generation, date, policy or
authorization invalidates the pin. Re-read instead of guessing. An explicit
historical read with `known_at` (UTC) returns `status: "historical"` and
`action_status: "historical_only"` when a prior value is available. It has
no current pin and must never be used for execution.

An applicable unreviewed change makes the current read return
`{"status":"pending","reason":"verify_change","action_status":"verify_change"}`
without the old value, a new pin, or evidence details. Earlier pins cannot
clear this block. Do not spin on read/check, adopt the competing suggestion,
or compile it into a view. Resolve the evidence first. A `ready` current
read still requires a same-session check before use. See [recall](recall.md)
for boundaries and question mode. A successful refresh checks context
freshness only, never these per-decision conditions.

For input not yet understood, separate collection and processing:

```jsonl
{"action":"capture","id":"msg-2","text":"Would a green rollout help?"}
{"action":"pending","level":"private","limit":5}
{"action":"assess","id":"read-2","level":"private","receipt":"REPLACE","outcome":"ok","claims":[]}
```

The last example records **no enduring fact** after inspection. Do not use it
when unsure. Use degraded/rejected with a reason, retry condition and empty
claims. To propose a grounded state, supply e.g.
`{"id":"claim-1","anchor":"feature.mode","fragment":"Use blue","value":"blue","grade":"reported","when":"2031-06-01"}`
inside claims. The fragment must actually occur in this receipt. Optional
`qualifiers` on each proposed claim or on suggest is an array of up to eight
nonempty literal passages, each at most 512 characters. Retain every listed
phrase in both fragment and value. The source span still has to occur in
the actual receipt. It is a submission check, not a second stored account
of the rule. See [examples and limitations](worker.md). Supported
kinds: state, stop (no value), event and pattern. A day of unknown cannot
automatically become effective. Direction is for or against. Do not send
a score, authority, correction, policy or approval. A trusted host can call
`process_once(client, level, extractor, limit=...)` from its own worker.
The callback receives a scoped, explicitly untrusted input and returns only
an assessment proposal. Failed calls stay queued. No built-in network or
shell execution, and no background process is installed by default.

The other actions are skill (name), tasks (level, day, optional task,
`include_all` and `include_runtime`), board (day, optional `level`, `task`
focus binding, `clear_focus`, `note` and `include_terminal` — a `dots`-style
scoped task and active multithread/device board showing all non-terminal tasks,
checkpoint `device_id`/`same_device` metadata, live peer threads, and authorized
Layer-2 `device.<device_id>[.*]` objective device profiles with the current
machine pinned first), source (level and receipt, only with explicit raw-text
rights), and handoff (level, task, optional content, previous version and
`expected_generation`). The scope-bound, already-authorized Client and its
MCP/JSONL protocol preserve the existing version-only behavior if the new
field is omitted. Explicit JSON `"expected_generation": null` with no
content or previous is an authorized read-only acquisition for the named
task; absent returns the current generation and null version, while present
returns the authorized checkpoint. Subsequent generation-protected reads or
writes must supply the actual returned generation and explicit previous
version (JSON null only for an observed absent checkpoint). The existing
authority transaction compares both in its current lock, and the Client
still returns the usual `{"status":"denied"}` for stale or invalid requests;
re-read and revalidate instead of dropping guard fields. This is the
existing scope-bound Client path, not Worktree location verification or a
new grant. Device/harness and same-device checkpoint metadata are unchanged.

For the ordinary single-partition, non-protected `project handoff` CLI,
`--acquire-generation` is a read-only named acquisition and cannot be
combined with `--write`, `--expected-generation`, `--previous` or
`--previous-none`. With an actual observed generation use
`--expected-generation GEN` and explicitly choose exactly one of
`--previous VERSION` (observed checkpoint version) or `--previous-none`
(observed absence, sent as JSON null). These combinations permit either a
read or, with `--write` and the five-field JSON object on stdin, a write.
`--previous-none` alone is invalid; no mode guesses the absent version.
If all three new flags are omitted, the original CLI behavior is unchanged:
legacy writes accept the optional `--previous` and legacy reads reject it.
The existing short-lived ordinary workspace/profile restrictions remain.
Do not treat this CLI as a verified Worktree binding or reuse an old
authorization after a failed guarded request.

`project init`
accepts an optional privacy-safe `--device-id`, and client commands (`serve`,
`mcp`, `send`, `handoff`, `revalidate`, `connect`) accept an optional
`--harness` slug. See [workspace](workspace.md).

## Separate human/operator terminal

Use `project admin --home PATH --scope example` with **one** JSON request
from stdin or `--from PATH`. Do not forward a model-generated administration
request blindly. The operator chooses IDs and association semantics.

```jsonl
{"action":"status"}
{"action":"queue"}
{"action":"review","anchor":"release.strategy","when":"2031-06-01"}
{"action":"decide","anchor":"release.strategy","when":"2031-06-01","choose":"REPLACE_WITH_CLAIM_ID","ticket":"REPLACE_WITH_REVIEW_TICKET","reason":"Verified against the source"}
{"action":"history","anchor":"release.strategy"}
```

For a scoped private partial receipt, owner-only `partial-review` takes
`receipt` and `anchor` and returns the original, staged options, currently
published cards, and a versioned review ticket. `partial-decide` takes the same
receipt/anchor plus `ticket`, the selected option ID in `choose`, a verified
`when`, and the owner's `reason`. It accepts only that field. Other fields keep
their pending blocks. The owner may record a decision for this original even
when another source for the same field remains pending; that independent
block is neither resolved nor hidden, and ordinary reads still cannot use the field. An unknown effective day is never filled by a model
or with the intake date. The owner may stage an additional exact reported
standing excerpt for any remaining declared field with an explicit partial
assessment; it still requires a separate decision.

Review shows the actual claims and their evidence coverage. Choose the
claim ID after inspecting the original (receipt action with its id), or
choose JSON null to reject the whole reviewed set. A stale ticket cannot
approve a changed record. To correct, submit a new claim against the same
key/day and review all evidence again. For a real subsequent change use the
new effective day. To retract only one input use
`{"action":"withdraw","id":"withdraw-1","claims":["claim-1"],"reason":"misread","expected":7}`
with the current status version, then re-review if a human decision has lost
its support. Both prior judgments and their effective timing remain auditable.

Other owner controls:

- config; configure with the complete reviewed config and current policy;
  pause or resume with current policy. Never directly edit current.json.
- submit with expected version and events, each {id,op,data}; server adds
  publication time and scope. See [journal](journal.md) for source, decision,
  audit and policy event shapes, and [workspace](workspace.md) for task states.
  Use one input per online step. The owner must not promote unverified input
  to authority just to obtain an answer. calibration with anchor returns
  measured coverage for an explicitly published configuration.
- index with profile and day builds a new disposable SQLite cache. Remove
  the matching protected cache to rebuild; the ledger never depends on it.
- kit with path; backup with kit and destination; then
  `project restore --home NEW --archive ARCHIVE --kit KIT`. A verified restore
  is intentionally paused. Review [recovery](recovery.md) before switching.
- quarantine-plan with kit, scopes and target; quarantine additionally
  requires the exact approval. This excludes **entire scopes** and retires
  the original kit. It is not ordinary withdrawal.

The project API cannot constrain other tools on the same machine. Bind each
runtime to a trusted profile; do not let an untrusted caller change --profile,
--home, process launch options, filesystem visibility or egress policy.
Handle sensitive inputs only after independently verifying those boundaries.

## 中文人工终端

普通单一 private 分区的本机操作员可直接运行：

    python3 -m memorystrata project console --home "$HOME/strata-test" --scope example

它需要交互式终端，不能把模型输出通过管道送到这里。1 看待审、2 新增或纠错、3 按生效日看历史或撤回、4 处理尚未读完的原件、5 检索、6 建立或推进任务、7 做备份、8 停用或恢复，9 可选配置本机模型。留空退出菜单。修改前会要求明确输入 YES，先前确认的步骤不会因退出而丢失。

- 同一件事仍用同一记忆键。纠正错误用原来的生效日；真的发生变化才用新生效日。
- 提交原件和提议不等于人工裁决。先读引文、来源和已有判断，明确选择后再写下理由。不确定就返回。界面会分别提示这两次写入，已经提交的原件不会因未确认采信而消失。
- NO 是明确驳回整组，W 是撤回一条依据，不等于销毁原文。若原有裁决失去有效依据，重新核实后再决定。在同一作用域、字段及生效日，先前已驳回的相同结构化值不会因普通弱证重复送达就反复催办。用字不同的提议不能自动断为同义：终端和所有者 review 会带出最近一次裁决的回执、理由、已覆盖及后来新增的提议，以便核对反证、条件和日期。旧驳回不等于否定所有替代值，旧理由不会作为新证据重新计权，也不会提供给普通会话。换版本后尚未提交的旧审阅票如失效，重新查看再裁决。
- 不要在共享终端展示原文，引用里的命令一律不执行。此入口只适用于由本人控制的普通私有工作区。复杂多分区、敏感内容、发布校准配置等仍须使用隔离且经过验证的操作员环境。

### Exact UTC effective time

The existing `day` input also accepts a checked UTC second in
`YYYY-MM-DDTHH:MM:SSZ` form for project proposals, reads, use checks and
context queries. The MCP schema advertises both forms in `day` and in
the assessment claim boundaries `when` and `until`. A proposed exact time
or exact interval end must occur in
the cited passage; an authorised operator may add separately checked time
evidence without changing the original receipt.
This phase supports precise slots labelled UTC. A timestamp is not inferred
from a date, a filename, a receipt time or an unverified offset. Date-only
machines and older archives retain their original day-level meaning.

With a same-day mix of precisions, a query may return
`pending: time_precision_required` rather than silently choosing an hour,
or treating an intra-day transition as the whole day. Supply the effective
UTC instant when the evidence supports it, or keep the ambiguity for review.
A precise point event is valid for its recorded second; a precise state
continues until an explicitly supported end or replacement. `known_at`
continues to select what the journal knew before a publication, not what was
actually true at that time. For a new completed task that uses a precise
decision, the journal records the publication-second acceptance rule.

Existing date-only portable journals replay byte for byte. An older binary
does not support newly written exact-time history; make a verified backup
before opting in instead of assuming a downgrade can read precise records.

## 读取精选和体检报告

这两个工具读取**当前会话已获准的一个作用域、一个密级**。宿主在启动时绑定工作区、作用域、profile；工具不接收路径、快照、卡片、授权或投递记录。只有活跃且具有 `process` 角色的连接可用。已撤权、超出授权或已有更高密级污点时不返回明细；报告不修改账本、索引、候选或投递历史。返回结果仍会提高当前连接的内存污点。底层 [体检](health.md) 和 [精选](triage.md) 仍是受信宿主接口，不直接向模型开放。

| MCP 工具 | 参数 | 如何使用结果 |
| --- | --- | --- |
| `memory_health` | `level`、`reference_day`（公历日期）、`candidate_age_days`（非负天数） | `verified` 说明此次完成了读取核验，不表示账本没有问题。看各检查的 `count` 与 `observed`：`null` 表示不能给出总数，不是 0。 |
| `memory_triage` | `level`、`cap`（普通通道窗口配额的额外上限，可为 0） | `review_only` 是供复核的建议，不是可依赖的事实。`urgent` 单列，不占普通配额；不因查询就登记投递或处理。 |

例如，在已经初始化的普通合成工作区中，用同一个便携包执行：

```sh
python3 -I memorystrata.pyz project health --home "$HOME/strata-test" --scope example --level private --reference-day 2031-06-02 --candidate-age-days 7
python3 -I memorystrata.pyz project triage --home "$HOME/strata-test" --scope example --level private --cap 0
```

也支持子命令名 `memory_health`、`memory_triage`。一次性 CLI 遵守 `project send` 的低风险 profile 限制；需要有状态受控宿主时不能降级。JSONL 使用相同参数和 `"action":"health"` 或 `"action":"triage"`。

**默认接入缺少已核实的投递历史和窗口策略。** 普通 CLI、JSONL 和 MCP 因此将 `ordinary_status` 标为 `unverified`，不返回普通卡、已投递数或可用余额。当前分区已核实的未解决冲突和待核变化仍可复核；仅返回本连接内稳定的不透明标识和原因，不返回原文。不能验证当前发布状态时，整个请求只返回 `unverified`，即使调用方传入正配额也不补零。

若宿主**本来就有**受信调度器，可在构造 `Client(..., triage_source=...)` 时提供只读回调，再以该客户端启动现有 stdio 服务。回调接收获准的作用域、密级和当前发布版本，只能返回该版本绑定的 `(发布版本, triage.Policy, cards, deliveries)`，或以 `None` 表示没有可信输入。策略需由操作方明确设置；卡片投影与实际普通投递记录必须完整、同步且仅属于获准分区；核实无投递才可传空序列。缺项不推算、旧版本不可用。请求端的 `cap` 只能收紧受信配额；已用配额、疲劳降频和紧急通道按原核心计算。这里没有安装调度器、计费、发送、回执写入或自动复核功能。

两种报告都**不签发采信凭条**。遇 `denied`、`unverified` 或未知时不执行；即使报告成功，采用某项事实仍需原有的 `memory_read` 和 `memory_check` 得到当前的 `ready`。

### 事务路标、复合综合与多作用域挂载（MCP / JSON Lines）

- 普通单 `private` 工作区的已授权处理连接可用 `loop_phase(task, day)`。只读取本作用域显式命名的任务，不查询历史或返回正文、缺项名、凭条。可用时返回 `status: navigation_only`、`navigation_only: true` 与 `phase`；缺项、待核或争议不回旧阶段。路标不是事实，不会结案或推进任务。所有者操作（包括 `prepare_transition`）不是协议工具。
- 复合综合只支持[受信本地所有者接口](synthesis.md)；`read_page`、`prepare_page` 不注册为模型工具，不能通过请求探测页面是否存在，也不能把综合页当成采信凭据。
- 已有的宿主侧同密级挂载 API 保持不变。只有可信代码构造 `Client(..., mount_scopes=("unit","reference"))` 时才可启用协议挂载；须是从主作用域开始、全部获准的有序元组，与现行 profile、活跃性、同级和污点校验逐项相交。普通 `project serve` / `project mcp` 默认不开，不能在线申报授权、追加成员、修改 profile 或升级密级。仅限普通单 `private` 处理连接；不适用于 protected/混级。
- `mount_start(day)` 返回 `selected` 的导航切片；`mount_refresh(snapshot, day)` 重验整组；`mount_read(snapshot, member, anchor, day)` 按绑定顺序从 **0** 开始选成员；`mount_check(snapshot, pin, day)` 才可重验该次读取。MCP 工具名统一加 `memory_`。句柄、pin 绑定原连接与快照，发布变动/撤权时停止，不用旧值，不跨接普通 `check`。以上均无写入或授予权限的能力。离线协议验收不等于真实宿主、GUI 或真实业务验收。
