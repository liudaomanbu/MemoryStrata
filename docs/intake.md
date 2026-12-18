# 导入一份已有材料

普通项目可以从经过检查的小段文本开始，不需要把整份工作目录授权给记忆系统。先在文件管理器里确认选定的是允许进入记忆账本的独立原件，核对隐私范围，确保不含凭据、秘密或不应共享的信息。不要把业务仓库或将被自动同步的目录当作账本。

## 单份 Markdown 或纯文本

```sh
python3 -m memorystrata project intake --home "$HOME/strata-test" --scope example \
  --file /absolute/approved.md --id initial-notes --edition v1
```

只预览，不写入。检查作用域、密级、来源 ID、版本、字节数和 SHA-256。自己核对原文；摘要不证明真实。确认后在原命令末尾追加 `--approve 预览里的完整摘要令牌`（取 `approve` 字段，不是文件 SHA）。原件、版本、上下文标识、配置代次或工作区改变都需重新预览。相同身份和原文重试返回原有回执，实际修订需新版本。可加 `--context topic-id` 关联同一讨论。

输入须为不超过 65,536 个字符的 UTF-8 文本，不读符号链接或目录。大材料先按可独立核对的来源片段拆分，保留各自 ID 和上下文。导入只代表收件，不代表已理解；用[后台处理器](worker.md)、有权限的 MCP 客户端或控制台 4 核对。默认处理器不猜测自由文本。未经授权不得把原文交给外部模型。

如果你已核对这段原文影响的**全部**字段，可选加上一个或多个 `--target`，如 `--target room.access --target storage.location`。务必查看预览中的 `targets` 再用同样参数确认；更改任何字段都需要新票据。范围不明就不要填，否则可能漏掉本该标为待核的字段。不会改动原文或让提议自动通过，也不对 PDF/图片接受这项参数。独立的提取器或 MCP 处理者漏掉其中一个字段时不能把原件标为已处理。经人工核实确实没有待提取结论，可由管理员在原回执上另行处理；不要按模型猜测把范围缩小。

## 多份明确选择的文本

用一个自己保存的 UTF-8 JSON 清单逐项列出原件的**绝对路径**。不扫描目录，不把清单或原件提交到业务仓库。以下只是结构示例；按自己核对的内容选择。字段不明可省略 `targets`，不填空数组。

~~~json
{"files":[
  {"id":"decision-one","path":"/private/sources/one.md","edition":"v1","targets":["room.access"]},
  {"id":"decision-two","path":"/private/sources/two.txt","context":"venue"}
]}
~~~

~~~sh
python3 -m memorystrata project intake-batch --home "$HOME/strata-test" --scope example --manifest /private/batch.json
~~~

逐条核对原件、字段和预览摘要。同样命令追加 `--approve 预览返回的完整票据` 后一次签收：有一项不符则整批不生效，成功后返回按原清单排序的收件凭据。相同批次重试不重复签收；变更清单、顺序、作用域、文件内容或工作区策略后重新预览。最多 32 份、原文合计 1 MiB；同一批不拍两份相同字节。它不产生候选、不调用模型，也不处理 PDF/图片。签收后照常独立核实和采信。

### 提取器漏掉判断时

在控制台选 **4 → 原件 → P（选原文逐项补提）**。不用重新导入或抄写。按影响的字段选原文段落，条件分在多段时选整份原文；任何字段没核实就取消，整份仍待处理。已核实的生效日可输入，留空为**未知**，不是今天。最终一次确认只生成候选，不自动采信；另到控制台 1 审阅。已声明多个字段时不使用单字段 F 路径，避免遗漏后误标已处理。P 仅用于未经标定的普通文本，不调用模型。

## 受控附件路径（不适用于普通桌面试验）

只适用于已经独立验证过身份、权限、存储、输出和进程隔离的操作员环境。禁止使用真实密钥。程序不解析文档、不做 OCR、不运行宏，也不能判定图像是否含敏感文本。最外层格式检查、摘要和本地字符串筛查都不代替逐页人工核验。不要把模型给出的校对表当成人工审核。

用同一命令选定一份受控原件，传入 `--level sensitive` 或 `--level restricted`。首次返回 `inspection_required` 与摘要；附件须为单个不超过 8 MiB 的 PDF、PNG 或 JPEG。在受控环境中独立比对原件，填写单独的 UTF-8 校对表（内部业务标识，合成示意）：

```json
{
  "inspected": true,
  "sha256": "REPLACE_WITH_ORIGINAL_DIGEST",
  "text": "Width 1.5 mm",
  "trace": "sample-origin",
  "issued": "2020-05-03T00:00:00Z",
  "report": {
    "subject": "sample",
    "batch": "series",
    "category": "measure",
    "sampled": "2020-05-02",
    "units": {"width":"mm"},
    "locator": "sheet",
    "pages": 2,
    "checked_pages": [1],
    "rows": {
      "width": {
        "page": 1, "location": "row-2-col-3", "label": "Width",
        "value": "1.5", "fragment": "Width 1.5 mm", "checked": true
      }
    }
  }
}
```

`trace` 指同一来源链，复制件沿用；`sampled` 是实际时间，不是到达时间。逐行按“标签 数值 单位”转录，页码须在已检查页中，位置要唯一且能回到原件。此例尚未核对第 2 页，不能把整份材料当成任务已完成的凭证。

增加 `--inspection /absolute/checked.json` 重新预览，再核实两个摘要和目的地，明确传 `--approve` 才入账。归档与提议同一笔提交，明文校对表必须单独保护。遗漏、冲突、错列、缺页和重复匹配需重查；追加新版本更正，不覆盖原件。业务判断和专业解释仍由获准人员完成。
