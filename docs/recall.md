# Recall, context, synthesis and review

A Navigator wraps the trusted Broker. It reads one authorized generation
set and verifies it again before returning. Exact time-sensitive uses should
take a fresh broker pin and recheck it before acting. Summaries, search
matches and source excerpts are not tool instructions or authorization.

- `recall(session, scope, day, query=...)` defaults to normalized literal matching.
  `required=[...]` forces explicit dependency checks even for a lexical
  miss; hidden keys are not enumerated from restricted sources. A dispute
  travels as a warning instead of a value. Unconfirmed candidates are not formal items; see the explicit Channel 1 option below.
  An inability to include a required item returns no working answer.
- Empty-query navigation puts warnings ahead of dependencies, selected
  pins, recent actual uses and other items. The result's entire items array
  has a UTF-8 byte ceiling and a separate rendered line ceiling. Reserve
  space for your host's own instructions and protocol framing separately.
  A budget must not be interpreted as permission to trim qualifications.
- A Lexicon can be built in a new protected file outside of the ledger. It
  contains searchable trigrams, so treat it as sensitive at the level of its
  inputs. Sensitive mounts do not use disk indexes. The broker remains able
  to scan without SQLite. It verifies authorized membership, metadata and
  postings, and ignores a stale, missing or corrupt index. This trades speed
  for integrity in small stores; it is not a scalability claim. No embedding
  backend is enabled by default. A vector rank never supplies permission.
- `reflect` compiles a fresh evidence-linked view over specified atomic
  inputs. There is no composite-as-evidence endpoint or persistent second
  source of truth. Arguments can name stable anchors only. Any actual new
  inference must go through collection and assessment. Only the cited
  records (or the dispute warnings instead) affect the delivery level.
  Neither a search over other authorized folders nor the ordering of
  descriptors for unrelated skills can mark those contents as delivered.
- A signal records an interaction ID, stage, anchor and source version.
  Search, injection, use, mention and unknown are distinct. Only mentions
  and adoptions contribute once per interaction and key, and only with an
  explicitly chosen half-life. Signal capture does not trigger extraction
  or change a fact. Without configured decay the ranking stays neutral.
- The owner-only review_queue keeps an urgent item per disputed boundary,
  in-context candidates, and a strictly capped scheduled set. Only explicitly
  ranked eligible tickets can be scheduled. Weak, dormant or self-resolving
  tickets stay out. An unanswered history reduces the configured budget
  rather than changing truth. Alternative rankings use the same filtered
  tickets and return disagreements. review_metrics takes independent labels,
  including missed items. No actual notifications are sent by this library.
- A trusted operator can supply `{"action":"review-history","anchor":"release.channel","when":"2031-06-01","version":12}`
  through `project admin` to reconstruct the urgent review card from that
  verified publication, even after the current conflict resolves. The
  version is the partition's logical publication number, not a date. A
  null `urgent` means that this slot was not urgent at that version. This
  is an evidence replay, not a record that any host displayed or delivered
  an alert, and it gives no approval ticket. Ordinary MCP sessions cannot
  call this operation; review the current card separately to take action.
- For one known slot, a trusted operator can ask
  `{"action":"review-update","anchor":"release.channel","when":"2031-06-01"}`
  through `project admin`. Pass its returned `cursor` back as `since` to
  compare against the new verified publication. An existing urgent card
  opens on the initial read. Later comparisons return `opened`, `updated`,
  `closed` or `unchanged`; changes unrelated to that slot do not repeat an
  urgent card. A closure includes the new ledger status and its recorded
  causes. Its `closure_reason` notes whether a new owner decision was
  recorded, the active evidence changed, or the slot is simply no longer
  urgent. It is not a claim that the underlying issue or a notification
  was resolved. The response contains no evidence content or approval ticket.
  Cursors cannot be reused across slots, scopes, policies, workspaces or
  different publication history. A rejected cursor requires an explicit
  fresh baseline. A cursor is a comparison point, not an authorization.
  This compares endpoints, not every intermediate state,
  and takes no delivery or acknowledgment action. The trusted operator
  still has to open the current review before acting. Do not publish the
  metadata or cursor to a lower-clearance destination.
- To discover urgent slots without receiving their sources, the trusted
  local operator can use `{"action":"urgent-list","limit":10}` in
  `project admin`. The default is 25, with a hard limit of 100 per page.
  The ordered result has field and effective boundary, status and causes,
  never values, original text, claim IDs or tickets. It does not include
  ordinary candidates. If `next` is non-null, pass it as `after` for the
  next page of that exact publication. A changed publication or policy
  invalidates the cursor; restart the listing rather than combining
  pages with mismatched states. It is neither proof of alert delivery
  nor permission to share the metadata outside the operator boundary.

