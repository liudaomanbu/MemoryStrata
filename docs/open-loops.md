# Open Loop：七态、待证锚点与施工轮次

长期事务是持久层 2 的一条主线；每一轮施工的五字段工作记忆是短期断点。它们引用同一套权威账本，但使用不同任务 ID。完成或放弃一轮时，既有工作区清理该轮断点，不会替长期事务提交新的状态。重启该轮也不会恢复已清理的断点。

## 七态与审计链

| 状态 | 含义 |
| --- | --- |
| `exploring` | 构想、尚待评估。 |
| `planned` | 已决定、未开始。 |
| `active` | 正在推进。 |
| `awaiting_evidence` | 等待明确证据，必须有预先指定的字段。 |
| `paused` | 暂停、可恢复，不是终态。 |
| `completed` | 经确认且原账本验收条件全部满足。 |
| `dropped` | 明确放弃并保留理由。 |

不要求走遍每态：`planned → awaiting_evidence`、`exploring → dropped` 均可，推进、等待和暂停也可按情况互转。终态保持可查，只能用 `reopen=True` 显式重开到非终态；会保留旧终态的回执。完成单个步骤、拉到一份待审报告或一次文本搜索命中均不能关闭长期事务。

- `LoopRef` 显式限定作用域、密级和任务。`prepare_transition` 在已知权威版本和上次任务回执上组装**原有** owner `submit` 请求；`OwnerProjection` 由受信控制面在取数时绑定这个分区。函数不发布、不确认或授予账号权限。真正提交仅走既有经授权的人工控制面，仍由其锁定版本、检查采信证据及同密级，拒绝过期/越权请求。既有工作区和 CLI/MCP 没有新增入口。
- `phase_intervals` 从同一已授权版本的原回执重放，按回执顺序给出半开区间；每一态的 `from` 和 `end_before` 指向真实回执及原记录时间，同秒不补造时刻。最后一态保持开放，重启时才由下一回执闭合终态。旧数据里同态更新只追加该态回执，不制造新阶段或伪历史。

## 待证锚点

`suggest_report_link` 只从现有作用域绑定的 `Client` 读取允许当前会话查看的等待项，再由可信调用方按 `LoopRef` 供给已批准的版本化标准；无权项不查询，范围或状态不一致不能附着。它按**标的、批次、类别、采样日期窗口、未齐字段、单位**精确筛候选，并在返回前重查原有授权视图。多候选只报 `ambiguous`；分页报告的页未核全或标准不可用只报 `pending`，不会按文本相似度抢占证据。

唯一结果是包含作用域、密级、任务和字段的 `suggested` 线索，不含原件正文、路径或数值，不替代实际原件、采信核验、终审或任务提交。证据齐全只使事务可以进入确认；不会自动结案。提醒和采集继续交给外围工具。

## 验证边界

使用全新合成 Git 工作区，经真实 owner 操作和受限 `Client` 测七态跳转、显式重启、旧回执链在新 Git 账本重放、未核证据/过期版本/越权拒绝和多候选拒绝。单次断点清理后，同分区长期事务仍未结束。`MODULES` 只增加 `loops`；不改存储、现有权限、桌面或宿主入口。没有读写真实业务数据，不代表任何真实宿主或用户环境已经启用。

## 施工轮次：关联、跨会话续接与结案

在**原有受信 owner 控制面**中，先建立长期事务，再为每轮选用新的施工任务 ID。以下仅为合成示例；`workspace` 是现有 owner 工作区，不是会话传入的参数：

```python
from memorystrata.loops import LoopRef
from memorystrata.operator import operate
from memorystrata.tasks import prepare_round_start, prepare_round_finish

parent = LoopRef("fixture", "private", "prototype")
plan = prepare_round_start(workspace, parent, "round-one", goal="检查合成件尺寸")
operate(workspace, plan["scope"], plan["request"])  # 用原有 owner 权限提交
```

另一个获准会话可用既有 `handoff` 或 `start(task_mode="exact")` 对同一施工任务续接五字段断点。长期事务与施工轮次是两个任务；打开施工轮次不向长期事务写事件。施工开工回执的理由明列父事务 ID 和代次；其事件 ID 由作用域、密级、父事务 ID/代次以及施工 ID 确定。联动核对回执身份，不解析目标或理由中的自由文本，也不会自动认领旧任务、跨密级或跨重开代次绑定。

```python
plan = prepare_round_finish(
    workspace, parent, "round-one", event="round-one-closed",
    phase="completed", confirm=True, reason="本轮合成检查结束",
    conclusion="治具复核已完成；外部校准记录尚未返回。",  # 无需沉淀则省略
)
operate(workspace, plan["scope"], plan["request"])
```

- **不沉淀**：省略 `conclusion`，只结案本轮并清理本轮断点。中止用 `phase="dropped"` 并注明理由，不传 `confirm=True`；暂停继续用旧任务操作，保留断点。
- **按需沉淀**：只有明确给出的阶段结论才进入父事务的同态回执，并记下施工任务与结案回执。不会拷贝断点或临时日志，不把结论当成缺失证据，不代表父事务已完成。在同一次原子提交中完成两项；本轮验收未满足或版本过期，两项均不生效，断点仍在。成功后重放同一提交不会重复沉淀。
- **等待与终态**：处于 `awaiting_evidence` 的父事务仍用原匹配条件寻找缺项；阶段结论不能替代原件与核验。父事务已终结时只能单独清理施工轮次；父事务或施工轮次已显式重开时，不允许给新代次补写旧结论，旧轮次如需单独清理仍用既有 owner 任务操作。
- 以上是 owner 侧组装原有 `submit` 的 Python 接口，不新增 CLI/MCP 指令、账本字段或后台进程。真实宿主、标准 GUI 和真实业务需另行验收。
