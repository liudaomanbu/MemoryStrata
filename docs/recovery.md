# Local recovery contract

Use the owner interface. Create a separate protected recovery kit, not
inside the workspace, repository or backup. Keep the kit backed up under
independent control. It contains key material AND the latest authorized
generation/catalog. Losing either may make restoration impossible. Treat
the kit as sensitive. The software cannot prevent an administrator from
rolling back both the kit and the files, nor revoke uncontrolled copies.

1. A Kit is bound to a workspace identity. Under an owner lock backup checks
   all partition tips, reads independent canonical source/control streams,
   and records signed generation, counts and integrity checks. Each partition's
   recovery stream and portable hash come from one pinned, fully verified Git
   tree. The backup rechecks the publication before advancing the catalog;
   it never trusts a reader's search cache. It retains
   policy history, not session credentials, ephemeral work, queues external
   to the source ledger, or disposable indexes. A stale divergent branch
   cannot become the next backup generation. Use a fresh path every time.
2. Manifests are authenticated with a separate random key (HMAC-SHA256).
   Public/private bundles are **not encrypted** in the current `v1` code. Protect backups like their
   sources. Sensitive bundles and their policy metadata use the optional
   cryptography AES-GCM implementation, a separate random 256-bit key and a
   fresh 96-bit nonce per file. No plaintext fallback. Manifest inventory,
   dates and size remain visible to a storage administrator. Encrypt the
   backup volume independently for metadata privacy. Under the approved target
   Root Confidentiality Model ([confidentiality-model.md](https://github.com/liudaomanbu/MemoryStrata/blob/90df305973a26d3ad89504fb812a538f240bc1ef/docs/confidentiality-model.md)),
   logical disclosure tiers (`tier_id`) map many-to-one onto physical protection
   partitions (`protection_profile`), serialized publication and consistent
   backup snapshots run per physical partition while preserving per-record
   `tier_id` and `policy_epoch` metadata, and sharing a physical repo never
   grants cross-tier C-channel whole-bundle replication or off-device upload
   clearance—C-channel replication checks every included record/history/attachment/policy
   route as well as owner-held-key ciphertext, outer filenames/manifest metadata,
   and actual key holders independently (pending unified `v2` code landing).
3. Restore accepts only the latest authorized generation, checks it against
   the separate kit before reading any input, and requires independent
   sensitive-host admission. It verifies all required members, rebuilds each
   Git partition in a new path from inputs, and compares the exact portable
   digest including receipts. Missing members never silently create an empty
   partition. On failure a partially initialized target cannot be enabled.
   For a handoff, stop other writers first, take a final backup while the old
   workspace is active, then pause it before restoring. A successful restore
   leaves a verified **paused** copy. Check its access policy before resuming.
   Do not activate two writers.
4. Roll back code only to a reader that verifies the current snapshot. For
   a business error append a correction or re-publish a verified policy as
   a new revision. Never revert the only live store to an earlier backup.
   If the new writer has accepted anything, preserve and verify that delta
   before moving back. There is no automatic active-active synchronization.

## Explicit quarantine, not a physical erasure claim

If a secret entered a store, isolate it, stop dissemination and separately
revoke or rotate the real credential. Freeze the workspace. The kit can
preview excluding **whole named scopes** in a fresh clean-room copy. The
approval digest binds the source heads, policy, kit generation, destination
and scope list. With explicit approval only, isolation omits those scopes,
their scoped rules and skills, and all working checkpoints and telemetry.
The old workspace is quarantined and the bound kit retired. The new source
is paused, needs a new recovery kit, and may have renumbered receipts. This
conservative option is not a selective one-line correction and does not
remove independent mentions from other scopes. Check these separately.
No original repository, backup, external file or remote copy is erased.
Account for unverified copies, ACLs, logs, clones and old media manually.
Do not report global deletion from a successful local rebuild.

Restore reconstructs the authenticated stream in a new, incomplete, empty
target without creating retroactive approvals. Contemporary review receipts
bind to scope-local inputs other than attention telemetry. If a filtered
recovery preserves a decision-1 review that used a global position, the new
format checks the same original details and carries its old digest and
original position. That old number is never the version of the clean copy.
An ordinary, unfiltered restore must reproduce the entire original portable
export exactly. No recovery routine accepts an active target.

## 普通单 private 备份的离线预检

在受信任的本机运行，不需要可访问的源工作区，也不需要指定恢复目标：

```
python memorystrata.pyz project verify-backup --kit KIT --archive BACKUP
```

命令在凭证锁内读取当前目录代次所认可的清单、配置和分区事件包，核对完整性和事件计数；成功仅返回 `preflight_ok` 和分区事件数。凭证不匹配、已作废、非最新代、缺件、损坏或不属于普通单 private 分区时，返回非零。预检不推进凭证代次、不解包落盘、不裁决待审资料，也不创建工作区；普通备份仍是明文。预检针对本次读取，不是持续有效的恢复许可，不验证在目标机器上的实际重建结果。

需要恢复时冻结原库写入，独立运行原有 `project restore --home NEW --kit KIT --archive BACKUP`。它重新核验备份，在全新位置重建并核对逻辑内容；仅真正完成恢复才返回 `verified_paused`。核对策略后再决定是否启用单一副本。旧的审阅票据和保存前视图不能在恢复后继续使用，请重新阅读待审原件。

## 旧快照中的清除清单与缺失原件

**不要把“备份完整”读成“备份已净化”。** 现用 `project verify-backup` / `project restore` 核对的是恢复凭据、备份代次和成员完整性，不会替你调用 [`apply_before_restore`](redaction.md)。已知可能含有待清除内容的旧备份应保持隔离，不直接恢复或开给模型。成功返回 `verified_paused` 也不是介质擦除证明。

[#243](https://github.com/liudaomanbu/MemoryStrata/issues/243) 的合成契约用三种不同情况检查这条边界：

| 情况 | 操作与判定 |
| --- | --- |
| 旧文本快照含已批准的虚构字面值 | 在内存中用独立控制端提供的**当前检查点**、审计清单及精确规则调用恢复前置原语。正确配对后，历史正文和投影只留下角色占位，证据引用和其余文字不变；缺清单、清单有改动、旧清单/旧检查点与当前材料不匹配、规则缺失、控制材料或作用域不符，均拒绝。测试只把净化后的原文送入**另一个全新**临时工作区，再做正常备份和停用状态恢复；旧输入未被擦除。此处是测试显式编排，不是现用恢复命令已接线。 |
| 可验证的附件与版本 | 已检查的无害附件单独放在合成高密级分区，不交给文本替换。新分区重建保留附件字节、摘要、媒体类型与版本；截断副本不能新增版本。有可选加密库才测试高密级备份：未独立准入时拒绝，获准后才恢复到暂停的空目标。对普通净化文本分区比对完整权威导出和历史前缀，重投保持原回执，接续下一事件才增长一版。 |
| 原件不可用 | **缺少必需备份成员：** 不创建可用目标，不以空分区冒充完整恢复。**备份完整，但账本已注明所需依据未到：** 旧的已确认版本作为历史保留；新会话查询当前值仍是 `pending`，既无值也无可执行凭证。必须等真正的原件补齐并重新核验，不能拿旧摘要顶替。 |

### 筛查边界与证据等级

本轮沿用 [#225](https://github.com/liudaomanbu/MemoryStrata/pull/225) 已确认的输入分类：独立的身份证号有日期及校验码检查，不能把普通哈希或系统 ID 的数字片段一律视为身份信息；原有敏感关键词和凭据拒收检查继续生效。覆盖依据是仓库**原有防御性回归**，没有为清除、恢复或备份引入放行例外。分类结果不是对任意数据“可公开”的证明，其他个人信息模式、非文本资料、各宿主隔离和真实资料准入仍需独立评估。

可在可信检出中运行 `python3 -m unittest discover -s tests -p test_recovery_redaction_contract.py -v`。测试只使用新临时目录与合成输入，不读取现有备份；高密级加密恢复缺依赖时明确跳过，不计通过。源码回归、便携包、托管 CI 与真实业务是不同证据。真实旧备份接线、控制端防回滚、远端副本和物理介质处置均未在这些测试中证明。
