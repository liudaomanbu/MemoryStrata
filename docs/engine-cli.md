# 顶层规则、技能与主力宿主 CLI（Phase 5，#311 / #326）

本阶段接入统一底层记忆系统的普通本地**操作员**命令，不创建第二套事实源、访问准入、模型身份核验、宿主授权或后台服务。已有 `project`、`persona`、账本命令保持原有调用方式。源码树入口为 `python3 -m memorystrata`，便携程序入口为 `python3 -I /明确选定的绝对路径/memorystrata.pyz`。后文省略这段共同前缀。参数中的路径均由操作员显式选定，不自动发现真实宿主、默认用户目录、会话日志、凭据或配置。

原 #311 提供规则技能与插件隔离预览；#326 接线主力宿主与 #325 的唯一中心引擎，实际闭环必须使用两单组合的成品和已显式绑定的本机宿主。源码方言、隔离成品与真实宿主验收分别记录，不能因 CLI 接通就声称实际 GUI 已加载。参见[统一指导目录](guidance-sync.md)、[原生插件预览](native-plugins.md)、[预物化缓存](layer1-cache.md)、[中心引擎](local-engine.md)及 [Phase 5 架构](phase5-architecture.md)。

## 1. UTF-8 输出与阶段状态

每次已解析的业务命令输出一行规范 UTF-8 JSON（不受终端本地编码影响）。正常结果退出码为 0；受管名称冲突为 `{"status":"conflict"}`，非法输入为 `{"status":"invalid"}`，I/O 或平台不支持为 `{"status":"error"}`，明确未接线的阶段功能为 `{"status":"unavailable","reason":"固定原因"}`，退出码均为 1。命令行语法错误保持 argparse 的标准提示及非零退出码；不把业务失败变成成功空结果。业务失败不回显原件、异常文本或文件路径。该命令未提供宿主日志治理或远程信息保护保证；成功输出仅用于当前已选本地操作员场景。

输入正文通过 stdin（UTF-8，非 shell 求值、非自动路径读取），一次最多 1 MiB，既有指导组件继续核对每文件 64 KiB、文本格式、公共内容和资源清单。无自动截断或执行技能脚本。读出的技能/规则为单一权威指导树，不是记忆密级授权。未核实当前模型时，不会因为技能声明的 `satisfied_by` 对模型笼统过滤。

## 2. 技能和规则

`--home ABS_VAULT` 使用既有、归属明确的本地 vault 绝对目录；本命令不创建或信任任意路径指向的真实宿主。除 `init` 外，`--scope NAME` 选择已有作用域，省略为全局；初始化时可多次列出明确要初始化的作用域。

| 命令 | 当前行为 |
| --- | --- |
| `skill init --home ABS_VAULT [--scope NAME ...]` | 显式初始化或核对同一个 `guidance/` 权威目录。 |
| `skill add --home ABS_VAULT --name NAME [--scope NAME] [--kind procedure\|capability] [--satisfied-by MODEL ...] [--input-format text\|json]` | 从 stdin 增加完整的公共 SKILL.md；同一受管对象及清单相同返回 unchanged，普通同名异内容返回 conflict，不覆写。 |
| `skill list --home ABS_VAULT [--scope NAME]` | 只列指定范围的技能描述，结果键 `skills`。 |
| `skill remove --home ABS_VAULT --name NAME [--scope NAME]` | 显式删除一个准确的受管技能，交由原组件核对完整清单和删除已登记文件；不会递归删除其他文件。 |
| `skill map --home ABS_VAULT [--scope NAME] --mode plan` | 只输出候选入口 `entry`；不登记目标或修改宿主。此处的模型身份未知，不能用自报模型排除技能。 |
| `skill map --home ABS_VAULT [--scope NAME] --mode directory --target ABS_TARGET [--kind skills\|rules] --preview` | 只读核对选定作用域的完整静态候选闭包，不复制源件、不创建链接、不自动查找宿主目录。 |
| `skill map --home ABS_VAULT [--scope NAME] --mode antigravity --target ABS_TARGET/skills.json --preview` | 仅接受 `skills`，只读核对完整静态候选闭包，不修改 JSON。 |
| `skill unlink --home ABS_VAULT --target ABS_TARGET` | 只撤回本库对该目标登记且重验一致的链接或配置项，不删除权威指导树。 |
| `rule read --home ABS_VAULT [--scope NAME]` | 返回所选范围规则文本 `text`。 |
| `rule set --home ABS_VAULT [--scope NAME]` | 从 stdin 显式设定公共规则（同内容保持 unchanged）。 |
| `rule ref --home ABS_VAULT [--scope NAME] --host antigravity\|claude` | 返回 `reference` 字符串，只支持原有未歧义绝对 ASCII include 路径，不写真实宿主文件；其他合法目录名不因此被改名、截断或假装转义。 |

