# Windows 本机预览：第一次录入和复核

这份演练只适用于提交 `0bc44fdea100f93bfa667d061130a47738401df7`、代码树 `f8b7a71018533c358559f5033646d6a0277b5deb` 的命令行菜单 1、2、3。只使用全新合成账本，不接回旧账本，不录入真实项目材料。这里不涉及图形界面、模型或 Mystra 接入。

## 1. 从新装后的暂停状态开始

先按[固定安装指南](https://github.com/liudaomanbu/MemoryStrata/blob/529e27e9f8c3015649237924918f5225cfc72d22/docs/windows-local-preview.md#从-github-安装)完成新装。在**同一个 PowerShell 7 会话**里接着做，使用它生成的 `$preview`，不要把路径替换成现用程序或账本。如果没有本次的 `$preview`，就停止，不凭记忆拼路径。

先确认版本和状态。`local_active` 和 `outbound_enabled` 都应是 `False`。

```powershell
if ($null -eq $preview -or
    $preview.commit -cne '0bc44fdea100f93bfa667d061130a47738401df7' -or
    $preview.tree -cne 'f8b7a71018533c358559f5033646d6a0277b5deb') {
    throw 'Use the new preview from the pinned guide.'
}
$status = python -I -O -B $preview.setup status --program $preview.program --home $preview.ledger | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or $status.local_active -ne $false -or $status.outbound_enabled -ne $false) {
    throw 'Expected a paused preview with outbound disabled.'
}
$status
```

然后仅启用该合成账本的本机操作。预期 `local_active` 为 `True`、`outbound_enabled` 仍为 `False`。

```powershell
$status = python -I -O -B $preview.setup enable-local --program $preview.program --home $preview.ledger --confirm-new-generation | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or $status.local_active -ne $true -or $status.outbound_enabled -ne $false) {
    throw 'Expected local access only.'
}
$status
```

在交互终端打开控制台。不要用管道把输入传给它。退出后，用同一命令重开。

```powershell
python -I -O -B (Join-Path $preview.program 'run.py') console --home $preview.ledger
if ($LASTEXITCODE -ne 0) { throw 'Local console stopped; check the preview before continuing.' }
```

提示 `1 Save owner draft | 2 List pending | 3 Review | Enter Exit:` 的意思是：1 保存人工草稿、2 列待审、3 复核，主菜单按回车退出。

## 2. 保存一条待审草稿

选择 `1`。下面四项各占一行，全部是虚构内容；请保留条件和例外。

| 提示 | 要填什么 | 演练输入 |
| --- | --- | --- |
| `Field ID:` | 这条草稿对应哪个字段 | `trial.signage` |
| `Local source (one line):` | 单行原文，不省略适用条件 | 在本次虚构演练中，只有北侧教室使用蓝色指示牌，库房不适用。 |
| `Draft value:` | 人工拟写的值，要保留例外 | 仅北侧教室使用蓝色指示牌，库房不适用。 |
| `Why draft this?:` | 为什么这样拟写，不是采信理由 | 保留地点和库房例外，等待独立复核。 |

第一次到 `Type SAVE DRAFT:` 时直接按回车，不保存。回到主菜单选 `2`，全新账本的 `receipts` 列表应为空。

再选 `1` 填同样四项，在确认处准确输入 `SAVE DRAFT`。返回 `owner_review_pending` 表示已进入人工待审，不是已确认事实。选 `2`，找到唯一的 `field` 为 `trial.signage` 的记录，记下它的 `receipt`。这个编号每次新录入都不同；不要用别处的样例编号，也不要把字段 ID 当成回执。

主菜单按回车退出，再用上面的命令重开。选 `2`，应仍看到同一个回执，而不是另一条新记录。

## 3. 先看后取消，再独立提名

1. 选 `3`，在 `Pending receipt ID:` 输入刚记下的回执。屏幕显示原文和草稿，其中 `source` 是原文，`draft.value` 是拟写值，`draft.rationale` 是拟写原因。这个版本可能把中文显示为 `\u…` 的 JSON 转义，不表示原文已被改写。不能核对全文和例外时，先退出，不确认。
2. 在 `nominate (unknown date), dismiss, or Enter:` 直接按回车，返回主菜单，再选 `2`；同一回执应仍在待审。
3. 再选 `3` 并输入同一回执。独立核对原文、草稿和例外后，输入 `nominate`。在 `Independent review reason:` 写下另一次核对的理由，例如「已逐字核对虚构原件，适用范围只限北侧教室，库房仍不适用。」；在 `Type RECORD REVIEW:` 输入 `RECORD REVIEW`。
4. `reviewed` 表示复核操作已记录。选 `2`，该回执应不再出现在待审收件列表。这并不表示草稿被采信。日期未知是提名行为的约定及提示；复核回执不会另列日期字段。不能据此使用这条决定。

`nominate` 是提出一个日期未知的候选，`dismiss` 是驳回并且不产生候选。这里演练的是提名，不是驳回。若误选、无法核实，或确认前改变主意，留空退出，不输入确认词。详见[本版人工专属收件约定](https://github.com/liudaomanbu/MemoryStrata/blob/0bc44fdea100f93bfa667d061130a47738401df7/docs/owner-reserved-intake.md)。

## 4. 退出并停用

回到主菜单按回车退出。仍用本次 `$preview` 停用，并再次读状态。最后必须看到 `local_active` 和 `outbound_enabled` 都是 `False`。

```powershell
$status = python -I -O -B $preview.setup pause-local --program $preview.program --home $preview.ledger | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or $status.local_active -ne $false -or $status.outbound_enabled -ne $false) {
    throw 'Expected a paused preview with outbound disabled.'
}
$status = python -I -O -B $preview.setup status --program $preview.program --home $preview.ledger | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or $status.local_active -ne $false -or $status.outbound_enabled -ne $false) {
    throw 'Paused state could not be confirmed.'
}
$status
```

停用不会删除账本。如需卸载程序，使用[固定安装指南的卸载命令](https://github.com/liudaomanbu/MemoryStrata/blob/529e27e9f8c3015649237924918f5225cfc72d22/docs/windows-local-preview.md#自检停用卸载)；保留该合成账本和绑定记录。重装不会自动接回这些资料，不要用它迁移或接入旧账本。
