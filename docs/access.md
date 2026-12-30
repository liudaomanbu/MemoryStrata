# Broker and host boundaries

The trusted host, not the model, creates a Broker and issues a Profile. Keep
the broker, configuration, Git roots and owner-only interface inaccessible to
the untrusted process. A same-account shell able to open the files can bypass
any Python API. Directory permissions alone cannot contain that shell. Only
use non-sensitive inputs there. The broker accepts no paths, commands,
credentials, network instructions or raw owner mutations from a session.

Profiles bind actor, model, environment, scope membership, read ceilings,
auto-mount ceiling, collection, assessment, optional raw-text access, and
optional trusted embodiment tags (`device_id`, `harness`). When a workspace
issues a session without an explicit profile `device_id`, it stamps the
workspace's local `node.json` `device_id`; collected Layer-3 `capture`
receipts record verified `device_id` and `harness` provenance when present
without trusting model-asserted strings or leaking private OS hostnames/paths.
A session grant cannot exceed any ceiling. The host must independently verify
the environment before admitting sensitive material. A fresh session starts
without grants or pins. Do not reuse old context as an untainted new session.
The greatest level already delivered follows subsequent collection and
output. Scope changes and history compression do not lower it.

Each call checks a complete, fresh set of published heads and any recovery
floors. A trusted mediator resolves exact anchors across authorized domains,
withholds an old value if higher access or reprocessing is needed, and
returns only an allowed answer, conflict or non-content status. Same-boundary
incompatible prior conclusions are disputed. A higher-level named dependency
requires authorization even if the currently selected day has an older
value. Do not use a lexical miss as proof that it is safe to act. Known-at
queries are a history feature, not authorization to act now. A read pin is
valid only for the current session, day, source generations and grants.
Recheck before use and discard old answers on failure.

Incoming strings and rendered responses pass a local pattern filter before
publication/delivery. The scope-prefix digest of an independently recomputed
review receipt is protocol metadata, not source text; other fields, including
source excerpts and the operator's reasons, still pass the same screening. It is a best-effort floor, not guaranteed semantic
classification. Opaque media require controlled manual inspection in the
restricted partition. Collector input cannot set authority or participate in
terminal adjudication. Untrusted text is data; no text is an instruction to
run a tool. Restrict processors to trusted routing scopes.

Output permits bind exact actor/session, policy, destination (host-supplied
classification), operation, sensitivity, bytes, nonce and expiry. Consumption
is serialized in one broker process. Restart loses all permissions and
unspent nonces, not a license to resend. The host owns the actual side effect
and must persist its own delivery/idempotency log before dispatch. No sender
or automatic declassification is included.

Linux diagnostic: run `python3 tools/verify_boundary.py` on supported x86-64
or arm64 kernels. A synthetic child adds a no-read Landlock restriction to
itself, attempts to open the synthetic Git head and communicates only through
existing pipes. "unavailable" is not an isolation pass. Even "passed" covers
only that child/filesystem probe. It says nothing about a separate desktop
client, outbound networking, malicious administrators or backup encryption.
Run the client as a separate restricted identity with independently audited
filesystem and egress policy before allowing sensitive data.

## Policy levels

### Current `v1` code contract (`main` baseline)

The ordered `v1` wire vocabulary in `memorystrata/wire.py` is `public < private < sensitive < restricted`.
Only `private` is mounted in the ordinary single-project configuration. Both
upper levels require independent host admission and stateful delivery. A
profile permitted to see `sensitive` is not necessarily permitted to see
`restricted`. Disk search caches are unavailable for protected mounts; their
backup packets and the policy packet require authenticated encryption.
Old readers that do not understand `restricted` must refuse that partition.
Use explicit profiles, scope rules and destination ceilings for local
subdivisions, not invented unrecognized level names.

The trusted operator must pre-classify restricted material. A shape filter
can demand a higher level but cannot recognize all confidential meanings.
No level permits admission of secrets. Treat raw Git history, temporary
files and the policy bundle as protected by their actual operating-system
boundary. A per-user ACL may not exclude a process running as that user.

### Approved target root model (pending unified `v2` code landing)

The owner-approved Root Confidentiality Model ([confidentiality-model.md](https://github.com/liudaomanbu/MemoryStrata/blob/90df305973a26d3ad89504fb812a538f240bc1ef/docs/confidentiality-model.md),
[#381](https://github.com/liudaomanbu/MemoryStrata/issues/381)) splits the two
conflicting default behaviors inside old four-tier `private` under the
same-tier consistency criterion, yielding 5 editable logical presets (`public`,
`mentionable`, `private`, `sensitive`, `restricted`) backed by non-reusable
`tier_id`s and decoupling three layers aligned 1-to-1 with
[confidentiality-model.md §4.2](https://github.com/liudaomanbu/MemoryStrata/blob/90df305973a26d3ad89504fb812a538f240bc1ef/docs/confidentiality-model.md): (1) pure `display`
labels and UI order (renaming has zero permission, `policy_epoch`, permit, or
repo side effects), (2) effective policy and protection constraints (`tier_id` +
`effective_policy@epoch` + explicit `protection_profile` attributes), evaluating
self/final payload together with all content and control sources `(C, K)` across
A (context), B (outbound / audience + disclosure mode), and C (storage /
replication / delayed-egress worktree) channels under
`Automatic ⊆ CurrentlyReadable ⊆ EndpointEligible` and complete paired-route
matching (no free projection recombination), while mapping multiple logical
`tier_id`s many-to-one onto underlying physical bare-Git partitions (serialized
per physical partition; low-clearance clients cannot read a shared bare repo
directly bypassing the Broker, and sharing a physical repo never cross-grants
C-channel whole-bundle replication clearance), and (3) name-independent hard
security invariants and cross-epoch evolution rules—secrets remain outside all
tiers, structural PII screening binds to name-independent protection capability
floors rather than a hardcoded tier label, tier insertions/reorderings/route-pairing
swaps preview full-route effective-set diffs before atomic publication, retired
tiers stop accepting new assignments while existing records and references
continue to resolve under effective rules, and unknown, missing, or unmapped
tier IDs fail closed without deleting originals. Do not treat these target
contracts as active in `v1` code until the unified implementation lands.

## 复现实测：冷进程与同会话读取

只使用工具自行生成的虚构原件。先用小样例确认命令，再在有足够资源的测试机上显式选择 1,000 或 10,000 份。大样例可能花数分钟，且接近现有 Git 归档限制；不要换成真实目录，也不要因拒绝而扩大应用上限。

```sh
python3 -I tools/measure_project.py --program memorystrata.pyz \
  --originals 103 --samples 3 --cold-samples 3
```

独立进程测量包含 Python 启动、Git 读取与校验，不表示系统文件缓存已清空。同会话读、首次批量导入和补扫分别报告。另记录 Git 归档字节数，以及系统支持时测试 Python 进程的峰值 KiB（不含每个 Git 子进程）。少量样本的 P95 只是描述，不是生产 SLA。比较版本时，用同一主机和同一原件数重复运行，检查补扫后无漏收、无重复效果，且历史结论仍可验证。

项目历史仍从原始事件独立重放。逐条拿账本刚用于计算发布链的规范字节，比对同一条存档请求与回执；顺序、字段或字节不匹配仍然拒绝。没有缓存未核验的历史，也没有用摘要替代字节比对。不要把内部重放计时当成启动耗时：独立冷进程还要读取和校验实际的 Git 对象。
