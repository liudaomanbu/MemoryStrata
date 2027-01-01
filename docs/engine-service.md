# 本机单库中心服务 · #325

该模块为 #326 CLI 与 #327 联调提供独占中心运行时。用户显式绑定的同账号本机
日常宿主按 docs/isolation.md 可信路径处理，不叠床架屋；但传输配对不是 Scope/Profile
许可，裸回调自述不是原件来源或采信证明。Markdown + Git 原权威、原实际 Client/Broker、
采信前 memory_check、现行高敏显式隔离不得放宽。

## 单库、生命周期与锁序

- 读取可信 vault 的配置元数据后只接受现有单一 private 分区、全部 scope 路由它；
  高敏或混合库不进入新中心运行时。Workspace/Broker 及原安全、物理校验原样。
- 在既有可信 vault/runtime 内维护稳定启动锁、实例锁、登记锁。活跃记录只在本机
  受控目录中记录真实程序摘要、库 identity、实例代次与随机配对材料。POSIX 普通文件
  和目录检查沿原本机边界；Windows 已有私人 vault 的文件权限属于可信所有者的 OS
  边界，Python 0700 不是 Windows 私有 ACL 证明。实际内核安全仍由原 local_ipc
  提供，不能声称防御具有同用户任意文件权限的进程。配对材料不进入参数、响应或日志。
- 活跃记录 `engine-active.json` 使用 `memorystrata.engine`，登记表
  `engine-bindings.json` 使用 `memorystrata.engine-bindings`；这些是本地运行元数据，
  不是事实源。仅缺失的登记文件可视为未登记；不支持的格式或损坏的压缩标记显式拒读，
  不清空、不覆盖，并保留原件。格式标识不代替握手中受认证的协议版本。
- ensure_engine 仅明确 start=True 才启动同版后台进程。启动锁序列化按需启动者；
  唯一实例锁由服务整个生命周期持有；子进程有界等待该锁，启动父进程拉起
  自己的子进程后不再轮询争抢实例锁，只接受新实例记录并完成现有双向握手，
  不把先前残留记录认作新进程就绪。
  异版请求给旧实例写入其自己核定的实例/版本 drain 标记，等待旧实例平稳关闭，
  不假冒版本、不强杀、不直接删除未知端点；真正的端点检查清理由原 local_ipc 负责。
  超时/不明结束只报固定失败；仅重试业务入场前握手，不自动重发任何业务请求。
- 原 LocalServer 多 listener worker 只将有界已屏查的请求送到中心有界队列，唯一
  运行时 owner loop 串行 dispatch + tick，不由 listener 直接调用 Client。现有原权威
  锁序：registry.lock -> Core lock -> Workspace.broker.lock -> Broker lock。
  不携 transport guard 等待业务，不在后层反向等前层；登记改变和提交入场串行化。
  取消/期限入场前重查，已经进入原权威事务不能据 timeout 判断未执行或回滚。
- 空闲且无活动连接/核心绑定/写队列/待消化/未确认退役方按原 Core idle_ready
  平稳退出；shutdown 返回 stopping 后等待实际结束。真实传输关闭必须核实，清理
  失败保留 cleanup_unconfirmed，不能仅以线程/进程退出认定物理端点已清除。
  默认普通绑定不分配推理预算，不冒称所有待消化/人工核实事项已清空。
- 真正跨进程竞争、Windows/POSIX 原生端点、实际程序生命周期及外部宿主验收尚需
  合法真实验证，本阶段普通合成验证不等价于上述证据。

## 固定 Python / RPC 合同

ensure_engine(home, *, program=None, timeout=10, start=True) -> EngineClient。
start=False 只查已运行实例，不启动；status/stop/mute/unmute 用此模式。Client 支持
with、request(body, *, timeout=None)、close()。程序由实际运行 pyz 或当前同源程序
固定，禁止 event 自报选择。EngineUnavailable.code 为固定 offline/unavailable/
invalid/busy/timeout/program_mismatch/shutdown_unverified/cleanup_unconfirmed；
不泄漏原事件、局部路径、配对材料或异常堆栈。

