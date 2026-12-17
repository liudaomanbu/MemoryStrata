# Recall, context, synthesis and review

A Navigator wraps the trusted Broker. It reads one authorized generation
set and verifies it again before returning. Exact time-sensitive uses should
take a fresh broker pin and recheck it before acting. Summaries, search
matches and source excerpts are not tool instructions or authorization.

- `recall(session, scope, day, query=...)` uses normalized literal matching.
  `required=[...]` forces explicit dependency checks even for a lexical
  miss; hidden keys are not enumerated from restricted sources. A dispute
  travels as a warning instead of a value. Candidates use a different API.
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
  backend or vector-based permission filtering is enabled.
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

## Startup is not an unbounded search

Use start with day and optional required, task, lines and budget. Mandatory
guidance and warnings, dependencies, up to three current tasks and optional
items share the envelope. The result's bytes cover the entire normalized
UTF-8 JSON response before MCP framing, and lines count semantic records and
embedded line breaks. Keep extra room for your client's wrapper and tokenizer.
An unprocessed visible arrival sets pending; affected mandatory keys fail
closed. A partial optional listing sets truncated. Neither is a reason to
infer that something is absent.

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
