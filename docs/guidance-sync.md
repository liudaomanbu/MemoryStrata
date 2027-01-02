# 规则与技能的统一权威源和零拷贝映射

本模块承接 [#272](https://github.com/liudaomanbu/MemoryStrata/issues/272)，依照 [总控裁定](https://github.com/liudaomanbu/MemoryStrata/issues/272#issuecomment-8036365642) 实现显式、本机、可信所有者的 Python 底座。**不是模型工具，不是授权系统，不是宿主安装器，不开启真实采集或执行技能。** 当前普通操作员 CLI 可只读预览静态映射及精确撤回已有登记；[#424](https://github.com/liudaomanbu/MemoryStrata/issues/424) 的真实静态激活仍待 `#385/#381` 所有者凭条接线，不能把旧底座的物理链接合成证据视为本阶段的新建或真实宿主验收。

## 真实目录，而不是第二份规则副本

在操作者明确指定的、已有的本机总库真实目录中，初始化如下结构（示意使用虚构作用域）：

~~~text
guidance/
  manifest.json
  mappings.json
  .guidance-lock
  global/
    manifest.json
    AGENTS.md
    skills/
      example/
        SKILL.md
        manifest.json
        references/
        scripts/
  scopes/
    example-scope/
      manifest.json
      AGENTS.md
      skills/
~~~

范围标记及技能清单为受控管理元数据。单个技能的 `manifest.json` 记录 `procedure` / `capability`、适用的 `satisfied_by` 模型标识及文件摘要；没有密级字段。权限仍由既有核心控制面决定。相同名字在 global 与 scope 各自独立，不自动混写。技能文件、规则、资源和元数据写入前均须为有界 UTF-8（无 BOM、无 NUL）且通过既有公开级筛查；技能复用原受限 frontmatter 解析器，不执行 YAML 或文件中的脚本、不展开引用。资源可以作为普通文本保存于单层 `references/` 或 `scripts/`，读侧适配只读当前正文明确引用的 Markdown/文本资料，不执行或返回脚本。

以下是**可信操作者 Python API**参数约定，不是让外壳自行访问的命令。所有 `vault` 参数都是显式指定的 **总库根**（绝对、真实、已有、受当前用户控制）；`init_guidance` 返回其 `guidance/` 路径。

| 操作 | 契约 |
| --- | --- |
| `init_guidance(vault, scopes=())` | 建立唯一源、默认优先级规则与管理标记，已有已登记源可追加 scope；拒绝接管未登记目录。 |
| `add_skill(vault, name, text, scope=None, kind="procedure", satisfied_by=None, resources=None)` | 先检查全部文字、frontmatter 名称/描述、分类和资源选择器；同名同内容幂等，差异返回冲突。资源字典以如 `references/note.md` 的相对名和文字内容传入，不从未知本机文件路径拷贝。 |
| `list_skills(vault, scope=None)` | 可信所有者核对该范围真实技能清单和内容摘要；未知目录、链接、私有内容或不一致清单不被自动接管。 |
| `remove_skill(vault, name, scope=None)` | 仅移除登记、内容与文件集合重新核对一致的技能；先撤去入口，再移除已核对文件和空目录。陌生文件或被手动修改的技能需先由操作者核对，不递归清理未知内容。 |
| `set_rule(vault, text, scope=None)` / `read_rule(vault, scope=None)` | 在同一权威真实文件中更新/读取规则，写入为原子替换；拒绝非普通文件、硬链接、不安全文字或并发可见修改。 |

未向已有目录擅自写入。初始化中断、技能发布中断或目录有未登记变化时可能保留可见的不完整管理目录；后续操作失败关闭，不以自动递归删除或接管修复它。由可信操作者核对实际状态再处理。所有正常操作在本模块的同一管理锁下串行化，技能入口在资料和清单完成后发布。原规则原子替换不会破坏目录映射，未使用单文件硬链接。

## 逐步披露兼容边界

`CanonicalGuidance(vault, scope=None)` 是 v4 布局的只读适配。其 `rules()`、`summaries(reserved=(), verified_model=None)`、`load(key, verified_model=None, resource=None)` 复用已有有限解析、公开级筛查和真实目录/文件核验；过滤前仅查对应的管理元数据，未通过筛查的选中正文不返回，引用也须来自当前正文。读侧失败保守返回空/None，**不是事实无记录或权限已授予**。

现行 `skills_open.OpenGuidance` 默认从工作区映射根读取 `dot_agents`（`.agents/skills/`），亦支持显式配置 `layout="canonical"`（`skills/`）且两套布局不自动混读互搜，但它不会自动直读本模块总库内的 `guidance/.../skills/`。本模块不改该旧类、不增源端链接、不复制第二份源，也不使用私有链接绕过读侧检查；中心引擎或随后明确授权的窄单须选择真实受控布局的接线入口（不据此宣称中心引擎或真实宿主已接通多档模型动态投影）。

## 下游映射和冲突

### 目录扫描型宿主

`plan_static_mapping(vault, target, scope=None, mode="directory", kind="skills")`（对应 `skill map --mode directory --target ABS_TARGET --preview`）只读核对显式绝对目标、已有的受控目标父目录及总库作用域，返回候选文件清单的确定性 `expected_closure` 摘要，覆盖 vault、目标、模式、kind、scope、规则及全部受管 procedure 正文、元数据与资源。静态根拒绝 `capability`、未受管内容及未接入完整执行授权的附属脚本。不自动探测宿主、创建目标父目录、物化 Unix 符号链接或 Windows 目录联接，也不复制降级副本。摘要不是授权。

`map_directory(vault, target, scope=None, kind="skills", expected_closure=None)` 只预核创建候选：缺失或不一致的闭包摘要拒绝，即使正确也因 `#385/#381` 的真实 `local_bound` `OwnerTurnReceipt` 控制面尚未接线而抛出 `OwnerReceiptNotWired`（CLI 返回 `owner_receipt_not_wired`，`owner_receipt_verified: false`、`host_load_verified: false`，退出码 1）。可复制摘要、目录属主或本机预览均不代授权。`kind="rules"` 的候选为单一 scope 规则目录（含 `AGENTS.md`、技能及元数据）；同样拒绝不合规子项，不映射全库。支持 @ 引入的宿主仍可用 `rule_reference(vault, scope=None, host="antigravity")` 渲染 `@[MemoryStrata](path)` 或 `host="claude"` 的 `@path` 片段，供后来经授权的安装流程写入。这两种无引号模板尚无已独立验证的完整路径转义约定，仅接受以 `/` 分隔的绝对路径 ASCII 字母、数字、点、下划线和连字符段（Windows 可带普通盘符，如 `C:/...`）；空白、中文及 `#`、`%`、反斜杠等其他合法文件名字符均在渲染时拒绝，不静默截断、转义或改名。此文本引入限制不改变真实权威目录的合法路径；不擅改已有规则文件。

### 声明式配置型宿主

`plan_skill_entry(vault, scope=None, verified_model=None)`（CLI `skill map --mode plan`）只给配置项 `{"path": "...", "exclude": [...]}`，不登记或激活。`plan_static_mapping(vault, target, scope=None, mode="antigravity", kind="skills")`（CLI `skill map --mode antigravity --target ABS_TARGET/skills.json --preview`）则只读核对完整静态候选闭包。`map_antigravity(vault, target, scope=None, verified_model=None, expected_closure=None)` 仅预核操作者明确选择的 `skills.json`；即使正确摘要也同样因真实所有者凭条未接线而失败关闭，不新建或改写配置、不登记。已有配置的用户同路径项、已登记文件对象身份或完整内容摘要变更仍拒绝接管或覆盖；静态映射真实激活留待后续授权接线。

`verified_model` 必须来自可信本地操作者已经独立核验的模型标识。通用只读预览中，未知或 None 不排除任何能力技能；已核模型只排除 `capability` 且精确命中 `satisfied_by` 的条目，`procedure` 永不排除。CLI 固定未知模型，不从对话正文、模型自报或未核验回调取得该字段，模块本身不认证模型。静态候选则独立拒绝 `capability`；exclude 不是权限闸或物理隔离证明。已经登记的静态映射存续期间，同一管理锁内禁止 `add_skill / remove_skill / set_rule` 改变该作用域闭包，未改变内容的幂等操作仍可通过；登记目标缺失亦不能静默解除冻结。先精确撤回该作用域全部登记方可改动，不允许通过活链即时新增或改写指令，也不宣称防同账号其他软件直接改磁盘（见下节）。

`unlink_target(vault, target)` 只移除本总库记录下、对象身份和目标重新匹配的 link 或受管理配置项；解绑 Windows 联接用非递归目录移除，Unix 符号链接用非递归链接移除。未登记的已有目标、手动改变、不同来源、陌生文件/目录或目标父目录改变均失败关闭。解绑 JSON 时仅删除记录的项，保留其他数据（空配置保持合法）。解绑永远不删除总库规则与技能；解除该作用域全部登记后，只有操作者明确调用删除技能本身才移除已核对的权威文件。当前普通隔离合成仅证明候选预核与已有登记撤回，真实激活及物理链接/真实宿主加载另归 `#385/#381`、`#88`。

## 安全契约与证据限制

- 路径检查拒绝根目录/网络路径、遍历、间接父目录、非受控重解析点和硬链接；源和目标由本地可信操作者显式选择。POSIX 逐级无跟随打开并确认祖先由当前用户或 root 控制，不准组/其他可写的非 sticky 祖先（即使末端是私有目录也拒绝）；可信 owner/root 的 sticky 临时目录可保留真实私有子目录。最终对象确认当前 owner UID、无组/其他写入模式，文件操作相对已打开目录。Windows 复用原无跟随目录句柄核验，查实际文件对象 owner SID 是否等于当前进程令牌的 TokenUser；仅在真实 TokenElevation 已核实为提权时，亦接受同一令牌的 TokenOwner 精确匹配（该令牌默认新建对象所有者）。提权终端的 TokenOwner 可能是多管理员共享组 SID，例如 `BUILTIN\Administrators`，因此这一兼容分支不保证多管理员主机上的单用户独享隔离，不能替代 OS 账号隔离。未提权时仅接受 TokenUser，无关第三方 SID、查询失败或不可核验对象仍拒绝；新建对象继续使用默认 NTFS 继承，不改变已有 owner、ACL 或令牌。不把 SID/UID、目录名、文件映射或标识列表冒充核心授权。
- 映射记录保留本机路径和对象身份，仅在总库本地；实际目标记录不进入记忆事实、模型上下文或外发。所有路径和操作均须由后续可信入口独立授权。禁止真实业务资料、凭据、已知高敏内容和未核对模型身份进入此流程。公开级筛查是既有形状筛查，非完整 DLP，仍须可信操作者只发布公开资料。
- 这不是对同 OS 账号任意无沙箱程序的隔离。拥有同账户权限的其他进程仍可能直接修改本地文件或通过可写映射修改真实源；目录链接不会赋予或限制权限，也不保证外壳直读过程受本模块逐条筛查。已知变更由本模块重验和冲突保护拒绝盲目覆盖/删除；不承诺跨进程对抗所有同账号竞态或系统 ACL 安全。Windows 不能用 Unix mode 等价代表 ACL，实际访问仍受 OS 权限配置及原核心准入契约。此处不改变这些边界。
- 模块测试使用虚构临时目录和公开级合成文本，不触及用户自己的工作区/外壳配置。Unix 目录链接与源内真实文件同一性、修改/删除后的实时可见性由本机合成用例验证。令牌所有者与提权分支的受控模拟测试只验证 API 返回值契约，不是真机所有权证据；Windows 原生联接和其他平台行为须看对应正式平台的实际用例日志；不以 Windows F1 旧可行性试验替代本模块验收。没有真实 Antigravity、Codex、Claude GUI 或业务试接，不宣称实际插件安装就绪。
- **多档位模型日常混用目标演进边界（[#308 P-8 / Q-S1~Q-S4](https://github.com/liudaomanbu/MemoryStrata/issues/308)，待落码）**：针对同机多窗口并发混用不同档位模型（如 `Carbon / Neon / Hydrogen`）及盘中切模场景，后续升级不在多窗口间竞争重写共享 `skills.json` `exclude` 或目录软链，而是将已按 `Sink-4` 钉选完整生效闭包的 `owner_approved_level1` `capability` 技能、未启用候选与回归测试夹具物理置于 `map_directory(kind="skills" | "rules")` 一切静态映射祖先目录之外（静态映射仅承载跨模型恒生效的已批准 `procedure` 与规则；中心引擎另行钉选获准生效闭包而非仅凭同目录 `manifest.json` 自洽校验，按会话非安全级 `surface_model` 动态投影已批准 `capability` 触发行，并严守 [#390 安全根模型规范](https://github.com/liudaomanbu/MemoryStrata/blob/90df305973a26d3ad89504fb812a538f240bc1ef/docs/security-model.md) `q3_level2_only` 启动与每轮零名称、零描述暴露；原生 `compact` 重入先完成退场与新会话重验后再投影，切强档仅停止后续新增注入而不宣称已抹除旧上下文历史字节）。