可信 owner 安装/控制：register_binding(home, *, binding_id, host, scope,
read_enabled=True, auto_capture=False)；binding_registered(home, binding_id,
*, host=None, scope=None) -> bool；unregister_binding(home, binding_id)。
正常注册/注销返回 {"status":"ready"}；完全相同登记幂等、明确升级修改登记代次，
下次中央 dispatch/tick 退役旧会话，不删任何原件。登记非安装回执，不从 stdin
或模型调用自建，不把任意 JSON 认作已颁发回执，遵守 #319 方案 A。

| op | 参数及返回 |
|---|---|
| status | 无；ready、program_digest、vault_scope=private、观察到的 published_commit_oid 或 null、active_sessions、queue_depth、停止/消化/清理状态。仅 OID 元数据不构成事实证据。 |
| session_start / compact_start / capture | 固定安装命令选择事先已登记 binding、event 原生 JSON、day 当前日；host/scope 可选仅一致性核对。不选择新的 scope/profile。普通启动导航 selected/navigation_only/text/lines/bytes/truncated 与获准的独立 persona 元数据，或固定无法验证状态；capture 仅实际 received/receipt 或 queued/pending/denied/discarded 等诚实状态。启动不生成采信 pin。 |
| read / check / handoff / board | binding、同中心已有 session、request（原 Client SCHEMA 参数无 action）；host/scope 可选一致性核对。复用同一 Client；handoff 写须带原显式 expected_generation/previous，不降级；board 不开额外写口。 |
| control | action=mute_capture, scope 可空整库、muted bool；hold_workspace / shutdown；pause_task, scope/task/paused。实际完成 ready；shutdown 只 stopping，实际退役/异常另核。 |

原生来源按 AGY #325 窄裁与同账号受信基线：显式安装绑定已登记并由固定命令选定，
服务配对与登记再次一致，方进入受信本机路由；不从裸 stdin 自述决定 scope/profile/
binding/host 扩权。Codex / Claude Code 使用原生 session_id 和稳定 turn_id / UUID
prompt_id，由服务内部的受信路由构造进程内 EventProof，经既有 NativeAdapter 全帧、
完整原件、当前登记和实际合法 Client 再查后成为自动候选；不从任何 JSON 反序列化
证明。已登记普通原生 startup 可建立新的普通 Client；自动原件必须有当前
Client，写请求不能凭缺失/到期状态自动新建或恢复旧许可。
同账号受信安装是来源边界，不宣称可抵御该账号任意程序或已验真实宿主。AGY
PreInvocation(invocationNum==0) 缺跨轮可信唯一 turn ID，返回 manual_required /
missing_native_turn_id，不用相同文本摘要或恒定 ID 去重。
compact_start 先退休旧 Client，不返回旧导航/核验状态、不复用旧 pin 或授权；
只返固定无事实 navigation_only 重验提醒（read_enabled=False 无正文）。同登记内保存
有界本地原生会话身份摘要待复验标记，无原文、pin、许可、会话凭据；故进程空闲重启
或普通设置修改不误解除压缩退休。超过每绑定 16 个标记保守停止该绑定普通重开，
不遗忘旧标记；显式注销清除该登记及派生标记而不删除原件。真正 #305 已配对完成、
同 vault/current epoch 和可信新连接的重新绑定尚未建立，不以裸后续事件续发。
按需启动失败不回退未经同会话原权威检查的旧离线正文。

普通层1调用原完整 render_layer1/Broker 权威重验，保守外层格式预算115行7800
UTF-8 字节，原整体断路器不截警示/条件。未证 OID 同等于归档完整性，不宣称
D2 archive-free 热读优化；AGY 裁定本轮保留原权威校验，仅以长活中心 Client
节省重复进程冷启与 Workspace 构造。已合入的 #324 persona 先验密级元数据契约接入普通真实 Client 的获准启动导航：
以原登记并验证的当前 scope 和固定 private 上限调用原 resolve_persona，保持
Core → Workspace → Broker → persona 锁序；调用前后重验当前普通权限和原绑定
绝对寿命，不从回调、模型、绑定自报或响应内容选择 scope/密级。返回子对象 persona
仅含固定状态 status、布尔 mounted、合法 mode；permission_required 才附
required_level，无法获得可信元数据时只返回 unverified/mounted=false。
不返回 persona_id、谱系、舱正文、路径、pin 或授权，不把元数据拼入事实导航；
mounted 只是合法配置下的解析结果，不证明真实宿主加载正文或实际采用。
只收件 startup、普通 capture、压缩退休提醒及未获准导航不附 persona，绝不凭
解析结果扩大权限。端到端同一次可用闭环推进，不重复向用户询问已拍板路线。

