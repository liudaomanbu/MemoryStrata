# 顶层规则、技能与插件 CLI（Phase 5，#311 阶段）

本阶段接入统一底层记忆系统的普通本地**操作员**命令，不创建第二套事实源、访问准入、模型身份核验、宿主授权或后台服务。已有 `project`、`persona`、账本命令保持原有调用方式。源码树入口为 `python3 -m memorystrata`，便携程序入口为 `python3 -I /明确选定的绝对路径/memorystrata.pyz`。后文省略这段共同前缀。参数中的路径均由操作员显式选定，不自动发现真实宿主、默认用户目录、会话日志、凭据或配置。

当前交付是有限阶段，并不代表完整原生运行时：真正的物理目录联接、插件跨进程升级/安全卸载、可信原生回调绑定、IPC 路由、离线缓存与 persona 组合仍依赖原有组件及后续授权接线。本命令不会把未经验证的来源当作真实用户原话或模型身份。参见[统一指导目录](guidance-sync.md)、[原生插件预览](native-plugins.md)、[预物化缓存](layer1-cache.md)、[中心引擎](local-engine.md)及 [Phase 5 架构](phase5-architecture.md)。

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

`skill map --mode directory\|antigravity --target ABS_TARGET` 与 `skill unlink --target ABS_TARGET` 在本阶段保守未接线，返回 `native_mapping_not_wired`，不检查、创建、删除或改写真目标。原有 `guidance_sync` 的零拷贝映射没有被替代或放宽，物理链、Windows junction/ACL、真实用户配置与安全退役要另行验证。

## 3. 插件隔离预览

`plugin plan` 要求以下显式参数：

```sh
python3 -m memorystrata plugin plan --home /ABS_VAULT --root /ABS_PREVIEW --program /ABS_PROGRAM/memorystrata.pyz --host agy --host-version fixture-v1 --scope fixture-a --binding-id fixture-binding
```

`--root` 是与总库分离且已有的可信、静止隔离预览根，**不是实际宿主配置路径**。原组件读取指定 pyz 的字节、SHA256 与清单，不运行 pyz；返回 `preview`（规范输出目录、文件列表与摘要、`confirm` 等），仅生成内存中的描述和文件方案，零落盘。`--worktree selected\|same_verified_common_dir` 只是预览描述，不授权 Worktree；`--no-read`、`--legacy-prefix`、`--auto-capture` 均为明确的内容选择，自动采集默认关闭；`dsh` 需要显式 `--profile web\|desktop\|headless`。普通 CLI 不接受自报受信 launch 或任意命令；Desktop Chat 缺既有可信 stdio launch 时返回 `trusted_stdio_launch_required`。

当前 `plugin install` 解析同一组参数和确切的 `--confirm`，另有独立 `--confirm-auto-capture`；尚未接通隔离落盘。它返回 `isolated_materialization_not_wired`，不安装宿主、不声明自动采集已启动。

`plugin upgrade`、`plugin uninstall` 当前返回 `trusted_persistent_receipt_required`。它们即使接收 `--receipt` / `--confirm` 参数也不读该文件、不重建签发对象、不访问目标和删除文件。原 `InstallReceipt` 绑定进程内真实发放记录与精确对象身份，确认摘要、普通 JSON 或现有文件列表都不能替代这一授权。短命 CLI 跨进程安全升级/退役要先设计可信持久回执和原确认校验；不能退回按目录名或字节清单自行认领。该欠项不是改变原组件的理由。

## 4. 短命 Hook 阶段

`hook-emit --host agy\|codex\|claude-code` 是有界 stdin 入口的保守阶段。沿用 `read_event` 最多读取 128 KiB + 1，调用原组件纯帧解析/既有筛查与方言形状识别；正文不回传、无持久缓存或临时队列。不能识别或解析的帧返回 `invalid`。已知跳过事件（例如合成 AGY 后续 invocation）固定返回 `native_event_ignored`；普通启动/输入形状因无可信原生来源核验、状态与 Client，固定返回 `trusted_native_binding_required`；这些状态均退出码 1。该状态不属于宿主成功注入格式，**不得配置为实际宿主 Hook**。本阶段不调用 `NativeAdapter` 的采集或启动输出，不生成 `injectSteps`、`hookSpecificOutput`，不宣称去抖、四种停止状态、凭据筛查已在顶层入口真实端到端验收。

当前不创建或连接端点、不自启动中心引擎、不读未授权缓存、不直接收件、不组装 persona。未来必须由真正受信宿主独立建立真实本机端点和源证据、已有工作区 Client、绑定、授权代次与状态；在线交互延续原核心写入校验，离线只允许当前已绑定且获准的预物化 `navigation_only`，不得签发或跨进程携带采信凭条，不使用自报 scope 或 payload 主张建立权限。预物化 OID 一致本身不是授权，也不是模型确实接收/采信的证明。没有可信路径时，不写收件、不生成伪成功。

## 5. 本阶段验证边界

普通合成、源树与实际便携包外入口分别核验。根目录可运行本阶段专项：

```sh
python3 -m unittest discover -s tests -p test_engine_cli.py -v
python3 -m memorystrata doctor
python3 -m memorystrata demo --git
python3 -I tools/build_zipapp.py /ABS_OUTPUT/memorystrata.pyz
```

新增专项只使用新建临时合成 vault、普通公共规则/技能、正常同名冲突、纯预览及未接线 Hook 的固定状态；不创建物理链接或修改文件权限、真实宿主、用户配置、旧授权代次、IPC、真实模型或业务。既有正式 CI 与实际部署证据另列，不把这些测试替代权限终检或实际安装。便携程序模块只新增 `engine_cli` 一项；支持文档登记由对应打包与文档任务协调。
