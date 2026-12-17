# MemoryStrata · 把项目接进记忆系统

第一次使用，先在一台电脑上建一个独立记忆库。**让 Agent 提交一条决定，你亲自核实，再让另一个会话读出来。** 这是可写的项目入口，不是只能读样本的 demo。记忆库与业务代码分开，程序不会替你改业务文件或上传仓库。

正式历史保存在本机 **Markdown + Git**，不用数据库服务。SQLite 只用于可丢弃的检索表和旧格式迁移试验；旧版独立 SQLite 库若有资料，仍是旧资料的原件，不能直接删。

## 1. 准备并自检

要求 Python 3.11 以上和 Git 2.28 以上，在可信、固定、不自动同步的位置解压。下列命令从能看到 `memorystrata.pyz` 的目录执行。完整自检还要有 Python 标准库中的 sqlite3，普通 Git 记忆库不依赖它。普通试用不需要 pip、API 密钥、付费服务或额外模型。

| | Windows PowerShell | macOS / Linux |
|---|---|---|
| 查看环境 | `py -3 -I memorystrata.pyz doctor` | `python3 -I memorystrata.pyz doctor` |
| 跑独立读写验收 | `py -3 -I tools/accept_project.py --program memorystrata.pyz` | `python3 -I tools/accept_project.py --program memorystrata.pyz` |

用 `git --version` 核实版本。Windows 没有 py 时，可用已安装的 Python 3.11+ 的 `python` 命令。自检在新的临时目录中创建并清理**合成**业务工程和账本，不向你的项目读取资料。检查 `result` 为 `passed`、`source` 为 `markdown-git`、`unsettled_receipts` 为 0。失败就停在这里，先看最后一条错误。

> 从源码使用：在可信仓库根目录先运行 `python3 -I tools/build_zipapp.py memorystrata.pyz`。若要生成完整试用包，运行 `python3 -I tools/build_zipapp.py --bundle dist/MemoryStrata.zip`。目标必须不存在。便携包的 SHA256SUMS 用于核对传输，不能替代对来源的确认。已拿到便携包无需重新构建。

## 2. 建自己的工作区

例子用 `example` 表示一个项目。选定一个稳定的小写英文标识；更名时，下列命令的 scope 和配置须一起调整。工作区要是**不存在**的新目录，放在项目、共享目录、云盘和源码目录之外，仅自己能访问。不要把工作区提交到代码仓库。

**Windows PowerShell**

~~~powershell
py -3 -I memorystrata.pyz project init --home "$HOME/strata-test" --scope example
py -3 -I memorystrata.pyz project console --home "$HOME/strata-test" --scope example
~~~

**macOS / Linux**

~~~sh
python3 -I memorystrata.pyz project init --home "$HOME/strata-test" --scope example
python3 -I memorystrata.pyz project console --home "$HOME/strata-test" --scope example
~~~

只在第一次运行 init。保留中文控制台，另开终端做下一步。暂时不想配 Agent 时，在控制台选 2，写下一条无隐私的测试决定，核实后再选 5 搜索。**收件与采信是两次不同的确认**，做完前一次可以先离开。

## 3. 让一个 Agent 真正接上

在便携包目录取本机启动参数。以下均用 macOS 命令，Windows 把 `python3` 换为 `py -3`。

~~~sh
python3 -I memorystrata.pyz project connect --home "$HOME/strata-test" --scope example --format codex
~~~

- **Codex**：核实输出路径，在你已信任的目标项目中，将输出的单个服务段合并到本地 `.codex/config.toml`。保留原配置，不要重复添加同名段、改成全局服务或提交本机路径。若项目已跟踪此文件，先用独立测试工程，不要直接留下机器专属改动。重开会话，核对服务已启用、工具可见、调用有回执。只看到 TOML 不等于接通。
- **其他支持本地 stdio MCP 的客户端**：省略 `--format codex` 获得 JSON。自有应用也可走逐行 JSON 的 `project serve`。详见[接口说明](project-api.md)。宿主不支持时使用控制台，不要放宽安全边界。
- **使用范围**：这条命令只显示配置。不会自动记录旧聊天，不保证每轮都触发。MCP 工具默认不包含审批、修改权限或终审操作。不要把管理命令或底层目录交给不可信 Agent。在同一操作系统账号下，具备任意文件读取或命令执行权的工具仍可能绕过协议，所以普通桌面只用获准的低风险内容。宿主本身可能把工具结果发给模型，调用前先核对其数据策略。