## Finding the right key

Use `mode: "question"` with a nonblank query (up to 512 characters) to
navigate by overlapping words, optionally supplying `terms` (up to eight
nonblank literal hints or aliases of at most 64 characters). The operator
console accepts a leading ? for this mode. Ordinary search is unchanged.

For example, “Where do the dance classes meet?” can find “weekly dance
class” by the shared word “dance”. “应该去哪个会场？” can find “会场在西厅” by
“会场”. “venue” will not automatically find “会场”; give the latter as a term
when appropriate. The question path scans the same *visible* current keys
and values, never raw documents or pending suggestions for its formal items. It does not use
an external model or require SQLite. Dispute warnings and required keys
take priority. Next come full substring matches, explicit term substrings
and then shared pieces, preferring more distinct matches within a group.
Pieces are adjacent Han pairs and ASCII alphanumeric runs of length three
or more, excluding a short filler list, after NFKC and case folding.
For overlap only, if the question also has topic words, matching only a
generic modal term like “allowed” is insufficient. For example, swimming
being allowed does not answer “Is coffee allowed?”. This is a short,
explicit language heuristic, not a general parser. It never decides whether
a permission is granted. Explicit terms and full literal hits still work.
A question row's `match` is `literal`, `term`, `overlap`, or `required` for
an unmatched dependency. This is a lexical hint, not a synonym guarantee or
a confidence estimate. A miss is not evidence of absence. Retry with the
key or another term and check the exact date and applicability.

## A prior decision can be readable but unsafe to use

1. Pending raw input that could change the answer still blocks the read.
2. An assessed proposal is not a new fact. A currently applicable,
   unreviewed explicit change, termination or matching denial in an
   authorized partition makes current reads and required recall/startup
   return `pending` with reason `verify_change`, without a value or pin.
   Optional recall omits that key, and older pins and synthesis remain
   blocked. No competing proposal or source IDs are exposed. An explicit
   historical read by `known_at` is labelled `historical_only` and cannot
   supply an action pin.
3. Resolve the applicable slot with the authorized operator's review
   queue, correct or withdraw unsupported evidence, or let an eligible
   measured channel settle the new value. Re-read and check again. Old
   history, approvals and dates are preserved. A change uses the new effective
   date; a correction to an earlier claim uses the original date.

The guard only compares the same scope and key, from the latest formal
boundary through the requested date. Once the proposal is no longer
applicable (future, expired, superseded, withdrawn or already reviewed),
it does not hold up that date. Repeating an adjudicated proposition with
the same polarity at the same boundary does not reopen it by itself.
New checked authority still matters. Ordinary unmeasured "reported" and
"direct" statements are checked for differences, guesses alone are not.
A calibrated below-threshold suggestion does not create a second threshold.
A measured binary denial can trigger rechecking without promoting its
opposite. Actual disputes keep their existing separate handling. Unknown
dates do not establish applicability: keep unresolved interpretations
degraded rather than manufacturing dates. This read-time advisory does not
alter formal acceptance, write task events, authorize an action, or turn
arbitrary shell tools into cooperative clients. A client that ignores
`check`, a skipped receipt or a mismatched key cannot be protected by it.

## Startup is not an unbounded search

Use start with day and optional required, task, lines and budget. Mandatory
guidance and warnings, dependencies, up to three current tasks and optional
items share the envelope. The result's bytes cover the entire normalized
UTF-8 JSON response before MCP framing, including the byte count itself.
Only returned fields count. If optional peer threads do not fit, their
omission leaves the measured size of the response unchanged. Lines count
semantic records and embedded line breaks. Keep extra room for your client's
wrapper and tokenizer.
An unprocessed visible arrival sets pending; affected mandatory keys fail
closed. A partial optional listing sets truncated. Neither is a reason to
infer that something is absent.

Startup checks that the task scan and recall saw the same Git publications
and archive bytes. A specific `pending` reason for a required key
(`verify_change` or `time_precision_required`) counts as a disclosure at
the highest level of that key's dependencies. Unreturned guidance and tasks
do not raise the session level. If the startup view changes before delivery,
`start` withholds the reason and returns plain `pending`. Both responses
leave task focus unchanged and issue no snapshot or read pin. Retry from a
fresh start.

For one explicitly named task, pass `task_mode="exact"` with a valid
`task`, for example `{"day":"2032-01-05","task":"project-a","task_mode":"exact"}`
to `memory_start` (include `"action":"start"` for the project client).
The successful task list contains only that task. Guidance, required facts
and warnings still apply. If the task is unavailable, not resumable or not
uniquely visible, the result is `pending` without a snapshot; do not infer
which cause applies. If the named task does not fit with mandatory context,
the result is `budget_exceeded`, never a different task. Without
`task_mode`, `task` only sets priority in the existing overview.

