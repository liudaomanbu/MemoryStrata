# Worktree 作用域定位与施工轮次边界（Phase 5 Wave 1）

关联 #275、#269、#196；对应蓝图第三章资产三分法与 §9.9。Worktree
只回答「哪个项目作用域」，而不回答「哪个施工轮次」，更不能回答「有权读写什么」。
本模块是受信本机安装器和未来中心引擎的底座接口，不是模型工具、CLI 新命令、
宿主插件自动安装器或权限发行器。未通过授权的任何会话不得因定位成功自启收件、
注入正文、获取新密级或写回断点。

## 明示的本机绑定选择

- `bind(workspace, scope, cwd, app_root=…, git_executable=…,
  local_environment=…)`：所有者安装/预览时调用。必须由受信宿主确认
  当前运行在核实的本机环境，传入真实观察到的绝对目录、本机已核验 Git
  可执行文件和应用目录；不可由模型自报、仓库配置或传输参数决定。
  `local_environment` 默认关闭。结果是不可变 `WorktreeBinding` 或
  `None`，不写配置、不生成权限。Wave 2 安装器只在受控总库区持久化
  所有者明确选定的绑定记录，不在项目代码目录内落地或读取自报绑定。
- 默认 `exact_tree`，只识别安装时所选具体工作树及它的普通子目录，
  同仓的另一个 worktree 不会触发。只有所有者显式选择
  `same_repo_worktrees=True` 才识别同一已核实 Git 公共目录下当前有效
  的本机标准 worktree；识别成功仍不等于任何会话已获许可。
- `locate` 返回受信宿主内部 `ProjectLocation` 或 `None`。调用方必须在
  连接及重验时实际检查，既有连接重验必须传上次核实的 `prior`；
  不可以把新的定位当旧会话续权。保留原安装树、公共 Git 目录、总库、
  应用和 Git 可执行文件的路径与物理标识作为连续性边界。锚点搬迁、替换、
  Git 登记丢失或任何不可核实的目录变化立即失效，须重新核实而非自动改绑。
  次级 Worktree 的旧位置被移动/删除立即不可用；即使 Git 合法更新了登记，
  新位置也不能继承原 `prior`，只可由显式同仓模式作为**新的**位置识别，
  不继承任何会话、任务、授权。现阶段不自动持久保存每一棵后来出现的次级树
  的租约，不能宣称禁止所有已经被 Git 正常重新登记的新位置。
- `navigation` 为空白会话返回无正文和无路径的 `navigation_only`
  标记（未绑定/不可核验只返回 `denied`），不猜选最近、第一条、分支同名
  或目录同名的任务。合法的后续路标内容仍须由既有授权接口获取。
  `Stop`、退出、删除 Worktree 只是宿主或目录生命周期，不结案、
  不关闭父事务、不删除工作记忆。

## 核验细节与限制

