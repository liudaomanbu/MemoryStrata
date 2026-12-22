"""Read one extraction-audit-v1 aggregate from stdin and render Chinese Markdown."""
import json
import sys


MAX_BYTES = 16 * 1024
FORMAT = "extraction-audit-v1"
SCOPES = {
    "workflow_not_model": "工作流核对，不是模型成绩（workflow_not_model）",
    "frozen_local_model": "冻结的本机模型评测，仅限该次可归因样本（frozen_local_model）",
}
CHANNELS = {"random": "随机组（random）", "targeted": "定向组（targeted）",
            "correction": "纠错组（correction）"}
COUNTS = frozenset(
    ("sampled verified_receipts not_received not_judged received_but_pending settled "
     "positive_receipts negative_receipts settled_empty_positives settled_empty_negatives negative_with_proposals "
     "expected_slots proposed_claims formal_proposed_claims partial_proposed_claims matching_slots "
     "missing_slots extra_claims wrong_value missing_qualifier complete_slots "
     "received_positives_without_proposals unattributed_receipts").split()
)


def require(condition):
    if not condition:
        raise ValueError("invalid extraction aggregate")


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result


def validate_counts(row, scope):
    require(type(row) is dict and row.keys() == COUNTS and
            all(type(n) is int and n >= 0 for n in row.values()))
    n = row.__getitem__
    sampled, verified, absent, omitted = map(n, ("sampled", "verified_receipts",
                                                "not_received", "unattributed_receipts"))
    positive, negative, unjudged = map(n, ("positive_receipts", "negative_receipts", "not_judged"))
    judged = positive + negative
    # Every sampled row is either filtered, absent, or verified. not_judged
    # is counted before filtering; judged positive/negative are counted after.
    require(0 < sampled <= 1000 and sampled == verified + absent + omitted and
            verified == n("received_but_pending") + n("settled") and
            judged <= sampled - unjudged <= judged + omitted)
    # Only the frozen lane filters rows; proven model rows must exist.
    require(omitted == 0 if scope == "workflow_not_model" else absent == 0)

    expected, matched, missing, complete = map(n, ("expected_slots", "matching_slots",
                                                  "missing_slots", "complete_slots"))
    wrong, qualifier = n("wrong_value"), n("missing_qualifier")
    incomplete = matched - complete
    # The two error counts may overlap; complete is the producer's count.
    require(positive <= expected <= 32 * positive and expected == matched + missing and
            max(wrong, qualifier) <= incomplete <= wrong + qualifier)
    proposals, extra = n("proposed_claims"), n("extra_claims")
    require(proposals == n("formal_proposed_claims") + n("partial_proposed_claims") ==
            matched + extra)

    empty_positive, empty_negative, positive_without, negative_with = map(
        n, ("settled_empty_positives", "settled_empty_negatives",
            "received_positives_without_proposals", "negative_with_proposals"))
    require(empty_positive <= positive_without <= min(positive, missing) and
            empty_positive + empty_negative <= n("settled") and
            empty_negative + negative_with <= negative and negative_with <= extra and
            positive_without + empty_negative + negative_with <= verified)


def read_aggregate(data):
    require(0 < len(data) <= MAX_BYTES)
    raw = json.loads(data.decode("utf-8"), object_pairs_hook=unique_object)
    require(type(raw) is dict and raw.keys() == {"format", "assessment_scope", "groups"} and
            raw["format"] == FORMAT)
    scope, groups = raw["assessment_scope"], raw["groups"]
    require(type(scope) is str and scope in SCOPES and
            type(groups) is dict and 0 < len(groups) <= len(CHANNELS) and groups.keys() <= CHANNELS.keys())
    for row in groups.values():
        validate_counts(row, scope)
    require(sum(row["sampled"] for row in groups.values()) <= 1000)
    return scope, groups


def render(scope, groups):
    lane = ("工作流下，已标注但未收到的原件仍按评分器口径留在分母。"
            if scope == "workflow_not_model" else "只计冻结证明覆盖并可归因的样本。")
    result = ["# 提取评测计数核对", "", f"口径：{SCOPES[scope]}。{lane}", "",
              "各组单列，不汇总、不作达标判断，也不外推全库。原件数、槽位数和提议条数不能互换。",
              "未判定在归因筛选前统计，可能与未归因重叠。已收待核和未判定也可能重叠。",
              "未归因已被评分器排除，不从评分分母再扣。不能从聚合计数还原逐件关系。",
              "匹配指找到对应槽位，不等于完整；错值与缺条件可落在同一槽位，不能直接相加。"]
    for channel, title in CHANNELS.items():
        if channel not in groups:
            continue
        n = groups[channel].__getitem__
        denominator = n("expected_slots")
        ratio = f'{n("complete_slots")} / {denominator}'
        if not denominator:
            ratio += "（分母为 0，不可计算）"
        result.extend((
            "", f"## {title}", "",
            f'- 原件：抽中 {n("sampled")}；摘要已核对 {n("verified_receipts")}；'
            f'已入评分口径：正例 {n("positive_receipts")}、负例 {n("negative_receipts")}。',
            f'- 原件未覆盖项：未收到 {n("not_received")}、已收待核 {n("received_but_pending")}、'
            f'未判定 {n("not_judged")}、未归因 {n("unattributed_receipts")}；已结清 {n("settled")}。',
            f'- 原件缺口：已收无提议正例 {n("received_positives_without_proposals")}（其中已结清 '
            f'{n("settled_empty_positives")}）；已结清无提议负例 {n("settled_empty_negatives")}；'
            f'带提议负例 {n("negative_with_proposals")}。',
            f'- 槽位：应提 {denominator}、匹配 {n("matching_slots")}、漏提 {n("missing_slots")}、'
            f'错值 {n("wrong_value")}、缺条件 {n("missing_qualifier")}；完整槽位：{ratio}。',
            f'- 提议条数：共 {n("proposed_claims")}（正式 {n("formal_proposed_claims")}、'
            f'分项暂存 {n("partial_proposed_claims")}）；额外提议 {n("extra_claims")}。',
        ))
    return "\n".join(result) + "\n"


def main(argv=None):
    if (sys.argv[1:] if argv is None else argv):
        print("只接受标准输入，不接受命令参数。", file=sys.stderr)
        return 2
    try:
        scope, groups = read_aggregate(sys.stdin.buffer.read(MAX_BYTES + 1))
        report = render(scope, groups)
    except (OSError, ValueError, RecursionError):
        print("拒绝生成报告：需提供一份有效、完整的评分器聚合 JSON。", file=sys.stderr)
        return 1
    sys.stdout.buffer.write(report.encode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