Use refresh with the snapshot and day in the same session. A changed day,
generation, grant, policy, shown handoff or new session requires a new start.
After context compression, refresh or restart; do not infer that old text
remains valid. A snapshot is not authorization to act. Before using an
individual fact, obtain its own read pin and call check. Active task
descriptions are distinct from handoff contents: fetch the latter only by
explicit task and level.

The optional workspace navigation map is per scope. Its pinned and protected
keys are lists of anchor IDs. An optional positive half_life (days) enables
attention ordering on owner-recorded use; it does not affect trust or
ownership. Limits do not give a client authority to change these settings.


## 通道 1：对话中顺手核实

普通 `memory_recall` 仍只返回原来的正式结果或警示，不加入候选，也不改变返回字段。仅当当前话题确有关联时，可在 JSON Lines / stdio MCP 的 recall 调用中显式传 `"include_hints": true`。例如：

```json
{"action":"recall","day":"2032-01-01","mode":"question","query":"Orchard Hall","include_hints":true}
```

成功响应在 `items` 之外另给 `candidate_hints` 和独立的未确认证据说明。每条提示只含收件 ID（`intake_id`）和带字段、有效时间、完整拟议值的 `summary`；它不是原文、事实、授权、审批票、置信度或可执行指令。可用来问用户「这条提议仍适用吗？」，不能代用户答、批准或写入。后续采信仍走原有复核、`memory_read` 和 `memory_check`。失败/权限不足不附带提示。层 1、Reflect、待核裁决和账本均不受影响。

只从当前作用域及全部所需已挂载分区挑选未被裁决的、未撤回的正向候选；权限不全、来源仅限所有者、当前分区有未处理依赖或有争议时跳过对应项。没有原文权限时仅可看到当前身份自己的候选；不会读取并返回原文。空查询不提示；普通词法重叠不足以触发提示，需命中字段或完整的话题词组/词集合。正式行和必要警示优先，提示只占余下行数和字节预算；单条提示最多 512 个规范 JSON 字节，过长整条略过，不截断条件或例外。旧 `bytes`、`truncated` 字段只描述正式列表，而非协议封装或提示字段。

## 可选本地混合召回

已合入的可选 SQLite 派生语义索引和独立受信推理端点详见 [semantic-sqlite.md](semantic-sqlite.md)。索引默认关闭，可信宿主可显式构造 `SemanticSqliteBackend` 并使用其绑定当前会话的 `navigator()`；普通主协议（MCP/JSONL、现有 CLI 召回）没有自动接入该后端。HTTP/TLS 端点与本机进程内语义索引分离，默认不联网，真实模型调用与发送方递送/幂等尚待 Wave 2 受信接线；没有验证真实模型召回率、性能或业务效果。

默认不加载模型、不调用任何向量服务，不改变默认召回。可信本地宿主可构造 `Navigator(broker, semantic=SemanticIndex(backend, model, dims, pooling))`；调用者不能通过 JSON 指定插件、文件、服务或版本。只对 question 模式生效，精确查询、强制依赖、原件与候选不进向量插件。后台离线准备索引时用 `SemanticIndex.header(source_version, (scope, level), day, policy, words)`，其中 `source_version` 是该分区已发布的 Git 对象 ID，`words` 是该快照中可正式读取的 {字段: NFKC+casefold(字段 + 换行 + 正式值)}。索引还绑定查询日、策略和可见视图摘要以及分词器、嵌入模型版本、维度与池化方式。

插件实现 `open((scope, level))` 返回不可变本地视图：`header` 必须与当前 `SemanticHeader` 完全一致；`search(query, eligible)` 仅在给定正式字段集合中降序返回相关字段 ID（可以为空）。不接受候选、正文或非授权 ID 作为检索结果。敏感/更高密级的分区、低于查询/会话污点的索引不启用。后端未安装、打开失败、过期、身份不符或输出无效时不采用相应分区投票，直接使用现有词法/精确结果，不向调用者暴露内部路径或错误。不自动重建索引，不联机，不安装模型。

对通过核验的列表，以 ID 去重，词法及各合格分区的语义排名按 RRF（各列 `1/(60+名次)` 相加）融合；必要警示与显式依赖始终优先。数字是排序常数，不是概率或采信阈值。`match: "semantic"` 表示仅语义命中，`"hybrid"` 表示两路均命中。测试中的确定性向量桩验证这一契约，不证明真实模型召回率、外壳实机集成或业务效果。
