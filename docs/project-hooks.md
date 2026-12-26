# 可选：宿主钩子的提醒、标记收件与压缩重验

这个选项只面向**低风险、可信的本机项目**。不想把输入交给钩子，就不要启用；[普通 MCP](project-api.md) 独立可用。不会自动修改宿主设置。

## 先理解边界

- 接入宿主后，宿主会把每次提交事件（包括普通提示）送给这段本地处理器。处理器只把以 `记忆：`（中文冒号）或 `memory: `（英文冒号加一个空格）开头的提示正文作为原件送入账本。**整条提示除该前缀以外均会被收件**。标记只用于选择收件；它不批准正式采信，也不表示同意执行提示里的任何业务操作。
- 代码不会读取事件中的会话文件路径、历史文件、工具返回或环境令牌。未标记提示不入账。宿主仍有自己的模型、输入和日志规则；钩子既不是隐私过滤器，也不能阻止宿主向模型提交内容。不要用真实密钥、高密信息或其他人未授权的内容。
- 工作目录必须是显式选择的那个项目根，路径不同的子目录、关联工作树、另一台机器都不视为同一个现场。另开根会话重新授权，不给子代理转让。路径与工作区绑定用于防止误接，不代替系统鉴权。同一用户的程序仍可能绕过应用层。更换工作区或移动应用需重新生成配置。
- 新会话、恢复、清空和压缩等开始事件只添加**固定的校验提示**，不把历史原文或用户内容提升为宿主指令。实际读写仍调用 MCP。缺少所需标识时拒绝收件，不读取历史来猜测。钩子未触发、超时、配置被覆盖或模型不遵循提示，都不能算已记录或已校验。

## Codex 公开命令钩子：安装和验证

1. 先在独立的合成工程按 [MCP 指南](project-api.md) 配置并确认工具能实际读写。在放有可信便携包的目录执行（Windows 把 `python3` 换成 `py -3`），最后一个参数是你明确选择的、已存在的项目绝对路径：

   ```sh
   python3 -I memorystrata.pyz project connect --home "$HOME/strata-test" --scope example --format hooks --root "/absolute/path/to/trial-project"
   ```

