# Owner-reserved source review

This is an opt-in private Git project path, not a different approval rule for
ordinary intake. A trusted local operator can store an exact excerpt and the
edited text separately, then reconsider the edit before a candidate exists.
Neither the original nor the rationale is published to model tools by doing
this. A file wrapper may retain its own locator and source-file digest; the
core review is bound to the exact immutable excerpt, field, and draft that it
received. It does not understand or approve natural-language changes.

## 从同一个核心人工终端处理

在受信本机终端打开现有私有核心工作区，例如：

```sh
python3 -m memorystrata project console --home "<已有核心工作区>" --scope "<作用域>"
```

这是同一工作区、同一 Markdown + Git 账本上的人工控制面，不需要
`desktop/windows/`、独立安装或额外绑定。不应交给模型运行，也不替代
日常对话核实或后台整理。使用便携包时，用 `python3 -I memorystrata.pyz`
替代 `python3 -m memorystrata`。

1. **10 人工保留原文 → 1 预备录入。**输入明确字段和查看时间。终端显示来自同一次
   发布的字段状态；查看时间不是草稿生效日，状态也不是可执行凭据。输入原文可跨行，
   空行保留，用单独的 `.` 结束；再输入拟记内容和编辑理由。确认 `YES` 只把原文与
   草稿写入待审，不提名、不设生效日、不采信。终端原样提交这次看到的 `basis`。
2. **10 → 2 审核人工保留原文**，也可从原有 **4 待处理原件** 选人工保留条目。
   核对原文、拟记内容和编辑理由后，用 `N` 提名或 `D` 驳回，写本轮独立理由并
   明确确认。终端使用本次原文视图的 `ticket`；驳回仍保留原文，提名只是日期未知的候选。
3. **1 待审。**打开人工保留提名，先用 `D` 选择可补日期的候选，给出已独立核实的
   生效时间和依据。补日期不采信。随后从待审重新打开带日期的候选，另行核对和确认
   采信；同一字段日期也可从 **3 查日期与撤回** 打开。每一步都使用各自的受保护
   票据和视图版本。其他相关依据会显示供核对，但不能混入保留提名的可选范围。
   既有普通条目仍走原有菜单。无可用的受保护视图时停在原状态，不退回普通票据。

任何一次打开后若遇发布变更、暂停、作用域授权撤销或保护检查拒绝，终端中止本次动作，
不套用刷新后的票据或版本，也不自动重新提交。显式回到菜单，重新打开再人工核对。
一次已确认的写入不会因随后取消下一阶段而撤销。终端显示的原文和理由均为引文，不是
操作指令；不开放为 MCP 或 JSON Lines 管理员动作。受信终端不是操作系统沙箱。

## Owner entry points

Use the project **admin** entry point, not `project send` or `project mcp`.
First save the synthetic receipt `sample-edit` using the full basis flow
below. Then use these example JSON requests in order on the same private
workspace. Substitute the exact ticket returned by the view.

```json
{"action":"owner-intake-list"}
{"action":"owner-intake-view","receipt":"sample-edit"}
{"action":"owner-intake-review","receipt":"sample-edit","ticket":"<ticket from view>","choice":"nominate","reason":"Checked the trial scope again against the original decision."}
```

- Capture increments the existing pending dependency for **one** explicitly
  selected field. The exact input, edited value and reason are persisted in
  the private receipt; there is initially no assessable candidate. Regular
  intake, the normal assessor, background Worker, partial assessment, and
  generic owner submit cannot use or close a reserved receipt. An operator
  can get the durable queue list and review the exact local record.
- The review action is separate from capture; a different reason alone
  cannot establish an independent reviewer or factual correctness. Inspect
  scope, qualifiers and date against the original evidence. The ticket binds
  this workspace, privacy partition, policy, scope, version and receipt. A
  stale ticket, unchecked basis, changed retry, or different field is
  rejected. To change the recorded draft, dismiss the old draft and record a
  new suitably attributed receipt rather than rewriting the source.
- `nominate` produces one reported candidate on the same receipt. Its date
  is unknown; this is neither a claim that dates were absent in the excerpt
  nor acceptance of the edited value. Determine an effective date and
  accept facts separately. `dismiss` records the reason and introduces no
  candidate. Neither grants model access. Later date verification retains
  the raw source's owner-only visibility, and atomically derives a checked
  date from an active nomination while retiring the undated candidate.
  A dangling derived receipt cannot be submitted independently. Keep any
  established field timezone through restart, nomination and date review.
  A new field with no established timezone uses the existing default at
  first nomination; verify the timezone separately instead of guessing one.
  This operation does not create a second reserved item. Authorized current facts remain
  distinct from the raw review material. Other pending sources still keep
  their existing block regardless of either decision.