路径逐层检查、`realpath(strict=True)`、物理目录身份及不重叠祖先链三者配合：
总库、应用与工作树/公共 Git 目录严格物理分离。拒绝 UNC、设备或网络位置、
符号链接/Windows 重解析点、非规范路径、未知文件系统、不可用身份；
Linux 使用进程视角内核 mountinfo，允许明确已知的本地文件系统类型并保守拒绝
子目录挂载别名；macOS 以 `getfsstat(MNT_NOWAIT)` 的内核卷信息及
`MNT_LOCAL` 为准；Windows 以实际卷路径和 `GetDriveTypeW` 检查固定/
RAM 卷，拒绝网络映射及未核验卷。上述是操作系统报告的本地卷属性，
并非设备远程身份认证、存储介质来源或恶意同账号进程防护。
安装器必须提供独立的可信本机环境判断；无法提供即保持关闭。
参考 [Apple 网络卷核验](https://developer.apple.com/library/archive/qa/nw09/_index.html)、
[Windows GetDriveTypeW](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-getdrivetypew)
与 [GetVolumePathNameW](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-getvolumepathnamew)。

只识别普通 Git 主工作树或有经核验的标准管理目录/双向登记指针的 linked
worktree。通过真正的 Git `rev-parse --path-format=absolute` 查询工作树根、
Git 管理目录和 `--git-common-dir`，与物理观察和绑定公共目录交叉校验；
同时验证 `git worktree list --porcelain -z` 的准确当前根登记，不接受
缺失或可剪除条目。无论是否 opt-in 皆不接受任意的外部 `.git` 指向。
Git 版本须支持上述命令和 NUL porcelain 格式，否则失败关闭。固定参数数组、
可信绝对 Git 可执行文件、无 shell、超时、清理 Git 上下文环境变量；不跟随
间接配置或身份不明的 Git 管理路径。失败结果不泄露目录、错误输出、分支或
其他仓库信息。更换 Git、应用目录或已安装锚点需重新预览绑定。
本机路径检查是某次定位的核验，不是目录持久锁或权限代替品。操作期间
重新核对路径身份；在下一次真实读写前仍需执行现有权威授权及撤权检查。
最终插件/中心引擎接线和真实三平台宿主验收另属 Wave 2。

## 施工代次保护与受保护接棒

五元组 `(vault_identity, scope, level, task_id, generation)` 区分单次施工，
另有 `previous_version` 断点版本。它们是定位和并发预期，而非许可。
`HandoffExpectation` 只显式表达该结构。依据 #275 的所有者方案 A 裁定，
在**原** `Workspace.handoff` 内新增显式 `expected_generation`；沿用原
跨进程文件锁和 Broker 锁、已授权活会话检查、任务读取、断点版本比较及原有
原子替换和结案清理，不复制第二写入口，不另造锁。

- 从可信本地、已授权活会话对明确任务调用原 `Workspace.handoff`，
  显式 `expected_generation=None`、不传 `content` 或 `previous`，是对
  当前代次的只读获取，绝不写入。无断点时返回
  `{"status": "absent", "generation": ..., "version": None}`，
  不返回五字段正文；该授权元数据按现有读取污点规则处理。已存在断点时，
  仍按原授权规则返回该当前代次的 `ready` 断点（含 generation/version、
  五字段及 #301 的设备信息），而非仅返回元数据。
- 后续带真实 `expected_generation` 的显式读写必须同时提交 `previous`
  （明确无断点时为 `None`）；在原事务同一临界区中，先确认授权与
  任务非终态，再比较当前代次及断点版本。代次或版本不符抛出原有
  `Stale`，不返回旧正文，不写入新断点；仅正常授权且两者匹配
  才继续原读写语义。
- 旧调用仍兼容未传代次的版本式读写，包括原无断点响应
  `{"status": "absent"}` 与原污点行为，不能冒充已保护的代次交接；
  未声明代次的协议调用不会自动获得显式代次校验。#306 的外层协议阶段
  使原已授权 Client / MCP / JSONL 能显式透传 `expected_generation`：
  省略与 JSON null 不等同；显式首次获取必须省略 content 和 previous，
  后续传真实代次并明示已观察的版本或确认无断点的 null。Client 的
  Stale/Invalid 仍沿既有 denied 包络，不可降级成省略代次的重试。
  这不是 Worktree 定位或新许可；可信宿主生命周期接线尚未完成。

- 同一普通外层的短命 `project handoff` 仍严格限定单普通分区与非受保护
  profile。用 `--acquire-generation` 只读获取，不能同时传 write、代次或
  previous 选项；已观察当前代次后显式 `--expected-generation GEN`，
  必须二选一明确给出 `--previous VERSION` 或确认无断点的 `--previous-none`
  （实际传 JSON null），可以只读或配合 `--write`。单独 previous-none
  拒绝，不依据省略自动猜版本。三新选项都省略时原 CLI 行为原样。
  详见 [project-api](project-api.md)，不将此普通协议声称为 Worktree
  位置核验或受保护跨树门卫接线。

`guarded_handoff`（#425）供可信本机宿主调用：要求真实的
`WorktreeBinding`、不可变 `HandoffExpectation`，且其总库身份、
作用域与绑定一致、分区和任务合法、代次非空并明示断点版本（确认无断点
时为 `None`）。先执行 `locate`；续接必须核对上次位置 `prior`。
位置不是许可，随后只调用一次已有的 `Workspace.handoff`，显式透传
代次及版本，在原权威事务的两个锁内核实实际会话、任务、代次和版本。
门卫不提供首次代次获取模式；代次来源必须是已有授权的明确任务读取，
绝不猜测、降级或在失败后自动刷新代次重试。

传入 `content=None` 是受代次和版本保护的只读，允许当前无断点时
返回 `absent`；读写冲突返回 `stale`，非法预期、首次定位失败、
未经授权或任务已终止返回 `denied`。原事务成功后还须重新核对最初
定位及会话授权，才释放返回内容；失败不给正文或任务元数据。Git
定位发生在原工作区事务锁之外，不持该锁调用外部 Git。位置核验不是
持久的文件系统锁，也不能阻止两个观察时点之间的短暂变化。
写入调用中异常（除明确的写前版本冲突）、成功后无法重新核实位置
或权限，均返回 `unconfirmed`，不是确定未写的 `denied`；调用方
须先恢复合法的定位与明确授权，再按原事务核验结果，禁止自动重放旧写。

空白导航仍不加载任何任务；Stop、次级工作树删除不自动结案长期事务。
本单仅接通本机模块与已有核心事务，尚未接入宿主生命周期、自动
选取任务或新增 CLI/MCP 入口；真实跨宿主端到端验收归 #88。

## 验收证据

`tests/test_worktree_bind.py` 每次创建独立合成 vault、真实临时 Git
仓库及 linked Worktree，核对默认/显式模式、外部仓和无登记拒绝、
环境变量清理、路径移动/删除/链接变化、续接位置不同、当前 workspace
重验、两件独立任务与空白导航互不串台、门卫明确使用原带代次的只读入口。对原事务另实测正常任务结案重开、
旧代次首写及旧断点版本拒绝、两独立授权工作区实例同版本并发更新只成功一个，
以及独立任务和旧调用兼容。另从标准 zipapp 在隔离应用目录内用独立 Python
导入实际包模块、执行受保护原事务的正常读写。
#425 另以独立合成普通 Git 仓库与新合成库，通过源码及真实便携包
调用门卫，覆盖明确预期的无断点读取、写入与读回、旧版本与重开后
旧代次拒绝、错误预期与错误续接、失效会话，以及模拟定位结果变化、
撤权和写成后丢失回执的返回边界；不把模拟位置结果当成真实物理
变化或权限系统试验。
真实外部宿主、真实生产目录、远端卷、跨平台 OS 权限和 UI 均未被当地合成
测试冒充验收；Windows/macOS 实际 CI 及 Wave 2 联调仍需核实。