2. 检查打印的命令和路径。只在当前项目本地，按 [Codex 官方 Hooks 文档](https://developers.openai.com/codex/hooks) 合并到 `.codex/hooks.json`。 Codex 发现配置不等于会运行。使用相应客户端的钩子审核界面（CLI 中是 `/hooks`），只审核并信任你核对过的那两条项目命令；修改定义后重新审核。不要关闭整个信任检查。勿覆盖已有钩子、不要重复注册、不要提交本机配置、不要用全局配置。若只需启动提醒，**仅保留 SessionStart**，不配 UserPromptSubmit。宿主未支持、拒绝本地命令或路径不适配时使用普通 MCP，不要为试验放宽可信范围。
3. 从项目根发起新会话，确认运行记录中出现启动事件、随后实际发生 `memory_start` 调用。主动压缩或恢复后，再查一次。不要仅凭模型口头保证判断工具是否生效。
4. 若启用了收件，用无敏感内容的独立测试库，先发一条普通提示，再只发一条 `记忆：remember 2020-04-01 packaging: local`。核查控制台 4 的原件或控制台 1 的候选，只应出现选中的材料。重发不等于技术重试：新轮次是新收件，同一次事件重复投递才复用回执。一次收件不会自行赋予可信度。
5. 已由钩子收件时，使用获准客户端的 `memory_pending`、`memory_assess` 处理**同一回执**，或者由操作员核实。不要再次 `memory_capture` 或 `memory_suggest`。也可用[单行处理器](worker.md)，与客户端二选一。确认后另开会话，实际调用 `memory_read` 和 `memory_check`。失败或没有工具时按待核处理。
6. 停用：在控制台选 8，确认暂停。移除仅本次添加的钩子和服务配置，停止手动启动的 worker，重开会话核查。保留独立账本及最新备份，不要删除历史来撤销一条判断。

仓库用合成事件在真实子进程中检验生成命令和回执，也让支持该路径的实际 Codex 宿主发现两条尚未信任的项目钩子。后者不批准或执行钩子、不调用模型，与真实宿主在会话中实际触发或模型主动选工具的试验分开。

## 宿主中立事件与薄适配器

| 事件 | 公开命令钩子 | 持有可信原生流的宿主 |
| --- | --- | --- |
| 启动 | 注入固定重验说明，不授予权限。 | 按正常工作区授权建立新连接；重新装载已授权切片、任务和警示。 |
| 用户输入 | 明确标记、根会话和稳定输入 ID 齐备才收件；同一输入重投按同一回执处理，不批准采信。 | 不因生命周期消息选中、授权或执行提示里的命令。 |
| 轮次结束 | 只归一化已支持的公开通知，不影响账本、作用域代次或授权。 | 只结算已匹配的本轮压缩；失败或中断都不会复活旧权限。 |
| 压缩提醒 | 只有提示语，不携带已认证的压缩来源或操作标识。 | 提醒不是开始／结束事件，不能操作代次。 |
| 可信压缩开始／完成 | **不支持**；公开钩子或 MCP 值不能晋升可信事件。 | 开始时退役原作用域代次；配对完成后仍需显式重新授权，不自动续权。 |

`LifecycleEvent` 只表示归一化的数据形状，不代表身份。`TrustedLifecycle` 由本地适配进程绑定一个已验证的顺序事件流、上下文、工作区和作用域；来源绑定保留在该进程中，不从回调字段、MCP 参数、可序列化值或录制内容推断。适配层无法独立验证事件来源和组合唯一标识时，不启用受保护压缩。

- **Codex 公开钩子**：支持上述原有 START／标记收件；`SessionStart(source=compact)` 仅提示重验，不撤销权限。默认 `project connect --format hooks` 仍生成这两条 Codex 命令。
- **Claude Code 公开钩子**：宿主适配器可从本机命令配置显式使用 `template(..., dialect="claude-code")`。方言绑定在受审命令里，不由回调正文选择。按 [Claude Code 官方 Hooks 参考](https://code.claude.com/docs/en/hooks#common-input-fields) 使用 `session_id` 与 `prompt_id`，后者只标识用户输入、不是压缩操作。旧版本事件缺有效的 prompt UUID 时，不接受标记收件；不会翻查会话记录来补 ID。`Stop`、`PreCompact`／`PostCompact` 可识别，但不产生上下文输出、不操作授权。配对唯一标识与来源未实测，**不支持受保护的 Claude Code 压缩**。旧程序接口仍可用；新模板的选择方式如下，不自动写入任何 Claude Code 配置。
- **其他宿主或缺钩子的客户端**：继续用标准 MCP；明确只验证可用的入口。不要把普通启动提醒、简化重放或缺少唯一操作 ID 的公开通知当受保护压缩的验收结果。

## Codex App Server 与可信压缩

- 现有 `memorystrata.compaction.TrustedCompaction` API 保留。它只映射自有 Codex App Server 的实时 stdout 中与绑定线程相符的 `item/started(contextCompaction)`、配对完成与轮次结束；不接收转发文本、公开回调、MCP 或历史内容。组合标识由本机已验证的上下文、轮次及操作组成。
- 接到可信开始时轮换已绑定的作用域代次。旧连接、该作用域未消费批准、快照和读凭据立即失效，其他作用域不受影响。重复不触发二次撤销。乱序、缺失标识或者无法继续核实来源时关闭受保护路径，不对新授权补做迟到撤销；无法保存更多去重/已终止轮次记录时也要求从新的可信上下文开始。
- 宿主每次应先消费可信事件，再检查 `safe_to_dispatch()`。匹配终止后才能用 `rebind` 接上独立新授权。匹配的失败／中断可以终结等待但不能复活旧授权；成功结束却没有配对完成事件时停用此绑定。发现事件流丢失、损坏或来源异常时停用受保护路径，从新的可信线程开始，而不是直接构造一个事件假装连续。
- 代次只更新本地 `current.json`，不写原件、批准项、Git 账本、审查状态或蓝图，不替代系统层隔离或外发检查。

合成测试验证标准事件转换、公开命令绑定、受限收件、不误撤销新授权及现有 Codex 行为，不是标准桌面或者 Claude Code 实际触发证明，也不证明跨宿主业务交接。

## Claude Code：只打印所选公开事件模板

为避免改动现有 Codex `--format hooks` 的默认输出，新入口是同一便携包内的 `hook.claude_template`。它沿用普通私有工作区和已审核程序的 `project connect` 检查，必须显式给出独立项目根目录；不会查找宿主安装、转录、用户配置或执行安装操作。下例须自行替换为已审核的便携包、专用合成工作区和项目根目录；只在支持相应钩子的 Claude Code 版本中使用：

```sh
python3 -I -c 'import json,sys; from pathlib import Path; app,home,root=map(Path,sys.argv[1:4]); sys.path.insert(0,str(app.resolve(strict=True))); from memorystrata.hook import claude_template; print(json.dumps(claude_template(home,sys.argv[4],app,root,selection=sys.argv[5]),ensure_ascii=False,indent=2))' "/path/to/memorystrata.pyz" "/path/to/trial-vault" "/path/to/trial-project" sample startup
```

| 选择 | 收到什么 |
| --- | --- |
| `startup`（默认） | 只注册 `SessionStart`，压缩后也只提示重验；即使把标记提示投到这条命令，也不会收件。 |
| `selected` | 额外注册 `UserPromptSubmit`；只有明确前缀、有效的根会话和 prompt UUID 才收件。 |
| `startup-notices` / `selected-notices` | 在对应选择上额外注册 `Stop`、`StopFailure`、`Interrupt`、`PreCompact`、`PostCompact`。这些公开通知不写账本、不变更授权、不读取正文或转录文件，不是受保护的压缩事件。 |

事件选择写入本地审核的命令绑定，不信回调自报的方言或事件范围；在两种允许收件的选择间切换，重投同一 prompt 仍只产生一个回执。注意：注册公开钩子意味着对应事件的 JSON 会送到本地处理器，不能认为宿主根本不会传入这些字段；通知只做有限事件归一化。默认无需注册完成/压缩通知。按 [Claude Code 钩子参考](https://code.claude.com/docs/en/hooks) 核对本机版本所支持的事件后，才由本人选择是否将所需条目合并到受信项目的本地配置。绝不要覆盖已有设置或关闭审核。

本次只验证标准便携包、真实子进程中的合成事件和协议接口；**没有测试实际 Claude Code 的配置加载、宿主触发、模型选工或真实业务数据**。T3 Code/Orca 在本项仅有普通 stdio 配置，不对它们臆造钩子或原生压缩能力。

## 其他宿主怎样复用同一契约

**只有公开通知或普通 MCP 时**，不要搭建受保护流。若宿主确有启动提示回调，适配代码把实际事件转换为 `LifecycleEvent`，由 `memorystrata.hook.public_start_hint(event)` 取得固定启动／重验提示，再包装成宿主支持的输出。它不接收工作区、不回显输入，也不代表已经重验；没有对应提示时返回 `None`。既有 Codex、Claude Code 命令钩子的方言、根目录与事件选择检查保持不变。对 Antigravity、T3 Code、Orca 等未核实原生生命周期来源的宿主，标准 MCP 仍可独立使用，不据此宣称自动撤销。

**宿主确实拥有并验证了实时、有序的原生事件流时**，本地受信适配代码可使用 `memorystrata.compaction.OwnedLifecycleAdapter`。为该接收器单独创建不序列化的 `source = object()`，绑定已授权工作区、作用域、原生上下文及本地函数 `decode(record, bound_context)`。接收器以 `observe(record, source=source)` 投递记录。事件形状不能替代来源核实；不要接收客户端提供的解码器、绑定对象或授权信息。

- 解码器从真实、有文档且已核实的宿主字段映射上下文、轮次及操作 ID；不得从绑定值补造记录缺失的标识。只对已知无关的通知返回 `None`；遇到来源连续性缺口或相关通知无法解码，停止分派。来自其他上下文或来源的记录不能代替当前流。
- 开始、完成与轮次结束共用既有 `TrustedLifecycle`。流的拥有者在每次分派前检查 `safe_to_dispatch()`；配对结束后仍要独立核实授权，用新连接的工作区 `rebind`，并按快照、任务和警示重新核对上下文。解码失败后不可用原绑定继续或重绑；停用该流，从独立核实的全新上下文接入。这不是自动授权。
- 本仓库的 Codex App Server 兼容入口使用上述通道；另一个解码器仅为测试虚构的协议，用于验证不依赖某个厂商的事件布局。此项没有连接真实外部宿主、验证 GUI 或运行业务数据。

## Phase 5 会话级压缩授权与事件配对（本机受信构造端）

同一作用域可以同时有多个逻辑对话。现有 `TrustedLifecycle`、`OwnedLifecycleAdapter` 与 `TrustedCompaction` 仍采用原工作区代次轮换，不改变原入口。新增 `memorystrata.compaction.SessionCompactionRegistry` 是单个受信总库运行时的会话级协调器，**既不签发授权，也不添加任何 MCP 工具或公开 Hook 命令**。

1. 受信宿主在真正确认实时、有序的独占原生流后，为单个总库运行时创建一个 registry，并为每个逻辑会话独立签发、在任何业务分派前交给它一个原有 `Client`（不共享 `Session`）。由已核接收器保管进程内 `source = object()`，调用 `bind_context(client, context_id, source=source, dialect=...)`；方言只能由受信构造端选择。受信端不可从用户 payload、历史转录、录制重放、模型工具参数生成来源或借新 registry 对原逻辑会话清空历史。初始及重绑的连接须未先分派；无读句柄等仅为本地防误接检查，不是签发来源或所有历史均未使用的证明。
2. 接收器必须核实真实归属与连续性，再依序调用 guard 的 `observe(record, source=source, sequence=...)`。从 1 开始的连续整数是接收器本地投递计数，不是厂商新增字段或来源证明；稳定成功终止时才由受信接收器另行给出 `settled=True`。重复实际事件仍有新的投递序号，配对标识幂等；序号缺口、错域、相关事件无法解码或接收器发现原生流丢失（`stop(source=source)`）均停用原绑定。已知无关通知才可忽略。每次受控业务只走 guard 的 `call(request, source=source)`，先核 `safe_to_dispatch()` 再使用原 `Client.call`；绝不把内部 Client 裸露给其他分派器、把 guard 变成模型控制接口或当作系统级安全边界。单一逻辑会话自己的分派与事件接收按序处理，不声称取消已在运行的外部工作。
3. 首个已匹配可信开始在原 Broker 锁内记下实际 `Session.taint`，调用现有 `Broker.revoke(session)`：仅退役这个独占 Session 的连接、读凭条、启动快照、未消费精确外发批准、受保护挂载及直接读缓存；共享可重建校验缓存可被清理，不触碰同域另一个 Session 的授权。既有工作区 `rotate_context(scope)`、全局暂停／撤权仍优先，旧绑定不因为载入最新工作区而复活；每次分派仍使用原核验。退役只作用于进程内已有 Broker，不写新的 scope 代次、账本或权限，不改变既有核验与外发门禁。
4. 真正配对完成且确认本轮稳定成功后，仍不自动恢复业务。只有原受信接收器能以 `rebind_context(new_client, source=source)` 接回宿主独立签发的新独占 Client；同一 vault、scope、原 policy 和当前 scope epoch 均须未变。用 `security.highest(prior_taint_floor, new_client.session.taint)` 写入真实新会话的单调下界，独立模型／环境准入仍必须能承载该水位；不转移旧授权、拒绝记录、批准或凭条，不给新 Client 授权。随后按**已获准**快照、规则版本、任务和警示重验上下文。重复事件不再次开启代次，失败、未完成配对、未完成重绑而进入新轮或接收器断流均停止。容量有上限，不能通过丢掉旧记录继续复用原逻辑对话。

### 三类受控方言：转换器不是宿主来源认证

- Codex 旧入口不变；单会话专有流的转换器保留实际线程、轮次、操作标识，不从绑定值补造缺字段；发现实际通知中的线程错域不能用多路流的“忽略其他线程”逻辑继续。
- dsh 按[官方压缩事件类型](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b/packages/compaction/compaction/src/types.ts)与[会话事件契约](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b/docs/subsystems/session.md)转换。受控 Cordis 接收器应从**实际已验证的活 Session 对象**携带真实会话标识及原生事件；编号 `turn` 与 `compactionId` 配对，失败的 `compaction/end` 不视为成功；旧 seed/重放即使字段相同也不可信。当前不接受缺编号的独立手工压缩 `turn: null` 作为可重绑事件。编号 `turn/end` 仅表示该轮事件，不能据此证明全会话空闲、原生存储刷新或其他自动工作已结算；须另有接收器独立核实稳定终态。
- Pi 的[官方 JSON 事件](https://github.com/earendil-works/pi/blob/b4e3aa90/packages/coding-agent/docs/json.md)没有通用压缩操作配对 ID；受控扩展／自有 RPC 接收器必须先可靠关联其独占的实际会话、运行与压缩操作，再给出内部信封，并确认 `compaction_end` 携带真实匹配的完整成功结果，而非构造一个结果。按[官方 CompactionResult](https://github.com/earendil-works/pi/blob/b4e3aa90/packages/coding-agent/src/core/compaction/compaction.ts)核验必填 `summary / firstKeptEntryId / tokensBefore`、存在时的估算 token 数及实际结束标识，空对象不是完成证明。不保存摘要；形状检查也不替代来源核实。原始 RPC 字段不能自行取得可信身份；`agent_end` 仍可能有后续工作，须按[官方 RPC 生命周期](https://github.com/earendil-works/pi/blob/b4e3aa90/packages/coding-agent/docs/rpc.md)观察 `agent_settled` 并独立核实结果与重试已结算，方可交付稳定终态。失败、取消或缺结果的压缩不能恢复授权。

上述方言按受信接收器合同验证，未连接外部真实宿主、执行真实 IPC 或自动配置插件。普通合成试验仅使用新建虚构私有总库和正常 Client 业务读取、配对、同域另一连接保留和重新授权继承；不等同于已完成旧凭条、精确批准、保护挂载、底层权限／竞态等全部专项验收。实际原生端的来源验证与独占接收器总装仍待实现／验收。原 `#145` 的标准 GUI、真实宿主原生压缩和业务接棒验收仍未覆盖，不能以本组件合成通过代替。
