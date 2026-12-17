# 把核验数据用于一个字段，而不是替整库猜概率

**初次试用可跳过。** 以已核准的普通项目资料建立候选，用控制台 1 核实后可正式采信。下文是可选的、按实际核验数据启用自动采信的操作员路径。不要把演示参数带到自己的项目里。高风险字段不是永久手审；它同样可以设置单独的风险阈值并加强抽检，但要先有适用数据和独立复核。

## 发布前

1. 选一个已定义清楚的字段、适用条件、互斥完整的取值集合、来源和提取器版本。自由文本不能直接套用其他分类器。新模型、新版本或不可比的样本换组名。验证项目公开名称不等于证明实际模型身份。无法确认版本时，用未经标定的普通入口。
2. 在独立操作员环境准备 UTF-8 JSON（上限 4 MiB）。以下是**故意不足以自动采信**的结构示例。完整合成例见验收脚本 `tools/accept_project.py` 的 `calibration()` 与 `confidence()`。真实标签要逐项独立核实。
3. `prior` 表示起点样本，`train` 用于学习，`test` 为独立留出核验。只用 `random` 的代表性样本估计总体。把定向检查标为 `targeted`，主动纠偏标为 `correction`，未核实的标签不填。每条 `event` 必须能回到独立核验依据，不能以不同 ID 重复记同一事件。系统可以检查 ID 和分组冲突，不能替人识别所有同源材料。
4. `joint` 测整条链路，不把两层再乘一遍；`staged` 分开测来源与提取器（`actual`、`reported` 和 `read`）。不同组明确声明条件、版本和材料档位。下方英文部分解释公式和部分共享的假设。

```json
{
  "action":"publish", "anchor":"example.channel", "batch":"first", "previous":null,
  "config":{
    "labels":["A","B"], "threshold":null, "basis":"unmeasured synthetic example",
    "mode":"joint", "groups":{"example-v1":{"axis":"joint","version":"v1","conditions":"plain","grade":"reported"}}
  },
  "samples":[
    {"event":"base-a","role":"prior","channel":"random","actual":"A","basis":"synthetic-only"},
    {"event":"base-b","role":"prior","channel":"random","actual":"B","basis":"synthetic-only"},
    {"event":"observed-a","role":"train","channel":"random","source":"example-v1","actual":"A","read":"A","basis":"synthetic-only"}
  ]
}
```

## 预览、复核、确认

```sh
python3 -I memorystrata.pyz project calibrate --home "$HOME/strata-test" --scope example --plan checked.json
```

Windows 把 `python3` 换成 `py -3`。先看 `tests` 分渠道的实际样本数、未知数、错采、漏采、Brier 分数和临界条目；再核对 `recalculated` 中每个受影响的实际日期、新旧状态、值是否变化、人工裁决及争议。条件和成本依据写在 `basis`。不设置 `threshold` 或置为 null 时只计算、不自动采信。设置数值时，便捷入口要求至少存在能评分的独立随机留出核验；这只是拒绝空验收的下限，**不是样本量充分、阈值可靠或误差可接受的证明**。用新的未参与调参的样本独立验收；不要按同一批验收结果反复调数，再称其为独立验证。

只有复核后才在同一命令末尾追加 `--approve 预览的approve值`。预览不会写入。参数、账本或权限变化都要重验。再次提交同一批次和相同内容不会重算成另一次发布。新批次用新的 `batch`，`previous` 填上次的批号，提供**全部适用核验样本**（原样保留的旧样本不重复计数），不自动把新组合并回旧组。撤回一版参数时也按此方式另发一版；要停止自动采信，可明确发布空阈值。手工确认不因估计变化而自行撤销。

## 单独绑定经核验的输入通道

只有当模型、组别和实际运行环境确实一致，才另建一份输入文件，以同一预览、核对和签发流程绑定。此操作使旧会话失效。下例是上面的示意组，真实版本自行核实。

```json
{"action":"bind","anchor":"example.channel","profile":"trial-v1","model":"v1","source":"example-v1"}
```

分阶段时另写 `reader`，并让 `model` 与经核实的提取器版本一致。绑定后用 `project connect --home 路径 --scope example --profile trial-v1` 获取这个普通通道的启动参数，也可加 `--format codex`。此配置只适用于同一来源、提取器、档位和条件。模型或用途改变后先停用旧配置，改回普通入口；不要把已标定通道交给身份或版本可自由变化的代理。分组名称在整个作用域内不能换含义。默认 `local` 仍不带标定，文件、钩子和独立用户确认不会自动冒充上述通道。

确认配置没有授予其他目录访问权或外发权。测量与配置文件包含核验信息，不能提交到业务仓库；账本备份也要保护。底层 `admin` 和 Python 入口仅供可信操作员，不能作为模型工具或权限边界。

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
