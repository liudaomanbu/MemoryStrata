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
   Public/private bundles are **not encrypted**. Protect backups like their
   sources. Sensitive bundles and their policy metadata use the optional
   cryptography AES-GCM implementation, a separate random 256-bit key and a
   fresh 96-bit nonce per file. No plaintext fallback. Manifest inventory,
   dates and size remain visible to a storage administrator. Encrypt the
   backup volume independently for metadata privacy.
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
