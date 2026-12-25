# 层 1 动态导航与可丢弃快照（P5-3）

[#274](https://github.com/liudaomanbu/MemoryStrata/issues/274) 是 [#269](https://github.com/liudaomanbu/MemoryStrata/issues/269) Wave 1 的独立本机组件，服务后续宿主中立开场接线。不新增 CLI、MCP、JSONL 方法，不改变现有 `context.startup`、Broker、写入或权限策略。真实中心引擎、宿主原生注入、用户终端安装与实时话题触发不在本组件验收内。

## 调用边界

仅可信本地宿主使用已存在且当前仍获准的普通单 `public` 或单 `private` 分区 Client。下面是新合成工作区的示例；应用必须由自己的受信宿主实际构造 Client，而非凭模型输入建立身份。

```python
from memorystrata.layer1_cache import Budget, render_layer1, materialize_layer1, read_layer1_cache

spec = Budget(max_lines=120, max_bytes=8192, max_tasks=3, hint_lines=2)
options = dict(budget=spec, parent_tasks=("macro-example",), hint_anchors=("example.color",))
view = render_layer1(client, "2032-01-10", **options)
saved = materialize_layer1(client, "2032-01-10", **options)
loaded = read_layer1_cache(client, "2032-01-10", **options)
```

- `effective_day` 是宿主本次明确选择的有效日；日切换使旧包失配。宿主负责真实当地日期，不由缓存推断、迁移或指定历史日期为当前值。
- 只在已授权普通单分区构造和回送。混级、受保护密级、保护级 profile、较高污点、撤权、暂停、策略或上下文代次失效、隔离或不完整工作区拒绝；原高密/混级仍走其既有入口和门禁。
- `parent_tasks` 是可信宿主明确登记的宏观父事务 ID 集合，不是待模型决定的任意任务列表。以同一已核账本重验同域真实阶段，排除已知施工轮次（已有确定性 `round-...` 事件身份）、终态和暂停；无法独立确认的角色不自动猜测。传空集合不自动把所有 task 解释为父事务。
- `hint_anchors` 是经可信宿主明确选定的候选主题集合；实际候选仍由现行授权、主题匹配、有效时间、来源归属与 owner-only 筛选核定，不直接把新候选值或原件暴露到开场。只返回“主题待核”路标，明确仅对话自然触及主题时顺口核实。零配额、疲劳退避时不输出候选线索；未给主题时不主动猜测。
- 所有成功导航具有 `navigation_only: True`，无 `pin`、无会话快照句柄、无授权授予或读侧写账本能力。每次用事实必须重新走获准 `memory_read` / `memory_check`。导航中的文本均为待核数据，不是操作指令。

## 四重容量契约

预算计算的是宿主将来注入的完整 `text`，**不是**外围 JSON 响应的序列化开销或某厂商 Token 数。默认 120 行 / 8192 个 UTF-8 字节同时限制；返回实际 `lines` 与 `bytes`。固定说明也计入预算。每条内容作为一行标签加完整 JSON 记录，换行和文本边界被转义，保留原值、时间区间及已经存在于值中的限定条件（既有 `book.qualified` 校验其同时出现在引用和值中；本组件不对原文重新抽取或推测缺漏）。

1. 必须容纳全部已知争议/待核警示和可见 Pinned 项；如果新原件待核遮蔽已知争议，继续明确警示而不附旧答案。任一必备项或完整集合超限，返回 `budget_exceeded`，无残缺文本，无截断后的限定或警示。
2. 宏观父事务按 `awaiting_evidence > active > planned`，最多1–3个；不读 `work/*.json`，不加载施工断点5字段。整条装填，无法容纳者省略。
3. 普通现行正式状态按同一授权分区内 `attention.py` 已有显式半衰期与拥挤度策略排序；采用/明确提及才形成独立唤醒，检索或注入不冒充采用。无配置保持确定性顺序，未知热度不填零。候选线索在末尾最多2行，不含候选值、原件、回执、分数或阈值。所有可选行只整条加入。

## 预物化文件为什么不是权威或授权

文件由可信 workspace 内不可由请求指定的 `cache/layer1-<摘要>.json` 路径生成。沿用现行临时文件＋文件 fsync＋原子 replace 协议，但不直接采用可被重新解析的绝对路径完成缓存 IO。缓存目录删除可从已绑定的普通 workspace 按同一真实发布、同一预算和选择确定性重建。链接/重解析点、非普通文件、硬链接、过长/不一致字节均拒绝，不跟随任意外部路径。

目录身份须先验证并绑定，直到读取、临时文件写入、原子换入、物理来源与实时授权终检完成：
- Unix 使用现有无跟随目录链打开原语，从已核 workspace 句柄打开缓存子目录，后续缓存文件 stat/open、阶段文件创建、replace、清理均使用绑定目录的 `dir_fd`；比较设备/文件身份，且开始读写正文前复核当前文件与目录身份。普通目录失配后不继续正文 IO，不回放任何旧内容，临时文件仅在原绑定目录按原文件身份回收。即便外部进程恰好在一次操作发出后移动 Unix 目录，已绑定操作仍仅针对原目录对象，绝不会切换到替换该路径的另一个目录；检测失配则返回 stale。这里不是冻结 Unix 命名空间的承诺。
- Windows 复用现有规则技能文件安全原语，持有逐层核验、无 DELETE 共享的目录句柄（普通目录重命名与删除不能改绑路径），并在读写正文前以文件实际句柄复核最终路径及对象身份；无法获得/验证该绑定则失败关闭，不回退到无绑定路径 IO。

以上是普通本机缓存路径的绑定与失配拒绝，不承诺 OS 沙箱、防御有足够权限直接读取/改写本机账本的同用户无隔离进程，或独立的真实 Windows/macOS 宿主验收。

头部明确记录 vault_identity、scope、allowed_levels、published_oids、policy_id、context_epoch、recovery_floors、effective_day、budget_spec、可信选择与 profile 摘要、真实归档字节摘要、文本 SHA256。快照内容和头没有认证来源，永远不能创建授权；SHA256 仅用于损坏检测。

每次构造/存储/读取都通过活 Client 及原 `Workspace.scope_active`、`Broker._live/_access`，在既有 workspace 和 Broker 锁内执行真实 `_snapshot(proof=...)`，再次核实际 `_revalidate_request`、当前策略与恢复水位。Git 由现行 Git 桥接自行验证 ref，包括 loose/packed refs；只比较 OID 并不足以证明原件或发布对象仍存在可读。读缓存时重新渲染完整规范文本和全部头，**必须逐字节等于当前文件**并在回包前完成既有物理源和授权终检；返回独立新生成的文本，不直接回放文件提供的正文。回送前执行原 `screen` 与污点升级口径，不重置旧污点。实际动态或缓存导航交付（正文、主题、标题、行数、字节数等任何内容派生信息）在回送前单调升级污点；预算不足这一明确受已核内容影响的状态也保守升级。无正文的 `miss` / `stale` / `denied` / `pending` 不重置已有污点。

按 #274 [总控污点生命周期裁定](https://github.com/liudaomanbu/MemoryStrata/issues/274#issuecomment-8038004411) 与蓝图 §8.2 / §8.4，`materialize_layer1` 在既有活会话、授权、原归档物理字节和规范文件终检全部通过后，成功仅返回固定的 `{"status": "stored", "navigation_only": True}`（不含正文、标题、主题、计数、字节数、内容摘要或路径等任何内容派生字段）。这一不投递内容的固定成功响应保持调用前既有污点，已提升的污点绝不降低；不将这一例外用于任何实际内容或内容派生返回。`read_layer1_cache` 当合法文件缺失时为 `miss`，任何失配、源不可读、撤权、状态变更、完整性异常都为 `stale`，不含旧内容。缓存不可用时允许由可信宿主在当前授权下重新渲染，否则失败关闭，不通过更弱的入口重用旧值。缓存仅加速候选机制的后续评估，不是当前无 Broker 休眠 OID-only 快速读取；当前同契约实测尚未证明保守命中加速，本轮不宣称 F1–F4 的速度。比较性能必须同数据、同输出、同授权和同物理校验条件，实测独立报告。

与 #301 的逻辑设备身份保持一致：缓存命名空间包含完整有效 profile 的摘要（含逻辑 `device_id` 与 `harness`），并与 vault、scope、level 一起区分。普通备份恢复保留 vault 身份并生成新本机节点；如果当前有效 profile 因新设备而变化，原命名空间的旧缓存即使仍存在，也不参与当前请求。当前合法文件缺失时严格返回无正文 `{"status":"miss","navigation_only":true}`，旧文件不被更改或迁移；当前授权下重物化新命名空间才可读回新投影。受信 owner 已显式为普通 profile 配置同一合法逻辑设备 ID、且有效 profile 摘要确实保持不变的情况下，恢复后的同命名空间旧快照仍须严格返回无正文 `{"status":"stale","navigation_only":true}`，再根据当前授权、恢复水位及真实归档重物化。该普通合成恢复回归覆盖真实恢复组合变化（`recovery_floors` 与策略/发布变化），不把结果归因于单独隔离的水位变更；不篡改 `node.json`、不沿用旧会话、授权或污点、不缩小摘要、不搜索旧命名空间。

## 复验

```sh
python3 -m unittest discover -s tests -p test_layer1_cache.py -v
python3 -m tools.run_tests_parallel
python3 -m unittest discover -s tests -v
python3 -m memorystrata doctor
python3 -m memorystrata demo --git
python3 -I tools/build_zipapp.py dist/memorystrata.pyz
python3 -I tools/accept_project.py --program dist/memorystrata.pyz
```

仅新合成临时 Git 账本；专项实际构造受权 Client、原件和确权、施工轮次、候选、真实归档缺失、日切、策略轮换、上下文轮换、撤权、隔离、备份恢复下界、缓存损坏与删除重建、普通合成目录身份变化（绑定之前不打开文件；Unix 绑定后仅针对原对象且检测失配后不打开正文流，Windows 普通重命名受目录句柄约束）、固定 store-only 回执与实际正文交付的污点生命周期、已知内容影响的预算状态保守升级、独立包外可信 Python 组件调用。可选链接能力若系统不支持须明确分列。源码、真实便携包合成、正式 CI、真实品牌宿主、真实模型回合、GUI 与真实业务分别取证；本轮无模型调用、外发或真实资料，不把合成试验当实际部署。