使用文本示例（虚构目录，需先替换为自己选定且已存在的合成隔离目录）：

```sh
python3 -m memorystrata skill init --home /ABS_VAULT --scope fixture-a
python3 -m memorystrata rule set --home /ABS_VAULT --scope fixture-a < synthetic-rule.md
python3 -m memorystrata rule read --home /ABS_VAULT --scope fixture-a
python3 -m memorystrata skill add --home /ABS_VAULT --name synthetic-guide < synthetic-skill.md
python3 -m memorystrata skill list --home /ABS_VAULT
python3 -m memorystrata skill map --home /ABS_VAULT --mode plan
```

`skill add --input-format json` 使用仅含两个字段的对象：`{"text":"完整 SKILL.md","resources":{"references/note.md":"合成说明"}}`。资源键不是文件读取路径；它是原技能清单内的逻辑相对名称，所有内容由 stdin 提供，再由既有安全校验接收。不能读取任意脚本/外部文档，也不执行任何脚本。

目标父目录须已存在且由操作者控制；目标位于总库之外且必须是显式绝对路径。静态候选只接受经过完整清单重验的 `procedure` 技能与规则，拒绝 `capability`、非受管条目及尚未接入完整执行授权的附属脚本；规则父目录也不能连带暴露这些内容。原通用 `--mode plan` 保持只读展示，未知模型不排除能力技能，这种展示不是静态启用。Antigravity 固定使用 `verified_model=None`，不接收模型自报。

例如，在已经初始化的合成总库与独立普通临时目录中，`skill map --home ABS_VAULT --mode antigravity --target ABS_FIXTURE/skills.json --preview` 返回本次候选的 `expected_closure` 及清单摘要，覆盖 vault、目标、模式、作用域、规则、全部 procedure 正文、元数据与受管资源。在同一作用域锁内重新核对该摘要；缺失、改变或越界内容均拒绝。**摘要是内容身份，不是授权**。在 #385/#381 真正的受控 `Sink-4 OwnerTurnReceipt` 签验及路线核实接入之前，两种静态映射实写入口都不会激活；即使带正确 `--expected-closure`，仍返回 `{"status":"unavailable","reason":"owner_receipt_not_wired","owner_receipt_verified":false,"host_load_verified":false}`，退出码 1。不存在合成路径名字或调用者参数绕过。

已经登记的静态映射保持精确 `unlink` 撤回；不删除权威源件，已有普通 JSON 的无关字段及用户项保留。任何作用域存在登记时，`add_skill / remove_skill / set_rule` 会改变其闭包的操作均拒绝；幂等无改动仍可成功。先准确撤回本作用域全部登记才能继续修改。该锁只管受管接口并发，不是防同帐号程序直接改磁盘的 OS 隔离；不从旧目录属主或映射记录推断新授权。未引入 #319 B 或完整 Q3 动态投影；真正激活与完整运行时防漂移待 #385/#381 对接及 #88 真机验收。便携包实际普通合成证据仅涵盖只读候选、拒绝实写及已有登记精确撤回；未验证物理链接、真实品牌加载或真实业务闭环。

## 3. 插件隔离预览

`plugin plan` 要求以下显式参数：

```sh
python3 -m memorystrata plugin plan --home /ABS_VAULT --root /ABS_PREVIEW --program /ABS_PROGRAM/memorystrata.pyz --host agy --host-version fixture-v1 --scope fixture-a --binding-id fixture-binding
```

`--root` 是与总库分离且已有的可信、静止隔离预览根，**不是实际宿主配置路径**。原组件读取指定 pyz 的字节、SHA256 与清单，不运行 pyz；返回 `preview`（规范输出目录、文件列表与摘要、`confirm` 等），仅生成内存中的描述和文件方案，零落盘。`--worktree selected\|same_verified_common_dir` 只是预览描述，不授权 Worktree；`--no-read`、`--legacy-prefix`、`--auto-capture` 均为明确的内容选择，自动采集默认关闭；`dsh` 需要显式 `--profile web\|desktop\|headless`。普通 CLI 不接受自报受信 launch 或任意命令；Desktop Chat 缺既有可信 stdio launch 时返回 `trusted_stdio_launch_required`。