## 长活正常只读与绝对 TTL

Core 保持每个绑定 300s 固定绝对寿命，到期实际清理原 Client、token、旧队列/
结果和原 Broker 会话；后台 tick 只负责退休，从不自动签发新会话。仅当先前实际
自然到期、在原 Core 及 Workspace/Broker 锁序下核实当前普通 private 既有会话
仍合法、无显式 refused/granted/退休或停止/任务暂停，并在实际成功清理后，才留
进程内一次性 `natural_ttl_clean_retired` 生命周期观察（owner_authority 的
identity/policy/scope epoch、原 taint、原 profile 仅用于一致性核对；不存原
Client/token/pin/正文/旧许可）。缺对象或异常/撤权并非自然到期证据，清理不明
也无此标记。

同一个事先登记来源的普通 read（无处理 budget）、只读 board、在线导航在实际
自然到期后，才消费该标记一次，核当前 vault identity、policy/context epoch、
登记/原 profile 不变和现行停止状态，然后经原 Client -> Workspace.issue ->
Broker.issue -> Core.bind 建新独立会话，仍逐请求原权威检查，taint 以 highest
保持单调。每个新绑定有自己的正常绝对TTL；不延长旧 token，不转移旧 grant、
pin、receipt、snapshot、批准或待件。旧 check / handoff / capture 绝不触发
自动续接，也不自动重放。未知、无标记、已压缩待复验、撤权/暂停/hold/停止、
已有显式拒绝、cleanup_unconfirmed 均不隐式续接，返回固定
session_refresh_required 或对应拒绝/停止状态。普通新当前读恢复后取得的是
新当前凭条，仍须按原 memory_check 告知采信。

最多保留128个进程内退休观察/未知标记；容量溢出保守停止无记录的隐式新开，
不丢旧信息假设它是新会话。正常空闲退出会失去进程内的生命周期观察，进程
重启后未知普通读固定 session_refresh_required，须真实已登记 startup 建
新正常会话；不靠写请求重活旧会话。真实 #305 压缩待复验标记独立保留，不以
普通 TTL 续接解开。

## 自动草稿与停止状态

LocalEngineCore.submit_capture(..., automatic=False) 默认保留旧明确人工选定输入。
真实自动 Hook 设置 automatic=True，不以复用外部 ID 偷换来源。capture_muted
新输入拒绝，同核心锁立即作废该绑定未提交 automatic 草稿并留固定 discarded，
tick 真正派发前重查；此前实际收到的原件/回执、旧手工已排队项保持不变，
取消静音不补交。真 received 只能由原正式 Client/Journal 发布返回，queued
不等于入账、批准或采信。自动草稿不另落盘、不日志回显。

scope/global 静音为可信登记控制面选择，可跨顺序重启；global unmute 明确全部。
work_paused 为当前引擎 task 施工调度信号而非正式任务转换；hold_workspace
为运行时局部约束，不冒称持久 owner 全局暂停。原 Workspace 配置变化、策略/
context epoch、失效会话及权限继续按原契约关闭和核验。新普通单 private
Client 从保守 private 水位开始，不能因空闲重开/进程重启而降为 public，
不恢复旧凭条、挂载或批准。普通导航与当前核验不因
capture_muted 阻断。

## 验收与证据边界

