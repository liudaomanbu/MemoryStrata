# Local workspace contract

Use a new private path outside the project and any synced directory. The
owner process initializes a workspace with an explicit scope map and profile
allow-list. Keep current.json, policies and the lock out of client reach.
Public/private/sensitive ledgers live in separate repositories. Versioned
policy swaps invalidate old sessions, including after a pause and resume.
Changing the partition inventory is a migration, not a way to hide a
partition and serve an obsolete lower-tier result.

Default configuration opens a private, local, low-risk project channel. No
sensitive material is allowed. Experimental sensitive support requires an
independently isolated host, explicit owner admission and model/environment
ceilings. A config boolean is an attestation by a trusted host, not a sandbox.
If a client can read the broker's store or invoke arbitrary owner commands,
use only non-sensitive inputs and keep sensitive admission off.

The journal's task action distinguishes exploring, planned, active,
awaiting_evidence, paused, completed and dropped. Each update names the
previous event, an explicit reason and a stable task ID. Only the first event
sets the goal and acceptance criteria. A terminal state needs an explicit
reopen. A partial unit of work, an upstream notification and a merged change
are not implicit completion. The owner must confirm completion and all
required fields must be usable; missing, disputed or changed inputs block
acceptance or reopen its effective state. A confirmed historical value that
now requires verification is not usable for acceptance. Prior completion
receipts are preserved, and replay does not reinterpret their original
publication rules. Cross-partition acceptance is not
inferred from a single partition: consolidate in a suitably protected scope.

For evidence follow-up, match subject, batch, category, sample-date window,
units and required fields. Multiple matching work items cannot both claim the
same report automatically. The locator and decided original are still
required for audit. These checks do not implement OCR, interpretation or
professional advice. Only use synthetic data for tests.

The work/ area is transient. Each handoff explicitly names the task and its
current version. Content consists of goal, next, ruled_out, constraints and
pointers (include a minimal reproducible summary, not just a temporary path).
Pausing retains the checkpoint. Ending removes the managed checkpoint; a
new task generation cannot revive it. External referenced artifacts are not
deleted automatically. Work checkpoints never enter source snapshots or
routine backups. The receiving client must query the current facts with its
own authorization. No parent capability, confirmation or taint exemption is
transferred.

Guidance supplies allowed rule values and skill descriptors. A procedure is
not blocked just because a model is capable; explicitly named resources are
still checked against scope and level. No rule, skill or temporary override
grants read, write or external action privileges.

A configured model name (including a vendor alias) does not prove what the
host is serving or that the model can safely replace a procedure. Keep
authorized capability descriptions visible until an independently verified
capability check exists. Existing `satisfied_by` metadata remains readable
for compatibility; it does not hide a skill on its own. Retrieving the body
still requires the original scope and clearance, and cannot grant actions.
