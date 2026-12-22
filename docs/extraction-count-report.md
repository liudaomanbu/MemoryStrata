# 提取评测：只读中文计数核对

报告只从标准输入接收一份 UTF-8 的 `extraction-audit-v1` 聚合 JSON（最多 16 KiB），向标准输出写 Markdown。它不访问工作区、模型、标注表、原件、样本凭证或网络，也不接受路径或其他参数。不改变评分和抽样逻辑、不验签或证明输入的来历。格式或计数明显矛盾时非零退出，不输出部分报告或回显输入。

## 可复制的纯合成格式示例

以下手写计数只测试格式和口径，**不是模型实测**。从源码根目录执行：

```sh
python3 -I tools/report_extraction_counts.py <<'JSON'
{
  "format": "extraction-audit-v1",
  "assessment_scope": "workflow_not_model",
  "groups": {
    "random": {
      "sampled": 1, "verified_receipts": 1, "not_received": 0,
      "not_judged": 0, "received_but_pending": 0, "settled": 1,
      "positive_receipts": 1, "negative_receipts": 0,
      "settled_empty_positives": 0, "settled_empty_negatives": 0,
      "negative_with_proposals": 0, "expected_slots": 2,
      "proposed_claims": 1, "formal_proposed_claims": 1,
      "partial_proposed_claims": 0, "matching_slots": 1, "missing_slots": 1,
      "extra_claims": 0, "wrong_value": 1, "missing_qualifier": 1,
      "complete_slots": 0, "received_positives_without_proposals": 0,
      "unattributed_receipts": 0
    }
  }
}
JSON
```

这里完整槽位为 `0 / 2`。一个匹配槽位既错值又缺条件，两个错误计数不能直接相加。没有应提槽位时，`0 / 0` 表示不可计算，不是零分。原件、槽位和提议是不同单位，不可相互扣减。

## 对照口径

- 工作流（`workflow_not_model`）不是模型成绩。冻结本机模型（`frozen_local_model`）仅限评分器已经归因的独立样本；未归因项不在模型分母，不应再次扣减。未判定在筛选归因前计数，可能与未归因或已收待核重叠。
- 随机、定向、纠错三组分别显示，不混成全库分数。聚合计数无法说明哪条原件同时发生了哪些问题，也不能据此认定模型准确率或是否达标。
- 关系校验只使用现行评分器能直接保证的条件，例如每条抽中原件归入已核对、未收到或未归因之一，应提槽位等于匹配加漏提。不会因为错值与缺条件、未判定与未归因同时出现而拒绝有效报告。

`python3 -m unittest discover -s tests -p test_extraction_count_report.py` 另外验证当前评分器用新建合成账本产生聚合 JSON，再由本命令生成中文报告。此测试不访问现有工作区或真实标注。