### 可选：先验证本机 Codex 宿主
如果已经从可信来源安装 Codex、命令能在终端使用，可在便携包目录运行 `python3 -I tools/accept_codex_host.py --program memorystrata.pyz`（Windows 把 `python3` 换成 `py -3`）。它启动你本机已有的 Codex，在临时合成工程、临时用户配置和两个新的独立宿主进程里，验证真实工具发现、提交、另行复核、跨会话读取、旧凭证失效和停用。不会打开现有项目、改全局配置、要求账号、发起模型回合或安装依赖；不需要 Codex 的用户可跳过。若宿主版本或系统隔离不支持，保留失败，不能据此放宽权限或称本机已接通。通过只说明这个宿主的协议链路可用；仍要在你选择的目标试验工程按下节核验实际配置和 Agent 行为。

### 第一次跨会话试验

把以下第一段发给已接入的 Agent，使用全新的测试工作区。工具名称的服务前缀由宿主决定。下面的日期和词是**虚构试验数据**，不是你的项目决定。

> 请实际调用 memory_start，day 为 2020-04-02。再调用 memory_suggest，参数为 {"id":"probe-1","anchor":"trial.channel","text":"测试记录：从 4 月 1 日起采用 blue。","value":"blue","day":"2020-04-01"}。把回执 ID 给我，再用 memory_read 查 trial.channel 在 2020-04-02 的状态。不要自己批准，不改任何业务文件。没有工具就明确说没有。

1. 新库应先显示 `assessed`，正式查询应为 `absent`。若存在未消化的材料，可能是 `pending`。这两者都不能拿 blue 作现行依据。
2. 在自己的控制台选 **1**，选日期和键，核对原文，输入认可的依据编号，填理由，输入 **YES**。若材料不对，留空返回，不必强行认可。
3. **换一个新会话**，发第二段：

> 调用 memory_start，day 为 2020-04-02，required 为 ["trial.channel"]。再用 memory_read 读同一键和日期；如是 ready，用返回的 pin 在同一会话调用 memory_check，day 不变。仅在复验也是 ready 时报告值及依据回执，否则报告阻塞状态。

此时应读到 blue。再给 Agent 一条明确的变更，**先不复核**：

> 请调用 memory_suggest，参数为 {"id":"probe-2","anchor":"trial.channel","text":"4 月 2 日起采用 green。","value":"green","day":"2020-04-02"}。只做提议，暂不执行。

换会话查询 4 月 2 日。应仍能查到 blue，但带 `action_status: verify_change`；用本次新发的 pin 做 `memory_check`，应为 `pending`、原因 `verify_change`。这时不要照旧执行，也不要先改成 green。核对原件，控制台 1 选择新记录并按实际证据处理。复核采信后，4 月 1 日仍是 blue，4 月 2 日应为 green；先前的 pin 不再可用。若是纠正旧记错的内容，使用**原生效日**，也可以用 [Markdown 草稿](manual-markdown.md)。选 **3** 可查历史、输入 W 撤回一条依据；若旧裁决失去支持，应看到争议而非沿用旧值。撤回不销毁原件。

试完用**另一套全新目录和作用域**为实际项目初始化，再生成那一套配置。不要把测试记录、示例阈值或测试库直接当成真实依据。选择你允许进入记忆的内容，不必先把整个项目导入。

### 按实际问题找依据

控制台 5 查询短词或在问题前加 `?`。对 Agent 可直接说：

> 请用 memory_recall，mode 为 question，query 是我的问题，terms 补 2–4 个可能的关键词或别名，day 用项目对应日期。命中只是线索。按稳定的键调用 memory_read 和 memory_check，引用实际返回的依据；说明条件和例外。若有 verify_change，先核实变化，不重复尝试旧值。没找到先换词或查已知键，不能假定过去没有决定。

日期与字段不能靠猜。问题模式只对已获准的现行正式值和键做词面检索，不搜索原件或候选。语义相近而没有共用词的内容可能漏掉，字词重合也可能误命中。默认启动页有预算，需依赖的键在启动时放入 `required`。保存规则时把原文中适用条件和例外一起提交，见[限定词示例](worker.md)。

