# Project event journal

The Git operator route can transfer a project snapshot, but a project must
not use the legacy operator query to bypass freshness, policy or authorization.
One published partition, one commit and one portable receipt chain contain:

- authoritative, immutable UTF-8 JSON events as source objects, including the
  captured original, optional attachment with digest, arrival time, source
  edition and scope supplied by the host. Use an opaque unclassified scope
  and empty target list if routing is not known. An empty list blocks reads
  throughout the declared scope; do not present guesses as verified routes.
- generated Markdown for affected keys, in the same commit. A slot identity
  is scope + stable subject/field/condition anchor + effective local day.
  Use a separate anchor for distinct subjects, conditions and point events.
  Dates are interpreted in the declared anchor timezone (UTC if omitted).
  Use the project query for state/stop/point semantics, not raw card bodies.
- control snapshots and original review receipts independent of computed
  probabilities. Prior review coverage does not silently expand on replay.

## Owner-only API

Journal.create(path) creates a fresh partition. Journal(path).commit(events,
expected=version) validates one private candidate and swaps one Git ref; use
one event per online step. A batch is also available for frozen imports and
replay tests. Journal.read(version=...) or read(known_at=...) pins an older
knowledge cut. The returned Book is for the trusted broker, not a tool to
give an untrusted client. Do not let a model choose its own provenance,
calibration, collection scope, terminal review, coverage or authority.

Events have id, scope, at (UTC), op and data. IDs are portable lowercase
identifiers of at most 64 characters. Reusing the same ID and payload returns
the original receipt even after a stale base. Changing a request needs a new
ID. See tests/test_journal.py for complete independent examples.

- capture: text, origin, edition, targets, optional lineage, host checks,
  source/reader group, attachment and timestamp. First publish this alone.
  A receipt means captured, **not** accepted.
- assess: receipt, outcome, claims. Each claim has an ID, anchor, actual
  effective day (or unknown), exact source fragment, grade, optional value,
  direction, kind and end. Use empty claims for a verified non-fact.
  Unresolved assessments persist a reason and retry condition. They never
  let an older result answer on behalf of a still-pending input. Report
  partial extraction as degraded and retry the whole receipt in this version.
- review: anchor, when, reviewed (all current claim IDs), choose (one
  supported ID or null for a rejection), actor and reason. An unreviewed
  authoritative challenge is a dispute, not an automatic override.
- withdraw: targeted claim IDs, reason, actor. For a correction append a
  checked replacement naming the old IDs at that same field and boundary.
  A move to another day needs explicit withdrawal and new evidence instead
  of inventing a new event on the correction day. Missing/cyclic targets
  cannot be used; unresolved competing corrections cannot choose a winner.
- audit: anchor and a single checked sample. parameters: anchor, previous
  policy ID or null, config and explicit audit IDs. See calibration.md.
  Publishing is synchronous and atomic across the affected anchor including
  old days. Revert by publishing a new version of a known policy. Never
  overwrite history. Calculations use unrounded probabilities; stored
  display probabilities use 12 decimal places. Exact historical replay
  rejects a projection mismatch rather than silently changing a decision.

A read rebuilds and verifies the source history. A current query omits
candidates. The owner can separately inspect pending work and proposed
evidence. Rebuilding with Journal.rebuild(target, journal.inputs()) regenerates
all Markdown projections, reviews and logical history from the input-only
package. This is a sensitive administrative recovery primitive, not the
end-user backup or sanitization boundary. A snapshot missing any referenced
material fails verification. The current implementation privileges replay
over throughput and is intended for bounded local partitions.

## Human decision receipts

New approvals carry a server-generated decision-2 attestation. It
records the reviewed boundary, previous decision and result, submitted
reason, actor, timestamp, reviewed evidence and source digests, selected
statement (or explicit rejection), conflicts and applicable policy. Read the
review event via the owner receipt action with its decision ID. This is
not an external signature: protect the ledger and its authentication material.
The attestation is recomputed and checked against the preceding stream on
replay. Caller-supplied summaries cannot override it. Inputs from before this
addition stay replayable without pretending they had a contemporary receipt.

A later identical statement not reviewed at decision time cannot silently
replace all withdrawn support. Resolve the resulting dispute explicitly.
If a conflicting non-authoritative suggestion arrives after a decision,
the owner queue surfaces it separately as new_evidence; it is not a veto.

An explicit NO rejects the reviewed options at that field and date. New
rejections carry a rejection-1 receipt. A weak copy does not revive a
rejected choice. An unreviewed authoritative challenge goes to review.
A different option with qualifying positive support and no conflict can
still be promoted by the measured policy. It has its own evidence, no
human approval, and a prior_rejection pointer in owner history. An old
affirmative decision still needs its original support or a fresh review.
Earlier receipts retain their historical interpretation on replay; if an
old rejection is ambiguous, review the slot again rather than editing it.
