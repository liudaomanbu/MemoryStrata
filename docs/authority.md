# One authority per partition

Use a fresh, trusted, private local directory outside all source checkouts and
synchronised drives. This is the **owner/operator API**, not a model tool.
Do not point it at an arbitrary Git repository. Whoever can edit the store,
Git configuration or process is trusted; integrity checks are not signatures.
Keep control of the whole directory including temporary objects and backups.

- Normal commands use a bare Git store (default `~/.memorystrata.git`, or
  `--repo PATH`). No SQLite import, implicit database or duplicate writer.
  Explicit `--db FILE` selects the previous self-contained SQLite authority
  for compatibility and differential tests, **never** a derived index.
  The two options are mutually exclusive. The old `demo` and `isolation-demo`
  still create synthetic legacy stores. They do not configure your default.
- `refs/heads/published` identifies one complete logical snapshot. Inspect
  with `git --git-dir=PATH show published:manifest/header.json`. Record bodies
  and metadata are in Markdown revisions under `scopes`; sources, blobs,
  reviews and manifests retain their original portable identities. Git object
  hashes are local tokens only. A draft or unattached commit is not published.
  Do not push these stores to the source repository.
- The operator supplies an assessed v1 request to `apply --from FILE`. Retry
  an unanswered publication with the **same bytes and ID**, even if another
  publication intervened. The same logical payload returns its original
  receipt. A reused ID with different content fails. For a stale new operation
  review the new base first; an automatic rebase could erase a decision.
- A writer validates the complete candidate, stages objects privately inside
  the partition, verifies the staged tree against the portable payload and
  swaps the ref only if the old commit is still current. If killed before the
  swap, the previous snapshot remains live. Failed attempts can leave temporary
  files or unreferenced objects inside the partition. They are still sensitive.
  No erasure guarantee. A read pins one commit before retrieving its contents.
  A normal project append can start its private index from the pinned old
  tree, writing the manifest and new objects instead of rehashing all older
  files. A full canonical replay and readback remain required before the
  ref changes. This reduces writes, not storage limits or validation scope.
- `export --repo OLD --out snapshot.json` and
  `restore --from snapshot.json --repo NEW` require fresh destinations;
  restore recreates logical history, not physical Git ancestry. Legacy
  `migrate --from-db FILE --repo NEW` checks canonical bytes independently.
  Quiesce writers first; check the returned digest against a separate
  legacy export and verify representative historical answers before cutover.
  If interrupted, keep the original and retry with a **different** fresh
  destination. Never fail over automatically or resume two writable sources.
- Current small-store path replays and verifies complete history (64 MiB
  archive and file-input ceilings); transient disk and memory scale with the
  whole snapshot. SHA checks catch corruption, not malicious administrators.
  Rotation, secure deletion and rollback-protected restores require policy
  beyond this format. Do not use these low-level commands as a policy broker.

## Independent compatibility check for project archives

The fictional `test_project_portable_adapter.py` also sends current
project snapshots for two distinct partitions through the independent
legacy SQLite importer and back into fresh Markdown/Git repositories.
It compares portable bytes, raw events, review decisions, scope separation,
publication cutoffs and an invented attachment's exact bytes and digest.
The original refs must not move. This is a format check, not a switch of the
project's authoritative storage, a recovery procedure for a protected
workspace, or permission to store protected files in an unencrypted DB.
