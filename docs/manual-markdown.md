# P1-1 · Markdown 手工更正试验

**保存草稿不会改已发布事实。** 受信操作员先看差异，再对这个具体候选做确认。示例在一份独立裸 Git 库里发布；原有 SQLite 预览不切换、不双写。只支持内置合成样例生成的资料库，不要用于真实记忆。

## 直接试跑

有 Python 3.11+ 和 Git 2.28+ 时：

```sh
python3 -m memorystrata manual demo
```

Windows 把 `python3` 换成 `py -3`。结果应显示第 6 日当时认知为 A、更正前 B、收件逻辑版本待核、更正后 B-corrected。原样重试仍取得第 4、5 版回执，不增加发布版本。默认清理临时目录；`--out manual-demo` 会保留合成文件，使用一个不存在的新目录。

## 自己做一处更正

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

## 机制取舍与回退

| 机制 | 行为 |
| --- | --- |
| 工作区与发布区 | `editable/draft.md` 可改，权威已提交版本在独立 `published.git` 的 `refs/heads/published`。草稿不能放进裸库目录。同一源内只发布这一引用，读者固定一个提交。没有运行双写或同步任务。 |
| 引用和确认 | 先由已发布基线解出草稿目标和历史依据。未登记、错误作用域、过期基线、无法取得原件、坏引用、冲突标记、变化后的待审批内容，均不发布。预览摘要绑定这份候选及手改原始字节，不是账号身份或操作系统授权。 |
| 原件与裁决 | 第一个逻辑提交保存原始 Markdown/描述文件的复核快照；第二个逻辑提交引用它，追加更正判断与合成裁决。既有依据用于留档审阅，不把原来支持旧值的项直接算作新值证据。 |
| 发布与重试 | 在单独 Git 索引里生成候选树，重读校验，再以比较旧 ref 的一次更新发布两份完整逻辑版本。竞争或写到一半不会改已发布引用。相同操作重试取原回执；同 ID 不同内容或新请求用旧基线时拒绝。 |
| 可回退 | 草稿未发布直接丢弃。已发布后，基于最新版本再开一个草稿，经同样流程把值和正文更正回希望保留的内容；旧修订和审计仍可查。不会移动源引用到旧历史。 |

本实验保留了两份逻辑版本，**只有一次物理发布**。第 4 版 `pending` 是在历史查询中可验证的边界，不代表已经实现两次独立的异步收件/结算、任意目录巡检、后台恢复队列或中途自动处理。也没有接入真实授权、系统分级、多个受管附件搬迁或模型判断。合成标记防止把普通仓库误当工作台，不能挡住有底层读写权的人。普通 SQLite 预览继续用现有命令。