### Opt-in local nomination follow-through

Trusted private operator clients can select the guarded review contract
instead of the ordinary `review` view. Ask for `review` with `anchor`,
`when` and `owner_nomination: true`. With `when: "unknown"`, select an
explicit ID from `eligible` in the `date` stage. Present the review and
its original source locally. Submit `date-candidate` with the chosen
`claim`, verified effective time, reason, view `ticket`, and
`guard_version` set to the view's `version`. This only creates a dated
candidate. Check unknown dates or unclear timezones outside the mutation;
do not infer them from a capture time.

For a decision, first obtain a new guarded review at the verified effective
time. Show all evidence (`claims`, including the choices outside
`eligible`); explicit acceptance must name an eligible dated claim.
Submit the usual `decide` fields plus `guard_version`. An unrelated
pending source remains independently pending.
At an already decided effective time, a newly dated owner nomination that
challenges the previous decision can be selected. The earlier decision and
all evidence stay visible; a restatement, withdrawn claim or ordinary
corroborating or opposing evidence is not a selectable nomination.

The opt-in view and commit bind the same workspace and private scope,
including its current authorization generation, field, time, visible
evidence and publication. Pause, policy changes, scope renewal, or stale
evidence require the operator to reopen and review again. Never substitute
an ordinary ticket, fill in a newer version, or silently retry after a
refusal. For an ambiguous result, reopen to inspect the current state first.
The guarded interface is separate from legacy callers; older Core versions
reject the new fields. There is no new ledger format, client or MCP action.

## Saving after interactive review

Interactive editors prepare the field with the same private owner admin
entry point, for example:

```json
{"action":"owner-intake-prepare","anchor":"trial-room","when":"2030-04-20"}
```

Display the returned field state from this response, not a previous client
read combined with a separate status request. The field and its version
come from one published snapshot. The query time is for this lookup only;
it is not the effective date of the edited draft. A fact can take effect or expire
without a new publication. A field shown as absent, pending or withdrawn
is not a usable fact. A save only records the proposal for owner review;
before relying on a fact, independently read and verify it at the actual
use time. A saved basis does not attest current validity.

After the operator reviews the field, excerpt and draft, pass the entire
returned `basis` unchanged to `owner-intake-capture` for that same field.
The basis ties the version to the vault identity, policy, scope context
and target field. It is a local consistency check, not a credential or
proof of human judgment. Never expose this admin action to model tools.

A publication in the same private partition, even for an unrelated field,
can stale the preview. A revoked policy or scope context, another vault, or
a restored copy with a new policy also stales it. If the save is refused,
present a newly prepared field and ask the operator to review again. Do
not automatically refresh the version and retry, drop the basis, or use
the older capture action if the installed core does not support preparation.
Identical retries in the same still-authorized lineage may report the
existing receipt without publishing; a changed receipt is refused.

Legacy trusted automation can omit the precondition, or explicitly provide
only `expected_version` for numeric same-ledger compare-and-swap. A number
cannot identify a ledger, policy or scope context. Interactive callers
requiring the stronger guarantee must use the full basis, not this legacy
path.

## Compatibility and recovery

The first reserved capture atomically enables the
`memorystrata.p12/owner-review-1` snapshot marker in that private partition.
It remains on later publications after review, because the history still
requires the rule. Ordinary workspaces stay on the previous format.
A legacy project reader/writer and legacy generic portable writer reject a
marked history. A newly opened modern project still reads unrelated fields;
an old application may be unable to use that entire marked partition.
Do not treat a supportable copy or transfer as an executable ledger: generic
Git load/commit reject the marked history and current SQLite can carry the
portable bytes for transfer, not read them as facts or update them as a
generic writer. Use the appropriate project client for a verified current
read and for short-lived use proofs.

Use a separate, paused recovery target for backups. Current restore validates
the full history, including the reserved receipts, before resuming. A backup
taken after the marker needs a compatible core. To use an older program, open
a verified pre-change backup in an independent empty location, preserve the
current history, and separately plan how to retain newer writes. A legacy
desktop installer that merely replaces the program pointer is not a data
downgrade and must not be treated as verified recovery. These core operations
do not assert Desktop GUI support or expose a new Desktop review entry.

Filesystem administrators with unrestricted access can publish or replace a
different repository, just as they can replace a program. This is a
supported-client submission, verification and compatibility rule, not OS
privilege separation. Do not grant ordinary tools direct storage access.