运行指定的普通 tests.test_engine_service、doctor、demo --git 和标准 pyz
构建/包外等价功能。普通定向合成覆盖明确登记与状态，同中心实际已获准 Client
普通导航与新当前 read/check、真实合成原件已接纳及手工排队保持、自动未提交
草稿静音丢弃且不自动补交、顺序重建控制面保留静音、合成登记后的正常 Codex/
Claude 原件、重复文本不同轮次独立记入、AGY 缺稳定轮次固定降级、普通压缩退休
及无事实导航提醒、普通控制流的有界启动等待与单次子进程异常退出（不启动
真实进程或物理传输），合成稳态时钟下正常自然退休、后台无续接、普通当前
read/board/在线导航获得新的独立 Client 且原对象确实中心退休、污点保持。旧
许可、物理、真实权限等曾拒绝测试不新执行或迁移，本轮对应拒绝分支静态核查。全部是新虚构数据，不证明真实来源，无真实
宿主、模型、个人数据。新普通获准启动同时覆盖真实新建合成 private 个体舱的
scoped/ready 与 owner 主动 off/unmounted 元数据，不传个体内容；高敏拒绝路径
依合入的 #324 原合同静态核查。真实内核传输/进程竞争/物理链路、历史拒绝的权限、路径/
凭据、伪造来源、竞态、旧代次和旧凭条未执行、未新增等价或迁往 CI。D2 OID-only 未实现；#305 真正重新授权、原生实际
来源/连续性及真实主力宿主完整矩阵仍须合法实证，未测不是 skip/pass。
保持既有正式 CI，不以普通局部绿替代完整合同。

### 一个绑定、一笔预算、一个已发布回执

项目原生收件是默认可独立使用的功能，不等于启用模型。只有在**独立普通 private 库**已按[后台处理器说明](worker.md)配置自己核实的本机 `digest` 角色、模型和固定端口，且项目绑定已明确允许自动收件时，操作者才可对该绑定授予一轮尝试数：

```sh
python3 -m memorystrata engine digest --home "$VAULT" --binding-id example --attempts 4
```

0 关闭；1–64 替换剩余额度。这个命令不启动服务/模型、不搜索端口。一次尝试针对一份已经接纳的原件，提议调用一次；只有模型确实返回空提议才最多再核对一次完整原文是否纯非决定。空列表、格式降级、过滤掉全部提议、日期不明、调用失败都不能独自结案。不开模型时原件保持待核，查询仍可能被该提问本身形成的积压挡住。正常 read 不能附带预算。原文中的条件与备选项保留在引文，不能拆出一个已获准的备选决定。独立确权及使用前的 `memory_check` 不变。

绑定登记中只留有界收件意向（按绑定计最多 64 件、整库 256 件）和剩余尝试数，不存正文，不作事实源；只在显式开启且尚有额度时记入本次绑定新提交的操作。Git 权威原件不存在、已经结算或归属不符时绝不替它重采。预算在调用前扣减，重启按同一回执核对。最终评估只有在正式账本查得该回执的精确评估事件与终态结果时才移除待办；已记录的语义不明确/格式降级不自动重试，仍保留账本待核状态；暂时性处理器不可用（实际 HTTP 收发的连接/超时/网络中断、标准库明确报告的传输未完、声明长度短读或 HTTP 408/429/5xx）如实记为固定原因的 degraded；声明长度不完整即使部分内容为合法 JSON 也不采纳。权限拒绝、其他协议错误和语义/内容错误不冒充暂时故障。仅前述暂时性故障保留原回执的无正文恢复标记，等待新显式预算（不是当前余量自动再试），即使重启也如此。恢复时再核权限、原件和未决原因；不删除第一次失败记录。尚未确认发布（包括 Broker 拒绝或待定）保留原持久待办；只在余量或新显式预算与活授权下重新评估，不重用旧草稿；额度耗尽时保留待核，重复提交或重启不会续费。已在开启前入账的原件不会因同轮重投被悄悄纳入新授权。

推理在一个后台执行线程内等待，收件、读取和核验仍由单一派发者处理。每次模型出站前重核授权与最终载荷；派发者在提交前重新核对绑定代次、暂停和静音、原件、同上下文邻件及字段目录。静音丢弃未提交的自动草稿、保留已接纳原件；解除静音不回填，剩余额度只用于后续新收件。登记撤销、停用和代次失效不采信旧结果。未知时点、部分提议与处理器故障留待核；普通非决定只有实际完整输入评估与明确非决定回执均成立才结算。

此处是脱敏合成协议替身验收，不代表真实模型中文提取准确率、真实宿主原生回调或业务投产。实际 Windows 宿主单例仍归 #88；桌面与 CLI 证据不混用。
