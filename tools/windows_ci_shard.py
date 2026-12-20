"""Run one Windows CI shard without changing unittest discovery semantics."""
import argparse
import unittest


# Rounded seconds from the two successful Windows baseline jobs. Only
# module-level estimates are stored; a new module gets a size-based estimate.
WINDOWS_SECONDS = {
    "test_access": 19, "test_audit_selection": 17, "test_authority": 11, "test_client": 15,
    "test_console": 60, "test_context": 16, "test_decision_receipts": 9, "test_draft": 15,
    "test_effective_day_review": 6, "test_effective_instants": 11,
    "test_extraction_audit": 33, "test_git_staged_batch": 18, "test_hooks": 5,
    "test_installed_bounded_gap": 18, "test_installed_concurrent_sessions": 11,
    "test_installed_trial": 64, "test_intake": 20, "test_journal": 9, "test_manual": 14,
    "test_measurement": 12, "test_narrow_qualifier_scope": 46,
    "test_owner_reserved_intake": 68, "test_partial_current": 27, "test_partial_review": 76,
    "test_preview": 8, "test_project_portable_adapter": 4, "test_qualifiers": 5,
    "test_questions": 13, "test_recall": 14, "test_recovery": 12, "test_rejection": 17,
    "test_retained_receipts": 10, "test_review_history": 13,
    "test_standing_evidence_scope": 21, "test_startup_pinned_view": 15, "test_tiers": 15,
    "test_trusted_compaction": 10, "test_use_guard": 51, "test_verified_session": 10,
    "test_worker": 66, "test_workspace": 9,
}


def weight(nodes):
    counts = {}
    for case in nodes:
        module = type(case).__module__
        counts[module] = counts.get(module, 0) + 1
    total = sum(WINDOWS_SECONDS.get(module, count * 2) for module, count in counts.items())
    # Git-backed qualifier cases are expensive and have expanded since the
    # measured baseline. Later Windows logs averaged about 7s per new case.
    return max(1, total + 7 * max(0, counts.get("test_narrow_qualifier_scope", 0) - 18))


def cases(suite):
    for node in suite:
        if isinstance(node, unittest.TestSuite):
            yield from cases(node)
        else:
            yield node


def partition(discovered):
    groups = []
    for suite in discovered:
        # Inspect but do not reconstruct the top-level suite: load_tests
        # may choose specific cases or contain additional nested suites.
        nodes = list(cases(suite))
        groups.append((suite, weight(nodes), {type(case).__module__ for case in nodes}))
    # Custom load_tests may return cases from a module that also occurs in
    # another discovery group. Keep the full interval of its occurrences:
    # moving a separating module away could coalesce two fixture runs.
    last_group = {module: i for i, (_, _, modules) in enumerate(groups)
                  for module in modules}
    bundles = []
    left = 0
    while left < len(groups):
        right = left
        seconds = 0
        i = left
        while i <= right:
            _, cost, modules = groups[i]
            seconds += cost
            right = max(right, *(last_group[module] for module in modules)) if modules else right
            i += 1
        bundles.append((range(left, right + 1), seconds))
        left = right + 1

    # Assign the longest bundles first. Retain original suite order
    # when assembling each lane, including custom load_tests ordering.
    totals = [0, 0]
    selected = {}
    for indexes, seconds in sorted(bundles, key=lambda b: (-b[1], b[0].start)):
        lane = min(range(2), key=lambda i: (totals[i], i))
        selected.update(dict.fromkeys(indexes, lane))
        totals[lane] += seconds
    shards = (unittest.TestSuite(), unittest.TestSuite())
    for i, (suite, _, _) in enumerate(groups):
        shards[selected[i]].addTest(suite)
    return shards


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("shard", type=int, choices=(1, 2))
    parser.add_argument("--list", action="store_true", help="print test IDs instead of running")
    args = parser.parse_args()
    suite = partition(unittest.defaultTestLoader.discover("tests"))[args.shard - 1]
    if suite.countTestCases() == 0:
        parser.exit(1, f"Windows shard {args.shard} contains no tests\n")
    if args.list:
        for case in cases(suite):
            print(case.id())
        return 0
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.testsRun == 0:
        parser.exit(1, f"Windows shard {args.shard} did not execute any tests\n")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
