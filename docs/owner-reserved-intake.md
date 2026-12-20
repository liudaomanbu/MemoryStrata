# Owner-reserved source review

This is an opt-in private Git project path, not a different approval rule for
ordinary intake. A trusted local operator can store an exact excerpt and the
edited text separately, then reconsider the edit before a candidate exists.
Neither the original nor the rationale is published to model tools by doing
this. A file wrapper may retain its own locator and source-file digest; the
core review is bound to the exact immutable excerpt, field, and draft that it
received. It does not understand or approve natural-language changes.

## Owner entry points

Use the project **admin** entry point, not `project send` or `project mcp`.
The following are example JSON requests in order, on a synthetic private
workspace. Substitute the value returned by view for the review ticket.

```json
{"action":"owner-intake-capture","id":"sample-edit","anchor":"trial-room","source":"For this trial, retain samples in the mock room only.","value":"Retain trial samples in the mock room only.","rationale":"Restated the local scope without broadening it."}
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