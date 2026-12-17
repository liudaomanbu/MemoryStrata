# Runtime confidence kernel

`memorystrata.calibration.Calibration(config, audits)` is a pure function of
its declared scope/field, versioned calibration data and observations. The
host owns group mappings, verified origins and the closed set of labels.
This library is not an authority to publish, a classifier, or a ready-made
choice of probability threshold. No probabilities are assigned to grades.

For a checked class H, original report R and extraction E, staged mode uses
P(E|H) = sum over R of P(R|H) × P(E|R). It assumes conditional independence
given R within comparable groups. In the binary test a 90% symmetric source
and an 80% symmetric reader yield 74%, not 72%, at equal base rates. Joint
mode measures P(E|H) directly *instead*. Each group has an immutable ID,
axis, condition, version and grade. Comparability is never inferred from
similar names. See tests/test_calibration.py for complete synthetic inputs.

- Use independent checked prior rows for base rates. Random checked training
  rows update only the layers they verify. Unknown labels do not add misses.
  Targeted and correction observations are visible separately, not silently
  treated as representative. Corrections to the facts themselves are a
  different operation. Frozen test rows are never training data.
- Ungrouped rows use empirical conditional error frequencies. A declared
  comparable family supplies candidate (alpha, beta, mass) triples, not one
  universal smoothing constant. The beta-binomial marginal likelihood weights
  each candidate across comparable groups. Conditional correctness integrates
  the posterior predictive rates. Errors among the *other* classes still need
  measured frequencies. No observations in a required row means abstention.
- Require an exhaustive, mutually exclusive frame (include other if needed).
  Combine evidence in log space using binary log odds or categorical softmax.
  A two-class denial can update beliefs but does not assert a new positive
  fact. A multiclass denial has no calibrated alternative by default. Never
  manufacture a winner from silence, a prior, missing cells or unverified
  provenance. Supply distinct verified event IDs for independent observations;
  a shared lineage counts once, and uncertain copies collapse conservatively.
  Contradictions within a collapsed unit yield unknown, not a lexical winner.
- Hold-out reports separate channels, coverage, misses, wrong promotions,
  bins, threshold-near cases and a multiclass Brier sum. Scores measure the
  selected samples only. They do not establish population calibration,
  threshold suitability, or that a claim is safe to publish. In particular
  these calculations cannot override a human review or an unresolved dispute.