`plugin install` 复用同一组显式参数，须另传刚确认的精确 `--confirm CONFIRM`；如开启自动采集，必须同时指定 `--auto-capture --confirm-auto-capture auto-capture:CONFIRM`。未开启自动采集则默认 false，不因旧版/升级描述静默开启。当前仅为 agy、codex、claude-code 主力 Hook 开放注册；其它宿主仍可普通预览但不能借此取得实际绑定。先由当前进程的原 `harness_plugins.apply_install` 重新核计划、程序、文件与独立确认，实际成功物化后才调用 #325 `register_binding`，并复核真实登记存在。成功响应 `status=installed`、`materialized=true`、`binding_registered=true`、`native_install_verified=false`、`receipt_lifetime=current_process_only`、`auto_capture` 及当前实际解释器的 `hook_command` 参数数组。最后一项是可供操作员明确选择的固定 Hook 命令（含 host、已验证 pyz、home、scope、binding-id），不是改写任何 vendor 全局配置或宣称宿主已经加载；实际原生版本注册必须按该版本自身已审正常机制另行验收。

若物化未完成则无成功响应；若原组件实际物化成功但登记或确认结果不明，返回非零的固定 `unavailable/binding_registration_unconfirmed`，注明 materialized=true、registration=unconfirmed，并保留现场。不宣称注册失败一定没有写入，不自动重试、不依据清单擅删或覆盖已建目录。

按 #319 选择 **A（当次进程真实签发）**，B 暂缓。原 `InstallReceipt` 依赖签发时同一进程中的真实对象身份及实际文件身份；install 不跨进程返回/持久化真实对象。可信进程内的原组件可保持原有实际已签发对象升级和退役机制，但独立短命 CLI 的 `plugin upgrade` 与 `plugin uninstall` 诚实返回非零 `{"status":"unavailable","reason":"in_process_receipt_required"}`，不读取/重建 `--receipt` 文件，不以注册记录、目录路径、确认摘要/字节清单冒充凭证，不擅自删除或跨进程恢复旧权限。

## 4. 中心引擎与固定绑定 Hook

中心引擎每个整库普通 private 仅一实例。操作员指定已有本机 vault 的绝对路径，所有实际启动、查询、停止与收件通过 #325 的真正服务；短命命令不独立签发 Client/Session，不修改权限。本单以已合入的 [#325 中心服务](engine-service.md) 固定契约为准；真实组合从进程内 Core/Client 到方言输出与正式层 3 收件使用合成数据核验，实际内核传输与品牌宿主 GUI 仍不以该验收代替。

| 命令 | 行为 |
| --- | --- |
| `engine start --home ABS_VAULT` | 连接或按需启动该库真实引擎，返回已核状态。 |
| `engine status --home ABS_VAULT` | 只检查现存引擎，不因查询启动新实例；仅固定状态和必要运行元数据（native_route_ready 表示已登记路由存在，不是实际宿主运行证据）。 |
| `engine stop --home ABS_VAULT` | 不启动未运行引擎；已受理停止返回 stopping，不等于已核退出。 |
| `engine mute\|unmute --home ABS_VAULT [--scope NAME]` | 对当前运行引擎控制新自动收件；没有 scope 指整库普通已绑定范围。不启动未运行引擎。静音后不补录已作废自动草稿，原已接纳原件遵原核心合同。 |

启动、状态查询及停止都是整库操作，不能把指定 scope 的停止默默当作整库停止。错误或未知状态输出固定原因并非零退出，不输出异常原文、真实接口路径、密钥或内部授权对象。

主力宿主已由所有者明确绑定、使用固定已注册的 Hook 命令时，入口为：

```sh
python3 -m memorystrata hook-emit --host agy --home /ABS_VAULT --binding-id fixture-binding --scope fixture-a
```

注册 ID、目标方言和可选作用域只能来自显式选择的命令参数，不接受 stdin 自报来选择授权。绑定的真正现行 Profile/Scope/源与 Client 由可信服务选择；命令的 host、scope 仅与登记核对，不能授予权限。先经服务组件的只读登记查询核实真实已登记的配置，不为不匹配配置唤醒引擎；实际 dispatch 再按原权威核验，查询本身不是授权。没有 home 和 binding-id 的旧 `hook-emit --host` 仍沿原失败闭合合同，不连接服务、不出正文、不收件。任何缺少完整绑定、未获准状态、服务不可用或超时均固定失败闭合，绝不自动复用旧原件/回执、创建新的低污点 Client 或直接读取预物化文件。旧显式标记收件 Hook 与新自动入口不得在同一事件双挂。

