# 同密级多作用域：可信宿主的只读入口

用于一个本地工作区、一个已签发的会话，在当前项目之外**显式**选取已获准的参考作用域。只拼接层一的导航和警示；同名记忆不会覆盖或合并，查正文时必须指定来源。不会按名称自动发现工作区、发起授权、调用模型、安装宿主或写入账本。

**接入状态：** 这是便携程序中面向可信本地宿主的 Python 接口，**不是已发布的 MCP 工具或现用宿主接线**。普通 `project mcp`、`start`、`refresh`、`read`、`check` 与写入接口不变。未实测实际宿主、真实资料或系统级隔离。涉及 `access.py`，合入与实际接线均须用户明确批准。

## 调用顺序

假设可信宿主已经持有原来的 `client`（本例主作用域是 `unit`，其已签发的 Profile 包含 `unit`、`reference`，两者均为私有）。**复用同一个会话**，不为每个范围创建新会话，不重置污点。仅用合成数据试运行：

```python
from memorystrata.context import mount_start, mount_read, mount_check, mount_refresh

day = "2032-01-05"
start = mount_start(client, ["unit", "reference"], day, lines=8, budget=4096)
if start["status"] == "selected":
    snapshot = start["snapshot"]
    result = mount_read(client, snapshot, "reference", "channel", day)
    if result["status"] == "ready":
        # 在使用前重新检查，并保留 result["scope"]，不要覆盖主项目的同名值。
        if mount_check(client, snapshot, result["pin"], day)["status"] == "ready":
            confirmed = (result["scope"], result["value"])
    # 下次重用层一导航前也要重新检查。非 ready 即丢弃旧导航，从头加载。
    still_current = mount_refresh(client, snapshot, day)["status"] == "ready"
```

### 选择与预算

首项必须是当前主作用域。列表不得为空或重复，最多 32 项；每项都须获当前会话和现行策略许可，并与主作用域默认密级相同。选择不增加授权、密级上限或写入范围。先检查全部作用域，再取账本；拒绝不回显作用域、缺失字段、数量或所需密级。已有的较高污点不可用于较低挂载。若命题还依赖其他密级，既不展示旧低密值，也不把高密名称列作路标。指定名字未得到可见记录时不区分“没有”和“不可读”。

层一只返回注明 `scope` 的路标、当前争议/待核提示及至多三项活跃任务，不直接返回事实正文、原件或交接正文。争议与待核标记优先且不静默删减；预算不足返回 `budget_exceeded`。其次按任务紧迫性和作用域顺序选取任务，再按显式固定路标、作用域顺序和名称选取导航。行数计入多行字段，字节数是完整规范 JSON 的 UTF-8 长度；可选项取不全时标记 `truncated`。规则、技能与单任务精确交接继续使用原核心接口，不混作跨作用域事实。

### 失效与限制

挂载只保存在签发它的会话内。授权/拒绝变更、撤权、任一成员被轮换或策略停用后，旧挂载不能继续使用。任一已发布引用变更、所展示任务的交接变更或查询日期不一致时，须重新启动；发现发布或交接变更后该旧快照不再复活。每会话最多 64 个快照、每快照最多 64 个核验回执，早期句柄可能被回收。挂载回执不能当普通 `check` 的回执，也不能交换快照或会话。遇到 `pending`、`disputed`、`denied` 或其他非 `ready` 状态都不得用旧值行动。

使用既有可信 Broker 核对完整发布是内部一致性要求，并不把其他密级的文件、索引或主题名交给宿主；数据只存在原 Git 账本，没有为低权限会话创建替代现状。操作系统帐号与文件系统、网络隔离仍依赖[原有安全边界](access.md)。本次没有外发、授权、写操作或自动跨密级升级入口。
