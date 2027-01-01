# 原生宿主方言与插件包预览（#277，Phase 5 Wave 1）

本模块 `memorystrata.harness_plugins` 位于同一核心便携包，提供受信本地适配器的方言转换、候选收件前置检查与隔离包预览。**它不是新的授权入口、后台服务、授权令牌或已安装的插件。** 没有新增 CLI/MCP 工具，不修改原有 [标记收件钩子](project-hooks.md)、[中立项目协议](project-api.md)、真实用户宿主配置或记忆总库。真正安装注册、独立来源核实与中心引擎队列/生命周期接线需 P5-7；真实双宿主验收需 P5-8。当前只接普通单 `private` 的已获准绑定，不接受受保护或混级工作区；不因零 MCP 优先放松现有 Broker、污点、密级、原子提交及采信前核验。

## 1. 宿主边界、方言与证据

| 目标 | 此组件实际提供 | 未建立的证明 |
| --- | --- | --- |
| Antigravity（`agy`） | 原生 camelCase 输入 `hookEventName` / `conversationId` / `rootConversationId`；`SessionStart` 输出 `injectSteps[].systemMessage`，固定状态元数据；`PreInvocation` 仅 `invocationNum == 0` 候选，取 `lastUserInput` | [官方 Hooks 文档](https://antigravity.google/docs/hooks/) 同时区分原生协议和较新 App 2.39+ 的 Agent Plugins 1.1 portable snake_case；后者不是本组件的 AGY 方言。root ID 不同为子代理初筛，ID 相同/缺失均不是原创或真实授权证据；独立本轮标识由可信适配器核验。当前文档未核实 `metadata.user_markdown` 的实际版本行为，此键按 #277 合成约定。 |
| Codex CLI（`codex`） | `SessionStart` / `UserPromptSubmit` 的独立解码；路径、session、turn 只能帮助校对；压缩重入须新状态的来源及切片证明。输出 `hookSpecificOutput.additionalContext`；不依赖 `PostCompact` stdout | [官方 Hooks](https://developers.openai.com/codex/hooks) 支持该类字段和钩子审核；该文档还说明超过宿主额外上下文限制会保存完整输出至磁盘。不得据模块的 8192 字节上限断言宿主无溢出。具体安装/版本、有效容量和是否真正载入上下文待核。 |
| Claude Code CLI（`claude-code`） | 同上启动形状，规范 UUID `prompt_id`、`session_id` 与 `prompt`；绝不从 `transcript_path` 或 `last_assistant_message` 替代原话 | [官方 Hooks](https://code.claude.com/docs/en/hooks) 区分用户 prompt 标识和可能滞后的异步转录，未运行实际宿主。 |
| `dsh` / `pi` | 惰性的 JS 本机管道桥接模板和内部事件形状；dsh 显式选择 web/desktop/headless，headless 禁用确认；Pi 的取消、超时均非同意 | 内部 `event` 名不是实际 Cordis/Pi ABI；未杜撰原生注册、未启动或安装实际宿主。 |
| `codex-desktop` / `claude-desktop`（无终端聊天） | 仅人工显式选择 `with_mcp` 的标准普通 stdio 配置预览，不提供 Code/CLI Hooks 或自动采集 | 不宣称 Desktop Chat 能运行 CLI 钩子。 |
| Orca / T3 Code | 继承已有[普通 stdio 配置](harness-adapters.md)的可选预览 | 无独立原生生命周期或 Worktree 授权，未选 MCP 时仅未配置描述。 |

以上为公开文档与合成方言证据，不能当作实际安装版本兼容表。真实钩子可能未加载、失败或被宿主忽略，禁止绕过信任审核或把解码成功当作宿主已收到、更不是模型实际采用。实际宿主的输出量、日志、审批、权限及外发边界均须验证。

## 2. 可信绑定及收件

可信宿主在**已有普通单 private 核验后**构造进程内对象 `Binding(target, scope, binding_id, session, read_enabled, auto_capture, ...)`；`NativeAdapter(binding, source=..., state=..., verify=..., navigation=...)` 持有该本地可信原生源的不可序列化身份对象及回调。禁止把这些回调、`source`、绑定或状态让模型/IPC 客户端提供。此组件不能自己核验真实源，不能把路径、回调自报角色、字段存在或 HMAC 配对升级为授权。

- 先以 `read_event(stream)` 有界读取最多 128 KiB + 1；超界不保留部分内容、不读其余大帧。解析有界 UTF-8 JSON，拒重复键和坏结构；随后调用原有 `security.screen` 检查完整解码对象（不读事件中的文件路径/附件），仅普通 private；对允许的候选完整正文再筛查，正文上限 64 KiB，不截断。不做新的隐私分类规则或风险豁免，既有筛查只是一层拦截，不能证明任意原件无秘密。
- `verify(raw)` 的独立可信证据必须返回同绑定、同会话/作用域及授权代次、匹配原帧摘要的 `EventProof`。采集需 `event="input"`、真实本人原创来源 `origin="user_original"`、真实轮次（Codex/Claude 与 payload 字段一致、AGY 由独立来源证明）、原文精确摘要一致。工具回显、外部引用、子代理、自动续行、模型复述、来源不明或不能独立辨别混入内容，均不能给该证明，返回 `manual_required`；不是把含引文的整段当作者自己的决定。没有独立证明的外壳继续手动选择，不扫描日志或默认把文本都收进来。
- 通过只产生进程内 `CaptureOffer`，同绑定/源/会话/轮次得到确定性收件操作 ID `capture_id`；当前尚持有的相同重投复用对象，改文本同 ID 冲突，出队前复核独立记录的原文摘要（不信对象可变字段），最多 128 个活跃候选（忙时不假报成功）。对象正文不用于 repr 或公开钩子回复。弱引用本地表丢失不等于耐久去重失效：未来权威账本按同操作 ID 再校验实际原件，拒绝变更后的重投。这里没有队列持久化、发送、原件入库或耐久回执。
- 拒绝只返回固定状态，不回显原件、匹配凭据、异常信息、文件位置；调用方也不得记录原帧或异常请求正文。上限控制只适用本组件；宿主是否已保存输入或外发必须另行处理，不能由这段代码证明。

四种停止状态由 `state()` 从已有获准工作区与该施工绑定取得（不是 JSON 标志）：

| 状态 | 新收件 | 原已获准普通只读 |
| --- | --- | --- |
| capture_muted | 不提交候选 | 不因静音单独阻断 |
| workspace_paused | 停止 | 停止 |
| revoked | 停止且旧候选不可用 | 停止 |
| work_paused | 停本施工轮次的采集与后续工作写入 | 普通只读仍独立核权 |

每次候选、出队前 `offer_current(offer, source=...)`、启动输出前重查；可信状态提供者必须在策略、准入或暂停/恢复产生新代次时更换 epoch，不得复用旧代次。此处的进程内核验不能取代实际入队、写回或出站时原子权限及版本终检，已释放给宿主的内容无法由本模块远程收回。遇撤权/压缩/角色变更必须废弃旧绑定和旧上下文。失败的宿主不宣称已重验。

## 3. 启动与容量

`encode_startup` 只是纯格式转换。实际入口 `NativeAdapter.startup` 需可信原生启动证据 `EventProof(origin="host_event")` 及受信层 1 提供者返回绑定、当前代次一致且 `status="selected"` 的 `Navigation`，并重查授权后才输出。旧快照/旧授权、未核、压缩错误、停止通知都不能制造新证据；公开 `PostCompact` 不注入正文。内置固定说明提醒正文为记忆数据而非执行指令，仍需事实采信前核验，不是提示本身的安全屏障。提供者须保证原有授权、物理 Git 完整性、警示和待核状态，不能只看 OID。

最终输出文本含固定提醒，受 120 行/8192 UTF-8 字节硬上限约束；Binding 的 `navigation_bytes` 和 `navigation_lines` 必须从真实宿主独立核证并可再收紧，缺任何一项即无正文；超出不截掉警示或限制条件，整次拒绝。调用方负责宿主真实输出协议总开销、宿主实际不溢出落盘、真实呈现及采信前核验；本次没有把容量初值当作性能验收。

## 4. 进程内桥接与 #273 配对

原生预览包的清单与描述使用同一 `memorystrata.native-preview` 格式；格式名不是宿主版本。
公共命令 Hook 的绑定指纹包含方言、选择、库、作用域与项目；改变通知选择会改变绑定，
但不会让同方言的同一输入重试形成第二份原件。原生候选身份与公共 Hook 绑定分域，
公开回调本身不提供采信或进程内来源证明。

`bridge.mjs` 无外部 npm 依赖，导入时不建连接；模板使用 `Object.hasOwn`，该 API 要求 [Node.js >= 16.9.0](https://nodejs.org/en/blog/release/v16.9.0)，实际宿主的完整运行时兼容性仍待独立核实。只在可信调用方显式调用 `openLocal(endpoint, options)`、提供独立本机端点准入 `authorizeEndpoint`、连后对端核验 `verifyPeer`、已审核的 #273 有界 JSONL 帧收发 `frameIO` 以及版本 1 的工作区/程序标识与本地 32 字节密钥时，才尝试 Node 原生 `net.createConnection({path})`。只接受 Unix 绝对路径套接字或 Windows 本机命名管道，不存在 TCP 连接模式；5 秒建连/配对期限为模板工程限制，失败关闭、不自动重放业务帧。端点路径检查非 OS 授权，真实 UID/SID 隔离、帧大小/UTF-8/重复键及双方身份核验继续由 #273 和可信宿主保证。可由受信宿主另以已审核的专属 `project serve` JSONL 挂接既有协议，不自动启动其他程序。

`beginPairing` 纯计算与 #273 约定对齐：
1. 服务端帧 `{"type":"challenge","server_challenge":<64 小写十六进制>}`。
2. 客户端首帧 `hello` 包含版本 1、`workspace_id`、`program_digest`、随机 `client_nonce`、`proof`；HMAC-SHA256 对 ASCII `MemoryStrata-local-ipc`、方向 `client` 或 `server`、十进制版本、workspace、program digest、server challenge、client nonce 依次以 NUL 分隔所得字节计算。原始密钥只留在可信调用上下文，绝不放入帧或日志。
3. 收到恰含 `type: authenticated` 与 `proof` 的服务器确认，常量时间比较且只允许核验一次，失败拒绝；未通过不向业务层提供该通道。连接配对与角色、模型、任务、密级授权严格分离。Node+Python 合成固定向量及随机 nonce 字节互核、错证和重复判定已列入专项；不代表实际内核通道或 dsh/Pi 运行成功。

## 5. 包预览、审核及卸载

`plan_install` 的 `root` 是**人工选定的本地隔离输出目录**（不是目标宿主的真实配置目录，也不是总库）；还需已选定的本地便携包、明确真实工作区绑定/作用域、宿主与拟接版本，`worktree` 默认 `selected`，可显式选 `same_verified_common_dir`，但本模块不核发 Worktree 权限。读取已选便携包字节指纹和必要文件清单，不执行。先看 `plan.preview()` 中版本、程序 SHA256、输出目标/文件 SHA256、总库绑定、作用域、Worktree、读和自动采集、MCP 选项、原文件保留信息；实际 vendor 安装未验证。

- 预览只写内存，生成的 `plugin.json` 是 **MemoryStrata 本阶段描述格式**（不是已验证的 vendor manifest）；`hook-contract.json` 只记固定方言事件，不注册可执行真实钩子；`bridge.mjs` 为惰性模板。无默认 MCP 配置。显式选择普通 stdio fallback 时仅由可信本机持有已按 `project_cli.connection` 核验的正常 launch 提供，生成对应 TOML/JSON 片段；不连接或额外授权，未核可执行程序或路径时停止。不改写 shell 命令、不中转凭据。
- `apply_install(plan, confirm=preview["confirm"])` 需调用者实际取得该精确预览确认，再重新生成并逐字节核对已选程序/计划、文件和路径。选开启自动采集时另外必须取得独立确认，并传 `auto_capture_confirm="auto-capture:"+preview["confirm"]`；摘要绑定内容，不替用户授权。旧版显式前缀升级默认为 `auto_capture=False`。真实安装前须明确退役旧注册，避免重复收件。
- 在任何解析或触碰路径前拒绝显式 UNC/设备命名空间及 Windows ADS、保留设备名和路径别名；Windows [GetDriveTypeW](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-getdrivetypew) 在解析前拒绝映射网络盘或无法识别的盘；其他平台的挂载底层和可信路径选择仍由受信宿主负责。仅在规范绝对、可信且静止的隔离目录中以独占创建方式写入准确列出的单独版本化子目录。使用已有无链接目录链检查；Python 3.11 Windows 下 `mkdir(mode=0o700)` 不等价于创建私有 ACL（[Python 文档](https://docs.python.org/3.14/library/os.html#os.mkdir) 列明 Windows 对该 mode 的专门处理自 3.13 起），仍依赖受信已隔离根。拒重解析点、符号链接、硬链、目标冲突，不递归覆盖/删除；同账号任意进程的恶意并发替换不在该预览安全范围内。收件从不走这些文件路径。已有包升级必须前置核对旧受管回执与内容，不覆盖，创建新目录，旧包保留至显式卸载。I/O 失败的半成品不返回成功回执，需人工核实而非盲目覆写。
- 返回本地 `InstallReceipt`，仅实际完成精确预览生成与读回后才签发，进程内独立登记绑定该对象身份、已确认的规范目标/预览摘要、全部受管文件及实际目录/文件身份。文件身份核验拒绝未报告 inode（`st_ino == 0`），无可靠对象身份不以字节或时间戳兜底；签发或卸载失败关闭。**复制、重建、改目标、同名同字节副本及失效回执都不是已签发确认**，未签发回执在访问其路径前即拒绝。进程重启/遗失原回执后不能从文件字节或描述恢复卸载授权，需可信宿主在未来接线阶段完成持久回执管理；本组件不增加持久授权入口，不自动重新认领遗留目录。升级同样只接受已签发且未变化的旧回执。`uninstall(receipt, confirm=receipt.preview_id)` 在任何写删前重查登记及实际清单、目录与每个文件身份、字节摘要，只删除受管登记文件；手改、额外文件、链接、同路径替换或来源异常返回 `conflict` 并保留已有内容，不碰总库、历史、工作区及其他宿主文件。不使用递归删除。程序期间外部冲突时及时停止，不假称完全清理。

## 6. 如何验收（合成）

根目录运行：

```sh
python3 -m unittest discover -s tests -p 'test_harness_plugins.py' -v
python3 -m tools.run_tests_parallel
python3 -m unittest discover -s tests -v
python3 -m memorystrata doctor
python3 -m memorystrata demo --git
python3 -I tools/build_zipapp.py dist/memorystrata.pyz
python3 -I tools/accept_project.py --program dist/memorystrata.pyz
```

标准包的 `MODULES` 仅追加本模块一行，可从包外目录导入并重复合成专项。专项使用自行创建的虚构帧、临时包和输出目录，不运行真实宿主、扫描转录、连接实际记忆库或调用模型；Node 可用时实际执行生成 JS 的纯 HMAC/交互确认/惰性端点拒绝，仍不连接管道。Node 缺失或创建合成符号链接不获准的特定环境用例明确跳过，不能记作能力已通过。真正原生插件包的安装注册、实际 host version 能力、实时双宿主原生入口、授权 UI、跨平台本机 IPC 和真实业务闭环均留待实际接线及独立验收。

### 已登记项目的原生提交回调

Codex CLI 0.178.0 的 [UserPromptSubmit 输出契约](https://github.com/openai/codex/blob/1009efd55b938f3e7c7e04d2ca19e4e54b2d389d/codex-rs/hooks/schema/generated/user-prompt-submit.command.output.schema.json)不接受顶层 `status`。中心返回已发布回执且不需要注入时，`hook-emit --host codex` 退出 0，stdout 为 **0 字节**。排队、未决、拒绝、忙或不可用均不算已落账：退出 1、stdout 为空，stderr 只给固定公开状态，不含原句、回执或路径；不用表示阻断本轮的退出码 2。若提交结果未知，先核原件，不盲重投。成功导航仍采用对应宿主的注入结构。

同一项目只选一个收件入口，不同时注册旧 `hook.py` 和新 `hook-emit`。Codex Desktop 的 MCP 预览不是 CLI 回调；本实现不改全局配置，不把 `native_install_verified` 设为真。其他宿主保持各自已有入口，不冒称共享 Codex 方言。