沿用最多 128 KiB + 1 的有界原生事件读取、原完整帧筛查及既有原始方言解析。不读取事件内的路径、附件文件或转录。已绑定的普通后续 AGY invocation 或原生忽略事件不请求服务、不入队。启动/有效压缩后启动请求真正服务的现行导航；只在服务确认 selected/navigation_only 时，按原 `encode_startup` 生成 AGY native camelCase `injectSteps` 或 Codex/Claude Code CLI 的 `hookSpecificOutput.additionalContext`，核对实际字节/行数及最后输出上限，不截断警示或限定词。仅自动收件而未允许读的绑定可确认 ready，不输出导航正文。压缩后旧会话退休、当前无新授予时固定 manual_required/compaction_revalidation_required，不自办重绑。导航为待核数据，采信前依旧走现行 `memory_read / memory_check`，既不签发也不透传 pin。只有当前获准的普通 private 启动导航可附独立 persona 元数据：固定 status/mounted/mode，仅 permission_required 可附 required_level（sensitive 或 restricted）；解析异常只允许 unverified/mounted=false，无 mode。CLI 只校验可选元数据的明确结构与状态一致性，不选择新作用域或密级，不将该元数据、个体舱身份、正文、路径或授权拼入任一厂商方言；mounted 不证明宿主加载或采用个体记忆。仅收件及压缩提醒无该独立元数据。Codex Desktop Chat 不冒充 Codex CLI Hook，实际宿主是否支持相应配置、版本/容量和真实加载须用真实隔离合成会话另验。

同一已登记绑定的普通只读/导航（服务的 read、在线导航、board）自然 TTL 到期且干净退役时，只由 #325 中心服务按真实旧对象退役、原权威签发路径、现行 owner/policy/scope 及单调污点重新取得独立 Client；不延长旧 token，也不携带旧 grant、pin、receipt、snapshot、批准或未提交队列。后台 tick 不自动重绑。压缩待复验、撤权、暂停、停机、拒绝、清理不明或缺少该受信退役标记不被 CLI 当成自然 TTL；服务返回固定 `{"status":"session_refresh_required"}` 或相应明确状态。CLI 原样保留这个固定状态（非零、不注入正文），不自行重接会话、不回退到缓存、不自动重试原请求。旧 pin 的 check 或 handoff/capture 写入必须遵现行显式重新连接/重验和授权，不能借自然 TTL 路径续接或重放；这不是宿主已完成重验的宣告。

PreInvocation(0)/UserPromptSubmit 在真正当前已登记源、完整原件及受信真实轮次下调用服务的 capture，原会话/停止状态及实际账本由服务序列化并验证。不凭回调自报作者、模型、任务、文本摘要猜测真实轮次；AGY 原生 PreInvocation(0) 没有可信每轮 ID 时诚实返回 manual_required / missing_native_turn_id；相同原文的两次真正发言不能用内容哈希合并，禁止恒用 0。输出只限 `received`（服务确认原权威实际发布）、`queued`（仅接纳）、`discarded`（作废的自动草稿）或其它有界固定状态，绝不把收到队列/超时当已入库或未写；不向 Hook 回显原件、内部真实 receipt、授权对象。没有当前合法同会话 Client 时，即便原缓存存在也不读取、不发送无授权离线正文；恢复后由服务按当前权威导航，旧待件未知不自动回放。

## 5. 验证边界

普通合成、源树与实际便携包外入口分别核验。根目录可运行本阶段专项：

```sh
python3 -m unittest discover -s tests -p test_engine_cli.py -v
python3 -m memorystrata doctor
python3 -m memorystrata demo --git
python3 -I tools/build_zipapp.py /ABS_OUTPUT/memorystrata.pyz
```

本机本单独立开发树允许普通隔离合成参数、纯方言、公共规则/技能、普通已登记 JSON 映射精确退役、A 当次真实隔离物化（默认关闭与独立确认）、预览和未绑定 Hook/跨短命退役固定状态；以已合入 #325 与本单组合，普通源/实包命令实际物化 A 与登记、真实中心进程内 dispatch 使用三方言正常导航、真实合成原件回执、当前普通个体舱状态和自然 TTL 干净退役后重新取得独立导航；AGY 缺稳定轮次诚实手动、压缩只有固定重验提醒、控制面静音/取消静音。此为项目实际代码与普通合成协议入口验证，仍须 #327 总装及实际内核传输、真实原生宿主 GUI/模型采用和正式 CI 独立列真实证据，已被明确拒绝的权限、IPC、物理等操作不重演或转移到 CI。不给真实宿主全局配置、私聊、模型和生产资料做隐式操作。
