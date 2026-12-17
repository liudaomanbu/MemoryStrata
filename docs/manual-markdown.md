# 项目工作区 · 在 Markdown 编辑器里更正一条记忆

这是 **project** 正式写入口的一个受控操作。适用于普通、只有 private 分区的本地工作区。直接保存草稿不会发布，也不需要打开 Git 裸库。只允许受信操作员操作，别把这个命令注册为模型工具。

假设已按[项目接入说明](project-api.md)准备好程序和工作区，在 example 域有一条 release.strategy 状态，原始生效日为 2020-04-01。用实际参数替换示例。Windows 可将 python3 换成 py -3：

~~~sh
python3 -I memorystrata.pyz project draft --home "$HOME/strata-test" --scope example --file "$HOME/change.md" --anchor release.strategy --day 2020-04-01
~~~

1. 先选一个**不存在**的文件名，且位于受保护、不同步、项目和账本之外的目录。前三行是机器校验的身份信息，**只编辑第四行开始的正文**。正文就是这条记忆的完整新值，不是变更说明。用纯文本编辑器保存 UTF-8；未知来源草稿一律不要应用。
2. 使用下列命令查看 before / after、有效区间（until 不含当天）、existing 中的已有依据和 active 中仍生效的依据。对照原件，确认没有把新发生的变化当作更正。原因会进入本地历史和命令行，请使用不含隐私的简短说明。
3. **确认后**原样重复预览命令，仅追加 --approve 和刚才的摘要。摘要只锁定字节及目的地，绝不是身份认证。相同请求重试只返回已有裁决；如果期间策略、证据或其他版本变化，请另开新草稿。要撤销已发布的更正，也应从最新状态重新发起，不重置 Git。

~~~sh
python3 -I memorystrata.pyz project draft --home "$HOME/strata-test" --scope example --file "$HOME/change.md" --reason "核对原文后改正转写"
python3 -I memorystrata.pyz project draft --home "$HOME/strata-test" --scope example --file "$HOME/change.md" --reason "核对原文后改正转写" --approve APPROVAL_FROM_PREVIEW
~~~

更正只作用在所选生效边界，保留显式截止日和后来的独立变化。系统保存草稿全文、提取和人工裁决三条逻辑记录，在一次 Git 发布中可见。原件含换行和文件头；新值统一采用 LF，末尾一个排版换行不计入值。已有依据保留原语义，不会把旧值的所有支持项改写成新值的支持项。

如果真实情况从某天才改变，应在控制台以**新生效日**登记，不能覆盖过去。未处理收件、未决争议、时间不明、点事件等不走此入口；先在控制台核实。账号身份、编辑目录权限和不让外部工具读取草稿仍由操作员负责。草稿不会自动删除。

---

## 旧版 P1-1 · 仅用于回归的合成样本

**保存草稿不会改已发布事实。** 受信操作员先看差异，再对这个具体候选做确认。示例在一份独立裸 Git 库里发布；原有 SQLite 预览不切换、不双写。只支持内置合成样例生成的资料库，不要用于真实记忆。

### 直接试跑

有 Python 3.11+ 和 Git 2.28+ 时：

```sh
python3 -m memorystrata manual demo
```

Windows 把 `python3` 换成 `py -3`。结果应显示第 6 日当时认知为 A、更正前 B、收件逻辑版本待核、更正后 B-corrected。原样重试仍取得第 4、5 版回执，不增加发布版本。默认清理临时目录；`--out manual-demo` 会保留合成文件，使用一个不存在的新目录。

### 自己做一处更正

```sh
python3 -m memorystrata manual init --out strata-lab
python3 -m memorystrata manual stage --repo strata-lab/published.git --work strata-lab/editable --scope launch --record b --at 2031-03-11T10:00:00Z
```

用任意编辑器打开 `strata-lab/editable/draft.md`，例如把前置区的 `"value":"B"` 改为 `"value":"B-fixed"`，并修改正文。保留 `reviewed` 中已有的依据 ID，不要改 `review.json`；它不是授权文件。草稿用 JSON 前置区和普通 Markdown 正文，发布后保留正文的原有字节、换行和扩展字段。

```sh
python3 -m memorystrata manual review --repo strata-lab/published.git --work strata-lab/editable --scope launch
python3 -m memorystrata manual apply --repo strata-lab/published.git --work strata-lab/editable --scope launch --approve APPROVAL_FROM_PREVIEW
python3 -m memorystrata manual query --repo strata-lab/published.git --scope launch --anchor launch.channel --valid-at 2031-03-06
python3 -m memorystrata manual query --repo strata-lab/published.git --scope launch --anchor launch.channel --valid-at 2031-03-06 --known-at 2031-03-06T10:00:00Z
```

将 `APPROVAL_FROM_PREVIEW` 换成实际输出的 `approval_sha256`，只有确认该差异后才执行。普通查询看到 B-fixed，认知截止在第 6 日的查询仍看到 A；加 `--version 3` 可明确查询更正前 B。切换到第 4 版可验证只收件尚未评估，返回 `pending`。

这里的 `--at` 是人工输入的**合成时间**，不是可信生产时间。每次新修订用不早于当前已发布的合成时间。更正的有效日、锚点、作用域、事实 ID、初次生成时间和已有未知扩展字段都从权威记录继承。结构化值变化后，新的可信度标为未知，不把旧评分套到新值。

### 机制取舍与回退

| 机制 | 行为 |
| --- | --- |
| 工作区与发布区 | `editable/draft.md` 可改，权威已提交版本在独立 `published.git` 的 `refs/heads/published`。草稿不能放进裸库目录。同一源内只发布这一引用，读者固定一个提交。没有运行双写或同步任务。 |
| 引用和确认 | 先由已发布基线解出草稿目标和历史依据。未登记、错误作用域、过期基线、无法取得原件、坏引用、冲突标记、变化后的待审批内容，均不发布。预览摘要绑定这份候选及手改原始字节，不是账号身份或操作系统授权。 |
| 原件与裁决 | 第一个逻辑提交保存原始 Markdown/描述文件的复核快照；第二个逻辑提交引用它，追加更正判断与合成裁决。既有依据用于留档审阅，不把原来支持旧值的项直接算作新值证据。 |
| 发布与重试 | 在单独 Git 索引里生成候选树，重读校验，再以比较旧 ref 的一次更新发布两份完整逻辑版本。竞争或写到一半不会改已发布引用。相同操作重试取原回执；同 ID 不同内容或新请求用旧基线时拒绝。 |
| 可回退 | 草稿未发布直接丢弃。已发布后，基于最新版本再开一个草稿，经同样流程把值和正文更正回希望保留的内容；旧修订和审计仍可查。不会移动源引用到旧历史。 |

本实验保留了两份逻辑版本，**只有一次物理发布**。第 4 版 `pending` 是在历史查询中可验证的边界，不代表已经实现两次独立的异步收件/结算、任意目录巡检、后台恢复队列或中途自动处理。也没有接入真实授权、系统分级、多个受管附件搬迁或模型判断。合成标记防止把普通仓库误当工作台，不能挡住有底层读写权的人。普通 SQLite 预览继续用现有命令。