## 4. 日常使用与可选能力

| 想做什么 | 去哪里 |
|---|---|
| 新决定、时间变化、纠正、核实原文 | Agent 用 suggest 提议；控制台 1 审阅，2 直接新增或纠错，3 看日期与撤回，4 处理未理解的原件，5 搜索 |
| 已有笔记或受控附件 | [逐份预览和批准](intake.md)，不要开放整盘。普通桌面只接低风险文本。PDF 和图片另需获准环境及逐项校对，不是自动 OCR |
| 自动消化与抽检 | [后台处理](worker.md)。不调用模型时只解析指定单行格式；已有 Agent 可经 MCP 提取。控制台 9 可选用经你核实的本机服务，不是必需项 |
| 不想每次提示记忆工具 | [可选 Codex 钩子](project-hooks.md)：会话开始时提醒重验，或仅收有标记的输入。宿主必须支持；不要对同一条消息重复收件 |
| 查历史、按证据综合、压缩后重验 | [召回与证据](recall.md)。上下文过期要重新启动，使用前再读和复验，不能抓着旧值继续操作 |
| 开工、暂停、换会话接棒 | 控制台 6 建任务和验收条件；Agent 用 tasks 和 handoff 保存下一步。见[任务与工作记忆](workspace.md)。结束时清理交接，不意味着抹除业务历史 |
| 从核验样本学习并自动转正 | [校准与实测复核](calibration.md)。按作用域和字段设阈值，人工核实和数值估计分开。新库不臆造先验或默认概率；验证过的通道可自动采信、按新参数复算 |

如果用便携包阅读其他说明，凡是 `python3 -m memorystrata`，都可换成 `python3 -I memorystrata.pyz`。普通桌面不开放真实凭据或敏感资料；受控环境见[访问要求](access.md)。

## 5. 停用、备份、恢复

- **停用**：控制台 8，确认暂停。先前会话失效。停掉手动启动的 worker，只移除自己添加的服务段和钩子，重开宿主确认不再调用。无需删账本。
- **备份**：使用控制台 7，为凭证目录和每次备份分别选新的、可信的独立绝对路径。首次保管恢复凭证，后续使用同一套最新凭证。普通备份是**明文**。最新清单与密钥都要妥善保管，不能只留一份旧副本。暂存交接、可重建索引和草稿不在正式备份内。
- **恢复**：先冻结旧写入，若有新数据要先做最终备份。以下示意路径须换成你本地的最新归档、独立恢复凭证和不存在的新工作区。只接受完整校验的最新一代，成功返回 `verified_paused`，不会自动启用。核对数目和权限，在新工作区开 console 选 8，再为新路径生成客户端配置。**不可同时保留两个写入口。**

~~~sh
python3 -I memorystrata.pyz project restore --home "$HOME/strata-recovered" --archive "$HOME/backup-latest" --kit "$HOME/strata-key"
~~~

业务错误通过新增勘误修复，不要把整库重置到旧时间点。安全隔离与误入处置见[恢复约定](recovery.md)。若出错，保留原件与凭证，不要在失败目录上强行覆盖。

## 6. 试验通过的判断

要区分“已收到原件”和“正确提取了完整结论”，请用[独立标注核对](worker.md)检查实际提议，包括零候选和没有长期信息的原件。不要只抽查已经成功的正式答案。

- **程序能否读写**：上面的自动验收应通过。可另跑 `python3 -I tools/measure_project.py --program memorystrata.pyz`。在 500 份合成原件中，第 102 份暂时失败，相关查询应待核、无关项可读，补扫后不重复计权。指标是这台机器上小规模试验的结果，不是吞吐承诺。当前单分区 Git 归档上限 64 MiB，含目录和历史开销，优先选小批资料。
- **你的宿主是否接通**：两次新会话、控制台和停用检查都要有实际工具结果，不能只看模型声称“已记住”。若工具缺失，先检查绝对路径、项目配置是否生效、库是否暂停，再查调用记录。
- **项目效果是否达到预期**：另记漏收、误采信、漏确认、提醒次数、读写延迟及恢复耗时。合成验收不证明真实准确率、模型能自觉遵循约束、系统账号隔离、跨设备自动同步或生产可用。首次不需要多机同步、联网模型或向量服务。
